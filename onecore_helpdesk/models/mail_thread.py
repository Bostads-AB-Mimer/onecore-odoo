import re

from odoo import _, api, models
from odoo.exceptions import AccessError
from odoo.tools import email_normalize

from .helpdesk_ticket import incoming_mail_automated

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
    def _check_ticket_mail_routes(self, routes):
        """Refuse the IT ticket routes of a made-up mail.

        ``message_process`` is public, so a logged-in user can hand it a
        made-up mail. Without sudo, a route that would create an IT ticket
        (the fallback route, as the caller with the caller's values) is
        refused, and so is a route to an existing IT ticket the caller cannot
        read. The fetchmail cron and "Fetch now" run in sudo and are not
        checked."""
        if self.env.su:
            return
        Ticket = self.env["helpdesk.ticket"]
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

    @api.model
    def _message_route_process(self, message, message_dict, routes):
        """Tell the ticket whether the incoming mail is automated: only here are
        its headers at hand. IT ticket routes of a made-up mail are refused
        first (``_check_ticket_mail_routes``)."""
        self._check_ticket_mail_routes(routes)
        automated = self._is_automated_mail(message_dict.get("email_from"), message)
        with incoming_mail_automated(automated):
            return super(
                MailThread, self.with_context(automated_mail=automated)
            )._message_route_process(message, message_dict, routes)
