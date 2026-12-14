from ast import literal_eval
from datetime import timedelta

from odoo import fields
from odoo.exceptions import AccessError
from odoo.service.model import get_public_method
from odoo.tests import tagged
from odoo.tools import email_normalize, html2plaintext

from odoo.addons.mail.tests.common import MailCase

from .test_access import EMPLOYEE, TEAM_HANDLER, create_ticket, create_user
from .test_mail_gateway import SENDER, process_mail, reply_headers, send_message_as

REQUESTER_SENDER = "Anställd A <anstalld.a@test.mimer.nu>"
REQUESTER_ADDRESS = "anstalld.a@test.mimer.nu"


def recipients(mail):
    """The addresses one outgoing mail goes to, Cc included."""
    addresses = mail["email_to"] + list(mail.get("email_cc") or [])
    return [email_normalize(address) for address in addresses]


@tagged("onecore", "post_install", "-at_install")
class TestItStatusFlow(MailCase):
    """The status flow of the IT team: Löst closes by itself after the
    inactivity limit, the requester's own post reopens a waiting or solved
    ticket as Återkopplad, and Stängt stays closed."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        ref = cls.env.ref
        cls.team = ref("onecore_helpdesk.team_it")
        cls.stage_in_progress = ref("onecore_helpdesk.stage_in_progress")
        cls.stage_awaiting_user = ref("onecore_helpdesk.stage_awaiting_user")
        cls.stage_user_replied = ref("onecore_helpdesk.stage_user_replied")
        cls.stage_solved = ref("onecore_helpdesk.stage_solved")
        cls.stage_closed = ref("onecore_helpdesk.stage_closed")

        alias_domain = cls.env["mail.alias.domain"].create({"name": "test.mimer.nu"})
        cls.env.company.alias_domain_id = alias_domain
        cls.team.alias_name = "it-status-test"
        cls.team_address = "it-status-test@test.mimer.nu"

        cls.requester = create_user(
            cls.env, "Anställd A", "anstalld.a@test.mimer.nu", EMPLOYEE
        )
        cls.requester.notification_type = "email"
        cls.colleague = create_user(
            cls.env, "Anställd B", "anstalld.b@test.mimer.nu", EMPLOYEE
        )
        cls.handler = create_user(
            cls.env, "IT-handläggare", "it.handlaggare@test.mimer.nu", TEAM_HANDLER
        )
        cls.team.user_ids = [(4, cls.handler.id)]

    def _ticket(self, stage, days_in_stage=0, requester=None):
        ticket = create_ticket(
            self.env,
            "Skrivaren på plan 3",
            requester or self.requester.partner_id,
            self.team,
        )
        ticket.stage_id = stage
        if days_in_stage:
            ticket.last_stage_update = fields.Datetime.now() - timedelta(
                days=days_in_stage
            )
        return ticket

    def _run_auto_close(self):
        """What the "Close Inactive Tickets" cron runs."""
        self.env["helpdesk.ticket.team"].close_team_inactive_tickets()

    def _mail_from_requester(
        self, ticket, msg_id, gateway_env=None, sender=REQUESTER_SENDER, extra=""
    ):
        """A mail that answers the ticket's first message, by default from the
        requester, an employee with an Odoo user."""
        first_message = ticket.message_ids.sorted("id")[:1]
        return process_mail(
            gateway_env or self.env,
            self.team_address,
            "Re: Skrivaren på plan 3",
            msg_id,
            sender=sender,
            body="Den fungerar fortfarande inte.",
            extra=reply_headers(first_message.message_id) + extra,
        )

    def _contact(self):
        """A requester without an Odoo user, the sender of ``SENDER``."""
        return self.env["res.partner"].create(
            {"name": "Anna Andersson", "email": "anna.andersson@mimer.nu"}
        )

    def _set_stage_and_collect_mails(self, tickets, stage):
        """Move the tickets in one write and return the mails that left Odoo."""
        self.flush_tracking()
        with self.mock_mail_gateway():
            tickets.write({"stage_id": stage.id})
            self.flush_tracking()
        return self._mails

    def _mail_closed_ticket(self, ticket, msg_id, sender=REQUESTER_SENDER, extra=""):
        """Mail the closed ticket and return the automatic replies it queued."""
        template = self.env.ref("onecore_helpdesk.mail_template_closed_reply")
        subject = template._render_field("subject", ticket.ids)[ticket.id]
        self.flush_tracking()
        with self.mock_mail_gateway():
            self._mail_from_requester(ticket, msg_id, sender=sender, extra=extra)
            self.flush_tracking()
        return self._new_mails.filtered(lambda mail: mail.subject == subject)

    def _addresses(self, mails):
        return [email_normalize(mail.email_to) for mail in mails]

    def _ticket_opened_by_mail(self, msg_id, sender=SENDER, extra=""):
        ticket_id = process_mail(
            self.env,
            self.team_address,
            "Larm: en client secret går ut",
            msg_id,
            sender=sender,
            extra=extra,
        )
        return self.env["helpdesk.ticket"].browse(ticket_id)

    def _headers(self, mail):
        return literal_eval(mail.headers or "{}")

    # Odoo's own mails never answer a system, which would answer back

    def test_automated_mail_on_closed_is_stored_and_gets_no_reply(self):
        cases = (
            ("auto-submitted", REQUESTER_SENDER, "Auto-Submitted: auto-replied\n"),
            ("bulk", REQUESTER_SENDER, "Precedence: bulk\n"),
            ("junk", REQUESTER_SENDER, "Precedence: Junk\n"),
            ("list", REQUESTER_SENDER, "Precedence: list\n"),
            ("list-id", REQUESTER_SENDER, "List-Id: <drift.example.com>\n"),
            ("precedence-auto-reply", REQUESTER_SENDER, "Precedence: auto_reply\n"),
            ("x-autoreply", REQUESTER_SENDER, "X-Autoreply: yes\n"),
            ("x-autorespond", REQUESTER_SENDER, "X-Autorespond: away\n"),
            ("noreply", "noreply@example.com", ""),
            ("no-reply", "Portal <portal-no-reply@example.com>", ""),
            ("do-not-reply", "do_not_reply@example.com", ""),
            ("postmaster", "postmaster@example.com", ""),
        )
        for name, sender, extra in cases:
            with self.subTest(name):
                ticket = self._ticket(self.stage_closed)
                msg_id = f"<{name}@test.mimer.nu>"

                replies = self._mail_closed_ticket(
                    ticket, msg_id, sender=sender, extra=extra
                )

                self.assertFalse(replies)
                self.assertIn(msg_id, ticket.message_ids.mapped("message_id"))
                self.assertFalse(ticket.closed_reply_sent_at)

    def test_mail_marked_as_written_by_a_person_on_closed_gets_a_reply(self):
        ticket = self._ticket(self.stage_closed)

        replies = self._mail_closed_ticket(
            ticket, "<by-hand@test.mimer.nu>", extra="Auto-Submitted: no\n"
        )

        self.assertEqual(self._addresses(replies), [REQUESTER_ADDRESS])

    def test_automated_answer_does_not_reopen_the_ticket(self):
        # an employee's and an outside contact's mail reopen a ticket on
        # different paths
        requesters = (
            ("employee", self.requester.partner_id, REQUESTER_SENDER),
            ("contact", self._contact(), SENDER),
        )
        for name, partner, sender in requesters:
            for stage in (self.stage_solved, self.stage_awaiting_user):
                with self.subTest(requester=name, stage=stage.name):
                    ticket = self._ticket(stage, days_in_stage=1, requester=partner)
                    in_stage_since = ticket.last_stage_update
                    msg_id = f"<away-{name}-{stage.id}@test.mimer.nu>"

                    self._mail_from_requester(
                        ticket,
                        msg_id,
                        sender=sender,
                        extra="Auto-Submitted: auto-replied\n",
                    )

                    self.assertEqual(ticket.stage_id, stage)
                    self.assertEqual(ticket.last_stage_update, in_stage_since)
                    self.assertIn(msg_id, ticket.message_ids.mapped("message_id"))

    def test_ticket_opened_by_a_system_gets_no_solved_mail(self):
        cases = (
            ("noreply-sender", "noreply@example.com", ""),
            ("generated", SENDER, "Auto-Submitted: auto-generated\n"),
        )
        for name, sender, extra in cases:
            with self.subTest(name):
                ticket = self._ticket_opened_by_mail(
                    f"<{name}@test.mimer.nu>", sender=sender, extra=extra
                )
                self.assertEqual(ticket.team_id, self.team)

                mails = self._set_stage_and_collect_mails(ticket, self.stage_solved)

                self.assertEqual(mails, [])
                self.assertFalse(self._new_mails)

    def test_solved_mail_skips_the_requesters_that_are_systems(self):
        tickets = self._ticket(self.stage_in_progress)
        for address in ("azure-noreply@example.com", "MAILER-DAEMON@example.com"):
            system = self.env["res.partner"].create(
                {"name": "System", "email": address}
            )
            tickets |= self._ticket(self.stage_in_progress, requester=system)

        mails = self._set_stage_and_collect_mails(tickets, self.stage_solved)

        self.assertEqual(
            [email_normalize(address) for mail in mails for address in mail["email_to"]],
            [REQUESTER_ADDRESS],
        )

    def test_automatic_mails_say_that_they_are_automatic(self):
        ticket = self._ticket_opened_by_mail("<person@test.mimer.nu>")

        self._set_stage_and_collect_mails(ticket, self.stage_solved)
        self.assertEqual(
            self._headers(self._new_mails).get("Auto-Submitted"), "auto-generated"
        )
        self.assertEqual(
            self._mails[0]["headers"].get("Auto-Submitted"), "auto-generated"
        )

        self._set_stage_and_collect_mails(ticket, self.stage_closed)
        replies = self._mail_closed_ticket(
            ticket, "<after-close@test.mimer.nu>", sender=SENDER
        )
        self.assertEqual(
            self._headers(replies).get("Auto-Submitted"), "auto-replied"
        )

    def test_handler_answer_to_a_system_is_sent_and_is_not_marked_automatic(self):
        ticket = self._ticket_opened_by_mail(
            "<system@test.mimer.nu>", sender="noreply@example.com"
        )

        with self.mock_mail_gateway():
            send_message_as(self.handler, ticket, "Vi tittar på det.")

        self.assertTrue(self._mails)
        for mail in self._mails:
            self.assertNotIn("Auto-Submitted", mail["headers"])

    # Löst mails the requester

    def test_solved_mails_the_requester_a_mail_that_can_be_answered(self):
        self.requester.notification_type = "inbox"
        self.team.inactive_tickets_day_limit_closing = 5
        ticket = self._ticket(self.stage_in_progress)

        mails = self._set_stage_and_collect_mails(ticket, self.stage_solved)

        self.assertEqual([recipients(mail) for mail in mails], [[REQUESTER_ADDRESS]])
        mail = mails[0]
        self.assertEqual(mail["subject"], f"Ditt ärende {ticket.number} är löst")
        self.assertEqual(email_normalize(mail["reply_to"]), self.team_address)
        self.assertIn(mail["message_id"], ticket.message_ids.mapped("message_id"))
        text = " ".join(html2plaintext(mail["body"]).split())
        self.assertIn("Skrivaren på plan 3", text)
        self.assertIn(
            "Svara på det här mejlet om problemet finns kvar. "
            "Annars stängs ärendet om 5 dagar.",
            text,
        )
        self.assertIn(
            f'href="{ticket.get_base_url()}/my/ticket/{ticket.id}"', mail["body"]
        )

    def test_solved_mails_the_requester_and_not_a_following_colleague(self):
        ticket = self._ticket(self.stage_in_progress, requester=self._contact())
        self.colleague.notification_type = "email"
        ticket.message_subscribe(partner_ids=self.colleague.partner_id.ids)

        mails = self._set_stage_and_collect_mails(ticket, self.stage_solved)

        self.assertEqual(
            [recipients(mail) for mail in mails], [["anna.andersson@mimer.nu"]]
        )
        self.assertEqual(
            mails[0]["subject"], f"Ditt ärende {ticket.number} är löst"
        )

    def test_solved_mails_the_email_of_a_requester_without_a_contact(self):
        ticket = self.env["helpdesk.ticket"].create(
            {
                "name": "Skrivaren på plan 3",
                "description": "Beskrivning",
                "partner_email": "utan.kontakt@example.com",
                "team_id": self.team.id,
                "stage_id": self.stage_in_progress.id,
            }
        )
        self.assertFalse(ticket.partner_id)

        mails = self._set_stage_and_collect_mails(ticket, self.stage_solved)

        self.assertEqual(
            [recipients(mail) for mail in mails], [["utan.kontakt@example.com"]]
        )
        self.assertEqual(
            mails[0]["subject"], f"Ditt ärende {ticket.number} är löst"
        )

    def test_two_tickets_solved_together_mail_their_own_requesters(self):
        first = self._ticket(self.stage_in_progress)
        second = self._ticket(
            self.stage_in_progress, requester=self.colleague.partner_id
        )

        mails = self._set_stage_and_collect_mails(first | second, self.stage_solved)

        self.assertEqual(
            sorted((mail["subject"], recipients(mail)) for mail in mails),
            sorted(
                [
                    (f"Ditt ärende {first.number} är löst", [REQUESTER_ADDRESS]),
                    (
                        f"Ditt ärende {second.number} är löst",
                        ["anstalld.b@test.mimer.nu"],
                    ),
                ]
            ),
        )

    def test_answer_to_the_solved_mail_reopens_the_same_ticket(self):
        ticket = self._ticket(self.stage_in_progress)
        mails = self._set_stage_and_collect_mails(ticket, self.stage_solved)
        self.assertEqual(len(mails), 1)
        tickets_before = self.env["helpdesk.ticket"].search_count([])

        thread_id = process_mail(
            self.env,
            self.team_address,
            "Re: Skrivaren på plan 3",
            "<reply-to-solved@test.mimer.nu>",
            sender=REQUESTER_SENDER,
            body="Den fungerar fortfarande inte.",
            extra=reply_headers(mails[0]["message_id"]),
        )

        self.assertEqual(thread_id, ticket.id)
        self.assertEqual(self.env["helpdesk.ticket"].search_count([]), tickets_before)
        self.assertEqual(ticket.stage_id, self.stage_user_replied)

    def test_waiting_and_in_progress_mail_nothing(self):
        moves = [
            (self.stage_in_progress, self.stage_awaiting_user),
            (self.stage_awaiting_user, self.stage_in_progress),
        ]
        for source, target in moves:
            with self.subTest(target=target.name):
                ticket = self._ticket(source)

                mails = self._set_stage_and_collect_mails(ticket, target)

                self.assertEqual(ticket.stage_id, target)
                self.assertFalse(mails)
                self.assertFalse(self._new_mails)

    # Löst -> Stängt

    def test_solved_ticket_closes_after_the_inactivity_limit(self):
        ticket = self._ticket(self.stage_solved, days_in_stage=3)
        self.assertFalse(ticket.closed_date)

        self._run_auto_close()

        self.assertEqual(ticket.stage_id, self.stage_closed)
        self.assertTrue(ticket.closed_date)

    def test_solved_ticket_within_the_limit_stays_solved(self):
        ticket = self._ticket(self.stage_solved, days_in_stage=1)

        self._run_auto_close()

        self.assertEqual(ticket.stage_id, self.stage_solved)
        self.assertFalse(ticket.closed_date)

    def test_inactive_ticket_in_progress_is_not_closed(self):
        ticket = self._ticket(self.stage_in_progress, days_in_stage=3)

        self._run_auto_close()

        self.assertEqual(ticket.stage_id, self.stage_in_progress)
        self.assertFalse(ticket.closed_date)

    def test_auto_close_sends_a_following_contact_nothing(self):
        contact = self.env["res.partner"].create(
            {"name": "Anna Andersson", "email": "anna.andersson@mimer.nu"}
        )
        ticket = self._ticket(self.stage_solved, days_in_stage=3, requester=contact)
        ticket.message_subscribe(partner_ids=contact.ids)
        self.flush_tracking()
        messages_before = ticket.message_ids

        with self.mock_mail_gateway():
            self._run_auto_close()
            self.flush_tracking()

        self.assertEqual(ticket.stage_id, self.stage_closed)
        closing_messages = ticket.message_ids - messages_before
        self.assertTrue(closing_messages)
        self.assertFalse(self._mails)
        self.assertFalse(self._new_mails)
        self.assertFalse(
            self.env["mail.notification"].search(
                [("mail_message_id", "in", closing_messages.ids)]
            )
        )

    def test_auto_close_sends_a_following_inbox_employee_nothing(self):
        self.requester.notification_type = "inbox"
        ticket = self._ticket(self.stage_solved, days_in_stage=3)
        ticket.message_subscribe(partner_ids=self.requester.partner_id.ids)
        self.flush_tracking()
        messages_before = ticket.message_ids

        with self.mock_mail_gateway():
            self._run_auto_close()
            self.flush_tracking()

        self.assertEqual(ticket.stage_id, self.stage_closed)
        closing_messages = ticket.message_ids - messages_before
        self.assertTrue(closing_messages)
        self.assertFalse(self._mails)
        self.assertFalse(self._new_mails)
        self.assertFalse(
            self.env["mail.notification"].search(
                [("mail_message_id", "in", closing_messages.ids)]
            )
        )

    # the requester's own post -> Återkopplad

    def test_requester_post_on_awaiting_user_moves_to_user_replied(self):
        for from_backend in (True, False):
            with self.subTest(from_backend=from_backend):
                ticket = self._ticket(self.stage_awaiting_user)

                send_message_as(
                    self.requester,
                    ticket,
                    "Jag har startat om den.",
                    suggested_recipients=from_backend,
                )

                self.assertEqual(ticket.stage_id, self.stage_user_replied)

    def test_requester_post_on_solved_reopens_as_user_replied(self):
        for from_backend in (True, False):
            with self.subTest(from_backend=from_backend):
                ticket = self._ticket(self.stage_solved)

                send_message_as(
                    self.requester,
                    ticket,
                    "Felet är tillbaka.",
                    suggested_recipients=from_backend,
                )

                self.assertEqual(ticket.stage_id, self.stage_user_replied)

    def test_mail_from_a_requester_with_a_user_moves_to_user_replied_whoever_fetches_it(self):
        fetchers = {
            "cron": self.env,
            # "Fetch now" on the incoming mail server: the clicking user, in sudo
            "fetch now": self.env(user=self.env.ref("base.user_admin"), su=True),
        }
        for fetcher, gateway_env in fetchers.items():
            with self.subTest(fetcher=fetcher):
                ticket = self._ticket(self.stage_awaiting_user)

                thread_id = self._mail_from_requester(
                    ticket, f"<reply-{ticket.id}@test.mimer.nu>", gateway_env
                )

                self.assertEqual(thread_id, ticket.id)
                self.assertEqual(ticket.stage_id, self.stage_user_replied)

    def test_mail_from_a_contact_requester_moves_to_user_replied_on_fetch_now(self):
        contact = self.env["res.partner"].create(
            {"name": "Anna Andersson", "email": "anna.andersson@mimer.nu"}
        )
        self.assertFalse(contact.user_ids)
        ticket = self._ticket(self.stage_awaiting_user, requester=contact)

        thread_id = self._mail_from_requester(
            ticket,
            "<reply-contact@test.mimer.nu>",
            self.env(user=self.env.ref("base.user_admin"), su=True),
            sender="Anna Andersson <anna.andersson@mimer.nu>",
        )

        self.assertEqual(thread_id, ticket.id)
        self.assertEqual(ticket.stage_id, self.stage_user_replied)

    def test_mail_from_a_requester_who_got_a_user_after_mailing_moves_to_user_replied(self):
        """The first login gives the employee a new partner, so the ticket's
        requester stays the contact their first mail created."""
        stages = {
            "awaiting user": self.stage_awaiting_user,
            "solved": self.stage_solved,
        }
        tickets = {}
        for key, stage in enumerate(stages):
            ticket = self.env["helpdesk.ticket"].browse(
                process_mail(
                    self.env,
                    self.team_address,
                    "Skrivaren på plan 3",
                    f"<before-login-{key}@test.mimer.nu>",
                )
            )
            ticket.stage_id = stages[stage]
            tickets[stage] = ticket
        contact = tickets["solved"].partner_id
        self.assertEqual(contact.email_normalized, "anna.andersson@mimer.nu")
        self.assertFalse(contact.user_ids)
        user = create_user(
            self.env, "Anna Andersson", "anna.andersson@mimer.nu", EMPLOYEE
        )
        self.assertNotEqual(user.partner_id, contact)

        for stage, ticket in tickets.items():
            with self.subTest(stage=stage):
                self.assertEqual(ticket.partner_id, contact)

                thread_id = self._mail_from_requester(
                    ticket, f"<reply-{ticket.id}@test.mimer.nu>", sender=SENDER
                )

                self.assertEqual(thread_id, ticket.id)
                self.assertEqual(ticket.stage_id, self.stage_user_replied)

    def test_mail_from_someone_else_fetched_by_the_requester_keeps_the_stage(self):
        ticket = self._ticket(self.stage_awaiting_user)

        thread_id = self._mail_from_requester(
            ticket,
            "<reply-other@test.mimer.nu>",
            self.env(user=self.requester, su=True),
            sender="Leverantör AB <support@leverantor.example>",
        )

        self.assertEqual(thread_id, ticket.id)
        self.assertEqual(ticket.stage_id, self.stage_awaiting_user)

    def test_the_automatic_reply_cannot_be_triggered_over_rpc(self):
        with self.assertRaises(AccessError):
            get_public_method(self.env["helpdesk.ticket"], "message_update")

    def test_stage_change_via_mail_cannot_be_called_over_rpc(self):
        with self.assertRaisesRegex(AccessError, "change_ticket_status_via_mail"):
            get_public_method(
                self.env["helpdesk.ticket"], "change_ticket_status_via_mail"
            )

    def test_post_by_someone_else_keeps_the_stage(self):
        ticket = self._ticket(self.stage_awaiting_user)
        ticket.message_subscribe(partner_ids=self.colleague.partner_id.ids)

        handler_post = send_message_as(self.handler, ticket, "Har du hunnit prova?")
        colleague_post = send_message_as(
            self.colleague, ticket, "Jag har samma fel.", suggested_recipients=False
        )

        self.assertEqual(ticket.stage_id, self.stage_awaiting_user)
        self.assertIn(handler_post, ticket.message_ids)
        self.assertIn(colleague_post, ticket.message_ids)

    # Stängt stays closed

    def test_requester_post_on_closed_is_stored_and_keeps_the_stage(self):
        ticket = self._ticket(self.stage_closed)
        closed_date = ticket.closed_date
        self.assertTrue(closed_date)

        post = send_message_as(
            self.requester, ticket, "Felet är tillbaka.", suggested_recipients=False
        )

        self.assertEqual(ticket.stage_id, self.stage_closed)
        self.assertEqual(ticket.closed_date, closed_date)
        self.assertIn(post, ticket.message_ids)
        self.assertEqual(post.author_id, self.requester.partner_id)

    def test_requester_mail_on_closed_is_stored_and_keeps_the_stage(self):
        ticket = self._ticket(self.stage_closed)
        tickets_before = self.env["helpdesk.ticket"].search_count([])

        thread_id = self._mail_from_requester(ticket, "<reply-closed@test.mimer.nu>")

        self.assertEqual(thread_id, ticket.id)
        self.assertEqual(self.env["helpdesk.ticket"].search_count([]), tickets_before)
        self.assertEqual(ticket.stage_id, self.stage_closed)
        reply = ticket.message_ids.filtered(
            lambda message: message.message_id == "<reply-closed@test.mimer.nu>"
        )
        self.assertEqual(len(reply), 1)
        self.assertEqual(reply.author_id, self.requester.partner_id)
        self.assertIn("Den fungerar fortfarande inte.", reply.body)

    # a mail on Stängt gets an automatic reply

    def test_requester_mail_on_closed_gets_one_automatic_reply_and_a_log_note(self):
        ticket = self._ticket(self.stage_closed)
        tickets_before = self.env["helpdesk.ticket"].search_count([])

        replies = self._mail_closed_ticket(ticket, "<auto-reply@test.mimer.nu>")

        self.assertEqual(self._addresses(replies), [REQUESTER_ADDRESS])
        self.assertFalse(replies.recipient_ids)
        for address in (replies.email_from, replies.reply_to):
            self.assertEqual(email_normalize(address), "it-status-test@test.mimer.nu")
        self.assertIn(f"{ticket.get_base_url()}/new/ticket", replies.body_html)
        self.assertEqual(self.env["helpdesk.ticket"].search_count([]), tickets_before)
        self.assertEqual(ticket.stage_id, self.stage_closed)
        self.assertIn(
            "<auto-reply@test.mimer.nu>", ticket.message_ids.mapped("message_id")
        )
        notes = ticket.message_ids.filtered(
            lambda message: "Automatiskt svar" in (message.body or "")
        )
        self.assertEqual(
            [html2plaintext(note.body).strip() for note in notes],
            [
                f"Automatiskt svar skickat till {REQUESTER_ADDRESS}: "
                "ärendet är stängt."
            ],
        )
        self.assertEqual(notes.subtype_id, self.env.ref("mail.mt_note"))

    def test_mail_on_closed_from_an_unknown_sender_gets_an_automatic_reply(self):
        ticket = self._ticket(self.stage_closed)

        replies = self._mail_closed_ticket(
            ticket,
            "<unknown-sender@test.mimer.nu>",
            sender="Okänd Avsändare <okand@example.com>",
        )

        self.assertEqual(self._addresses(replies), ["okand@example.com"])

    def test_closed_ticket_replies_automatically_once_a_day(self):
        ticket = self._ticket(self.stage_closed)
        first = self._mail_closed_ticket(ticket, "<day-1@test.mimer.nu>")
        self.assertEqual(self._addresses(first), [REQUESTER_ADDRESS])

        ticket.sudo().closed_reply_sent_at = fields.Datetime.now() - timedelta(hours=23)
        within_a_day = self._mail_closed_ticket(ticket, "<day-2@test.mimer.nu>")

        self.assertFalse(within_a_day)

        ticket.sudo().closed_reply_sent_at = fields.Datetime.now() - timedelta(hours=25)
        a_day_later = self._mail_closed_ticket(ticket, "<day-3@test.mimer.nu>")

        self.assertEqual(self._addresses(a_day_later), [REQUESTER_ADDRESS])

    def test_it_handler_mail_on_closed_gets_no_automatic_reply(self):
        ticket = self._ticket(self.stage_closed)

        to_handler = self._mail_closed_ticket(
            ticket,
            "<from-handler@test.mimer.nu>",
            sender="IT-handläggare <it.handlaggare@test.mimer.nu>",
        )

        self.assertFalse(to_handler)
        self.assertIn(
            "<from-handler@test.mimer.nu>", ticket.message_ids.mapped("message_id")
        )

        # the handler's mail does not use up the requester's reply for the day
        to_requester = self._mail_closed_ticket(ticket, "<after-handler@test.mimer.nu>")

        self.assertEqual(self._addresses(to_requester), [REQUESTER_ADDRESS])

    def test_requester_mail_on_an_open_ticket_gets_no_automatic_reply(self):
        for stage in (self.stage_solved, self.stage_awaiting_user):
            with self.subTest(stage=stage.name):
                ticket = self._ticket(stage)
                self.flush_tracking()

                with self.mock_mail_gateway():
                    self._mail_from_requester(
                        ticket, f"<open-{ticket.id}@test.mimer.nu>"
                    )
                    self.flush_tracking()

                self.assertEqual(ticket.stage_id, self.stage_user_replied)
                self.assertFalse(self._mails)
                self.assertFalse(self._new_mails)

    def test_requester_post_on_closed_gets_no_automatic_reply(self):
        for from_backend in (True, False):
            with self.subTest(from_backend=from_backend):
                ticket = self._ticket(self.stage_closed)
                self.flush_tracking()

                with self.mock_mail_gateway():
                    send_message_as(
                        self.requester,
                        ticket,
                        "Felet är tillbaka.",
                        suggested_recipients=from_backend,
                    )
                    self.flush_tracking()

                self.assertFalse(
                    [m for m in self._mails if REQUESTER_ADDRESS in recipients(m)]
                )
                self.assertFalse(
                    ticket.message_ids.filtered(
                        lambda message: "Automatiskt svar" in (message.body or "")
                    )
                )
