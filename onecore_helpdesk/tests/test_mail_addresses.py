from odoo.tests import new_test_user, tagged
from odoo.tools import email_normalize

from odoo.addons.mail.tests.common import MailCase

from .test_mail_gateway import SENDER, process_mail

TEAM_ADDRESS = "it-helpdesk@test.mimer.nu"
PROPERTY_IT_ADDRESS = "FastighetsIT-helpdesk@test.mimer.nu"
NAVET_ADDRESS = "navet.topdesk@test.mimer.nu"


@tagged("onecore", "post_install", "-at_install")
class TestItMailAddresses(MailCase):
    """The IT mail addresses, with the alias names from the module data: a mail
    to each becomes an IT ticket with the category and channel of the
    address."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        alias_domain = cls.env["mail.alias.domain"].create({"name": "test.mimer.nu"})
        cls.env.company.alias_domain_id = alias_domain
        cls.team = cls.env.ref("onecore_helpdesk.team_it")
        # Odoo fills in the domain only for the first one ever created
        aliases = cls.team.alias_id
        for xmlid in ("mail_alias_property_it", "mail_alias_navet"):
            aliases |= cls.env.ref(f"onecore_helpdesk.{xmlid}")
        aliases.alias_domain_id = alias_domain
        cls.Ticket = cls.env["helpdesk.ticket"]

    def _ticket_from_mail(self, to, msg_id="<first@test.mimer.nu>", sender=SENDER):
        # as the fetchmail cron runs the gateway
        env = self.env(context=dict(self.env.context, fetchmail_cron_running=True))
        ticket_id = process_mail(
            env, to, "Skrivaren på plan 3", msg_id, sender=sender
        )
        return self.Ticket.browse(ticket_id)

    def _assert_new_it_ticket(self, ticket, category, channel):
        self.assertEqual(ticket.team_id, self.team)
        self.assertEqual(ticket.category_id, self.env.ref(category))
        self.assertEqual(ticket.channel_id, self.env.ref(channel))
        self.assertEqual(ticket.stage_id, self.env.ref("onecore_helpdesk.stage_new"))

    def test_team_alias_is_it_helpdesk(self):
        self.assertEqual(self.team.alias_name, "it-helpdesk")

    def test_mail_to_it_helpdesk_creates_an_email_ticket(self):
        ticket = self._ticket_from_mail(TEAM_ADDRESS)

        self._assert_new_it_ticket(
            ticket,
            "onecore_helpdesk.category_it_other",
            "helpdesk_mgmt.helpdesk_ticket_channel_email",
        )

    def test_mail_to_property_it_creates_a_property_it_order(self):
        ticket = self._ticket_from_mail(PROPERTY_IT_ADDRESS)

        self._assert_new_it_ticket(
            ticket,
            "onecore_helpdesk.category_property_it_order",
            "helpdesk_mgmt.helpdesk_ticket_channel_email",
        )

    def test_mail_to_navet_creates_a_ticket_with_channel_navet(self):
        ticket = self._ticket_from_mail(NAVET_ADDRESS)

        self._assert_new_it_ticket(
            ticket,
            "onecore_helpdesk.category_it_other",
            "onecore_helpdesk.channel_navet",
        )
        self.assertEqual(ticket.channel_id.name, "Navet")

    def test_mail_to_navet_on_another_domain_matches_the_local_part(self):
        ticket = self._ticket_from_mail("navet.topdesk@other.example")

        self.assertEqual(ticket.team_id, self.team)
        self.assertEqual(
            ticket.channel_id, self.env.ref("onecore_helpdesk.channel_navet")
        )
        self.assertEqual(ticket.stage_id, self.env.ref("onecore_helpdesk.stage_new"))

    def test_answers_are_replied_to_the_team_address(self):
        ticket = self._ticket_from_mail(NAVET_ADDRESS)

        reply_to = ticket._notify_get_reply_to()[ticket.id]

        self.assertEqual(email_normalize(reply_to), TEAM_ADDRESS)

    def test_sender_gets_no_mail_back(self):
        # a mail from a user takes another path through the gateway than one
        # from an address Odoo does not know
        employee = new_test_user(
            self.env,
            "erik.employee",
            name="Erik Eriksson",
            email="erik.eriksson@mimer.nu",
        )
        # an unknown sender gets a contact of their own, without a user
        senders = (
            (SENDER, self.env["res.users"]),
            (employee.email_formatted, employee),
        )
        addresses = (TEAM_ADDRESS, PROPERTY_IT_ADDRESS, NAVET_ADDRESS)
        for sender_number, (sender, user) in enumerate(senders):
            for number, address in enumerate(addresses):
                with self.subTest(sender=sender, address=address):
                    tickets_before = self.Ticket.search_count([])

                    with self.mock_mail_gateway():
                        ticket = self._ticket_from_mail(
                            address,
                            f"<quiet-{sender_number}-{number}@test.mimer.nu>",
                            sender=sender,
                        )

                    self.assertEqual(
                        self.Ticket.search_count([]), tickets_before + 1
                    )
                    self.assertEqual(
                        ticket.partner_id.email_normalized, email_normalize(sender)
                    )
                    self.assertEqual(ticket.partner_id.user_ids, user)
                    # mails that left Odoo, and mails queued to leave later
                    recipients = [
                        email
                        for mail in self._mails
                        for email in mail["email_to"] + mail.get("email_cc", [])
                    ]
                    for mail in self._new_mails:
                        recipients += [mail.email_to or "", mail.email_cc or ""]
                        recipients += [p.email or "" for p in mail.recipient_ids]
                    self.assertNotIn(
                        email_normalize(sender), " ".join(recipients).lower()
                    )

    def test_many_mails_from_one_sender_to_navet_all_become_tickets(self):
        tickets_before = self.Ticket.search_count([])

        with self.mock_mail_gateway():
            for number in range(25):
                self._ticket_from_mail(NAVET_ADDRESS, f"<navet-{number}@test.mimer.nu>")

        self.assertEqual(self.Ticket.search_count([]), tickets_before + 25)
        # helpdesk.ticket has no primary email, so Odoo's loop limit (20 per
        # sender in 120 minutes) does not count new tickets and nothing caps
        # them. That is safe only while creating a ticket sends nothing back.
        self.assertEqual(self._mails, [])
        self.assertFalse(self._new_mails)
