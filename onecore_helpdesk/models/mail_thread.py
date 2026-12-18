import re

from odoo import _, api, models
from odoo.exceptions import AccessError
from odoo.tools import email_normalize

# The part before the @ of an address that only a system sends from
SYSTEM_SENDER = re.compile(
    r"no[-_.]?reply|do[-_.]?not[-_.]?reply|^(mailer-daemon|postmaster)$"
)
AUTOMATED_PRECEDENCE = ("bulk", "junk", "list", "auto_reply")


class MailThread(models.AbstractModel):
    _inherit = "mail.thread"

    @api.private
    def change_ticket_status_via_mail(self, routes, message_dict):
        """Decide the ticket stage on the sender's address alone, by handing
        super routes without a user. A route's user is the one fetching the
        mail ("Fetch now") for an unknown sender, and a sender's own user need
        not have the partner that is the ticket's requester."""
        routes = [(*route[:3], False, *route[4:]) for route in routes or []]
        return super().change_ticket_status_via_mail(routes, message_dict)

    @api.model
    def _is_automated_mail(self, address, message=None):
        """Whether no person wrote a mail from ``address``, judged also on the
        headers of the incoming ``message``. Odoo must not answer such a mail
        by itself: the two could go on answering each other."""
        local_part = (email_normalize(address) or "").partition("@")[0]
        if SYSTEM_SENDER.search(local_part):
            return True
        if message is None:
            return False
        auto_submitted = str(message.get("Auto-Submitted") or "no")
        precedence = str(message.get("Precedence") or "")
        return (
            auto_submitted.split(";")[0].strip().lower() != "no"
            or precedence.strip().lower() in AUTOMATED_PRECEDENCE
            or any(
                message.get(header) is not None
                for header in ("List-Id", "X-Autoreply", "X-Autorespond")
            )
        )

    def _skip_ticket_stage_update_from_autoreply(self, message, message_dict, routes):
        """An automated mail, such as an out-of-office reply to the Löst mail,
        leaves the ticket's stage alone."""
        return self.env.context.get(
            "automated_mail"
        ) or super()._skip_ticket_stage_update_from_autoreply(
            message, message_dict, routes
        )

    @api.model
    def _check_ticket_mail_routes(self, routes, message_dict):
        """Refuse the IT ticket routes of a made-up mail.

        ``message_process`` is public, so a logged-in user can hand it a
        made-up mail. Without sudo, a route that would create an IT ticket
        (the fallback route, as the caller with the caller's values) is
        refused, and so is a route to an existing IT ticket the caller cannot
        read. Every IT ticket route is also refused when the author found from
        the mail's From is not the caller, a From that matches no contact
        included; Settings admins (the mail script) are not held to that. The
        fetchmail cron and "Fetch now" run in sudo and are not checked."""
        if self.env.su:
            return
        Ticket = self.env["helpdesk.ticket"]
        check_author = not self.env.is_system()
        for route in routes or []:
            if route[0] != "helpdesk.ticket":
                continue
            if not route[1] and not route[4]:
                raise AccessError(
                    _(
                        "Ärenden skapas från e-post bara när e-posten tas emot. "
                        "Skapa ärendet i formuläret i stället."
                    )
                )
            if route[1] and not (
                isinstance(route[1], int)
                and not isinstance(route[1], bool)
                and Ticket.browse(route[1]).has_access(Ticket._mail_post_access)
            ):
                raise AccessError(
                    _(
                        "E-post kan bara läggas på ett ärende du har tillgång till. "
                        "Svara från e-postmeddelandet du fick om ärendet, "
                        "eller kontakta IT."
                    )
                )
            if check_author and (
                self._ticket_mail_author(route, message_dict)
                != self.env.user.partner_id.id
            ):
                raise AccessError(
                    _(
                        "E-post till ett ärende måste komma från din egen adress. "
                        "Skicka den från ditt eget e-postkonto."
                    )
                )

    @api.model
    def _ticket_mail_author(self, route, message_dict):
        """The id of the partner that is the author of the mail on ``route``.

        Odoo finds the author from the mail's From before routing only for
        alias routes; for the other routes it is found here the same way,
        preferring the ticket's followers, and kept for the posted message."""
        author_id = message_dict.get("author_id")
        email_from = message_dict.get("email_from")
        if not author_id and email_from:
            ticket = self.env[route[0]].browse(route[1]) if route[1] else None
            link_doc = ticket or self.env["mail.thread"]
            authors = link_doc._partner_find_from_emails_single(
                [email_from], no_create=True
            )
            if authors:
                author_id = message_dict["author_id"] = authors[0].id
        return author_id

    @api.model
    def _message_route_process(self, message, message_dict, routes):
        """Tell the ticket whether the incoming mail is automated: only here are
        its headers at hand. IT ticket routes of a made-up mail, or of a mail
        whose From is not the caller, are refused first
        (``_check_ticket_mail_routes``)."""
        self._check_ticket_mail_routes(routes, message_dict)
        automated = self._is_automated_mail(message_dict.get("email_from"), message)
        return super(
            MailThread, self.with_context(automated_mail=automated)
        )._message_route_process(message, message_dict, routes)
