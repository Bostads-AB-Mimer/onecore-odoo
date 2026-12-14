from markupsafe import Markup

from odoo.tests import TransactionCase, tagged

from .test_access import EMPLOYEE, TEAM_HANDLER, create_ticket, create_user
from .test_mail_gateway import process_mail


@tagged("onecore", "post_install", "-at_install")
class TestMailExtensionOnTickets(TransactionCase):
    """onecore_mail_extension changes mail.message for every model, IT tickets
    included."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        alias_domain = cls.env["mail.alias.domain"].create({"name": "test.mimer.nu"})
        cls.env.company.alias_domain_id = alias_domain
        cls.team = cls.env.ref("onecore_helpdesk.team_it")
        cls.team.alias_name = "it-mail-extension-test"
        cls.team_address = "it-mail-extension-test@test.mimer.nu"
        cls.employee = create_user(
            cls.env, "Anställd A", "anstalld.a@test.mimer.nu", EMPLOYEE
        )
        cls.handler = create_user(
            cls.env, "IT-handläggare", "it.handlaggare@test.mimer.nu", TEAM_HANDLER
        )
        cls.team.user_ids = [(4, cls.handler.id)]
        cls.ticket = create_ticket(
            cls.env, "Skrivaren på plan 3", cls.employee.partner_id, cls.team
        )

    def _subscribe_employee(self):
        """Returns the employee's follower row on the ticket."""
        self.ticket.with_user(self.handler).message_subscribe(
            [self.employee.partner_id.id]
        )
        follower = self.ticket.message_follower_ids.filtered(
            lambda f: f.partner_id == self.employee.partner_id
        )
        self.assertEqual(len(follower), 1)
        return follower

    def _post_note(self):
        return self.ticket.with_user(self.handler).message_post(
            body=Markup("<p>Intern notering</p>"),
            message_type="comment",
            subtype_xmlid="mail.mt_note",
        )

    def test_message_without_type_is_created_on_the_ticket(self):
        message = (
            self.env["mail.message"]
            .with_user(self.handler)
            .create({"model": "helpdesk.ticket", "res_id": self.ticket.id, "body": "x"})
        )

        self.assertEqual(message.message_type, "comment")
        self.assertIn(message, self.ticket.message_ids)

    def test_incoming_mail_logs_nothing_from_the_mail_extension(self):
        with self.assertNoLogs("odoo.addons.onecore_mail_extension", "WARNING"):
            ticket_id = process_mail(
                self.env,
                self.team_address,
                "Datorn startar inte",
                "<mail-extension@test.mimer.nu>",
            )

        ticket = self.env["helpdesk.ticket"].browse(ticket_id)
        self.assertEqual(ticket.name, "Datorn startar inte")
        self.assertEqual(ticket.team_id, self.team)

    def test_employee_follower_does_not_follow_internal_notes(self):
        follower = self._subscribe_employee()

        self.assertNotIn(self.env.ref("mail.mt_note"), follower.subtype_ids)

    def test_handler_note_does_not_notify_the_employee(self):
        self._subscribe_employee()

        note = self._post_note()

        self.assertNotIn(
            self.employee.partner_id, note.notification_ids.res_partner_id
        )

    def test_note_on_a_ticket_cannot_be_pinned(self):
        note = self._post_note()

        self.assertFalse(note.with_user(self.handler).can_pin)
