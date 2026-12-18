from markupsafe import Markup

from odoo.exceptions import AccessError
from odoo.tests import HttpCase, TransactionCase, tagged
from odoo.tools import email_normalize

from odoo.addons.mail.tests.common import MailCase

from .test_access import EMPLOYEE, TEAM_HANDLER, create_user

EMAIL_TEMPLATE = """Return-Path: <{sender}>
To: {to}
From: {sender}
Message-ID: {msg_id}
{extra_headers}Date: Tue, 13 Oct 2026 10:00:00 +0200
MIME-Version: 1.0
Subject: {subject}
Content-Type: text/plain; charset=UTF-8

{body}
"""

SENDER = "Anna Andersson <anna.andersson@mimer.nu>"
SUPPLIER = "Leverantör AB <support@leverantor.example>"
SUPPLIER_ADDRESS = "support@leverantor.example"
HANDLER_PASSWORD = "it-handlaggare-test"


def process_mail(
    env, to, subject, msg_id, sender=SENDER, body="Skrivaren fungerar inte.", extra=""
):
    """Feed one incoming mail to the gateway. ``env`` decides who runs it:
    the superuser, as the fetchmail cron does, or the user who clicked
    "Fetch now" on the incoming mail server."""
    message = EMAIL_TEMPLATE.format(
        sender=sender,
        to=to,
        msg_id=msg_id,
        extra_headers=extra,
        subject=subject,
        body=body,
    )
    return env["mail.thread"].message_process(None, message)


def reply_headers(message_id):
    return f"In-Reply-To: {message_id}\nReferences: {message_id}\n"


def send_message_as(user, ticket, body, suggested_recipients=True):
    """Post on the ticket the way the chatter does for ``user``.

    Mirrors the client and the /mail/message/post route: the backend's "Send
    message" sends every suggested recipient as an email address, the route
    turns the addresses into partners (creating a missing one only for a user
    with Contact Creation), keeps the ones the user may read and posts in sudo
    once the user's access to the ticket is checked. The portal chatter loads
    no suggested recipients: pass ``suggested_recipients=False`` for it.
    TestItAnswerOverChatterRoutes runs the same answer through the real
    routes.
    """
    Ticket = ticket.env["helpdesk.ticket"].with_user(user)
    ticket_su = Ticket.browse(ticket.id).sudo()
    operation = ticket_su._mail_get_operation_for_mail_message_operation("create")[
        ticket_su
    ]
    thread = Ticket._get_thread_with_access(ticket.id, mode=operation)
    if not thread:
        raise AccessError(f"{user.login} may not post on ticket {ticket.id}")
    values = {
        "body": Markup("<p>%s</p>") % body,
        "message_type": "comment",
        "subtype_xmlid": "mail.mt_comment",
        "email_add_signature": True,
    }
    if suggested_recipients:
        suggested = thread._message_get_suggested_recipients(
            reply_discussion=True, no_create=True
        )
        emails = [recipient["email"] for recipient in suggested]
        if not all(emails):
            raise ValueError("The composer does not send to a recipient without email")
        if emails:
            partners = thread._partner_find_from_emails_single(
                emails, no_create=not user.has_group("base.group_partner_manager")
            )
            values["partner_ids"] = partners.filtered(
                lambda partner: partner.has_access("read")
            ).ids
    if not Ticket._get_thread_with_access(ticket.id, mode="write"):
        thread = thread.with_context(
            mail_post_autofollow_author_skip=True, mail_post_autofollow=False
        )
    return thread.sudo().message_post(**values)


@tagged("onecore", "post_install", "-at_install")
class TestHelpdeskMailGateway(TransactionCase):
    """Incoming mail must become IT tickets and replies must land on the same
    ticket, with all onecore modules installed (onecore_mail_extension
    overrides mail.message.create for every model)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        alias_domain = cls.env["mail.alias.domain"].create({"name": "test.mimer.nu"})
        cls.env.company.alias_domain_id = alias_domain
        cls.team = cls.env["helpdesk.ticket.team"].create(
            {"name": "IT", "alias_name": "it-test"}
        )
        cls.team_address = "it-test@test.mimer.nu"
        cls.Ticket = cls.env["helpdesk.ticket"]

    def _process(self, subject, msg_id, body="Skrivaren fungerar inte.", extra=""):
        return process_mail(
            self.env, self.team_address, subject, msg_id, body=body, extra=extra
        )

    def test_incoming_mail_creates_ticket_in_alias_team(self):
        ticket_id = self._process("Skrivaren på plan 3", "<first@test.mimer.nu>")

        ticket = self.Ticket.browse(ticket_id)
        self.assertEqual(ticket._name, "helpdesk.ticket")
        self.assertEqual(ticket.team_id, self.team)
        self.assertEqual(ticket.name, "Skrivaren på plan 3")
        self.assertIn("anna.andersson@mimer.nu", ticket.partner_email)

    def test_reply_lands_on_the_same_ticket(self):
        ticket_id = self._process("Skrivaren på plan 3", "<first@test.mimer.nu>")
        tickets_before = self.Ticket.search_count([])

        reply_id = self._process(
            "Re: Skrivaren på plan 3",
            "<reply@test.mimer.nu>",
            body="Nu fungerar den igen, tack!",
            extra=reply_headers("<first@test.mimer.nu>"),
        )

        self.assertEqual(reply_id, ticket_id)
        self.assertEqual(self.Ticket.search_count([]), tickets_before)
        ticket = self.Ticket.browse(ticket_id)
        self.assertIn(
            "<reply@test.mimer.nu>", ticket.message_ids.mapped("message_id")
        )


@tagged("onecore", "post_install", "-at_install")
class TestItMailRoundTrip(MailCase):
    """Mail in and out on the real IT team, for a known contact and for an
    employee notified by email: a mail to the team's alias becomes a ticket,
    the handler's "Send message" reaches the requester with the alias as
    Reply-To, and the requester's reply to that mail comes back to the same
    ticket."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        alias_domain = cls.env["mail.alias.domain"].create({"name": "test.mimer.nu"})
        cls.env.company.alias_domain_id = alias_domain
        cls.team = cls.env.ref("onecore_helpdesk.team_it")
        cls.team.alias_name = "it-roundtrip-test"
        cls.team_address = "it-roundtrip-test@test.mimer.nu"
        cls.Ticket = cls.env["helpdesk.ticket"]
        cls.handler = create_user(
            cls.env, "IT-handläggare", "it.handlaggare@test.mimer.nu", TEAM_HANDLER
        )
        cls.team.user_ids = [(4, cls.handler.id)]

    def _ticket_from_mail(self, sender, msg_id="<first@test.mimer.nu>", extra=""):
        ticket_id = process_mail(
            self.env,
            self.team_address,
            "Skrivaren på plan 3",
            msg_id,
            sender=sender,
            extra=extra,
        )
        return self.Ticket.browse(ticket_id)

    def _answer(self, ticket):
        """The handler's "Send message": the posted answer and the mails that
        left Odoo because of it."""
        with self.mock_mail_gateway():
            answer = send_message_as(
                self.handler, ticket, "Har du provat att starta om skrivaren?"
            )
        return answer, self._mails

    def _assert_round_trip(self, sender):
        requester_address = email_normalize(sender)
        ticket = self._ticket_from_mail(sender)
        self.assertEqual(ticket.team_id, self.team)
        self.assertEqual(email_normalize(ticket.partner_email), requester_address)

        answer, mails = self._answer(ticket)

        self.assertEqual(len(mails), 1)
        mail = mails[0]
        self.assertEqual(
            [email_normalize(address) for address in mail["email_to"]],
            [requester_address],
        )
        self.assertEqual(email_normalize(mail["reply_to"]), self.team_address)
        self.assertEqual(mail["message_id"], answer.message_id)

        tickets_before = self.Ticket.search_count([])
        reply_id = process_mail(
            self.env,
            self.team_address,
            "Re: Skrivaren på plan 3",
            "<reply@test.mimer.nu>",
            sender=sender,
            body="Ja, men den skriver fortfarande inte ut.",
            extra=reply_headers(mail["message_id"]),
        )

        self.assertEqual(reply_id, ticket.id)
        self.assertEqual(self.Ticket.search_count([]), tickets_before)
        self.assertIn(
            "<reply@test.mimer.nu>", ticket.message_ids.mapped("message_id")
        )
        return ticket

    def test_round_trip_with_a_known_contact(self):
        contact = self.env["res.partner"].create(
            {"name": "Anna Andersson", "email": "anna.andersson@mimer.nu"}
        )
        self.assertFalse(contact.user_ids)

        ticket = self._assert_round_trip(SENDER)

        self.assertEqual(ticket.partner_id, contact)

    def test_round_trip_with_an_employee_notified_by_email(self):
        employee = create_user(
            self.env, "Anställd A", "anstalld.a@test.mimer.nu", EMPLOYEE
        )
        employee.notification_type = "email"

        ticket = self._assert_round_trip("Anställd A <anstalld.a@test.mimer.nu>")

        self.assertEqual(ticket.partner_id, employee.partner_id)

    # IT's answers reach everyone outside IT by email

    def _inbox_user(self, name, login, group_xmlid):
        """A user notified in Odoo's inbox, as SSO creates employees."""
        user = create_user(self.env, name, login, group_xmlid)
        user.notification_type = "inbox"
        return user

    def _mails_to(self, mails, address):
        return [
            mail
            for mail in mails
            if address in [email_normalize(to) for to in mail["email_to"]]
        ]

    def test_round_trip_with_an_employee_left_on_inbox_notification(self):
        employee = self._inbox_user(
            "Anställd A", "anstalld.a@test.mimer.nu", EMPLOYEE
        )

        ticket = self._assert_round_trip("Anställd A <anstalld.a@test.mimer.nu>")

        self.assertEqual(ticket.partner_id, employee.partner_id)

    def test_answer_reaches_an_inbox_employee_following_as_cc(self):
        self.env["res.partner"].create(
            {"name": "Anna Andersson", "email": "anna.andersson@mimer.nu"}
        )
        employee = self._inbox_user(
            "Anställd B", "anstalld.b@test.mimer.nu", EMPLOYEE
        )
        ticket = self._ticket_from_mail(SENDER, extra="Cc: anstalld.b@test.mimer.nu\n")
        self.assertIn(employee.partner_id, ticket.message_partner_ids)

        _answer, mails = self._answer(ticket)

        self.assertEqual(len(self._mails_to(mails, "anstalld.b@test.mimer.nu")), 1)

    def test_answer_stays_in_the_inbox_of_a_following_handler(self):
        self.env["res.partner"].create(
            {"name": "Anna Andersson", "email": "anna.andersson@mimer.nu"}
        )
        colleague = self._inbox_user(
            "IT-kollega", "it.kollega@test.mimer.nu", TEAM_HANDLER
        )
        self.team.user_ids = [(4, colleague.id)]
        ticket = self._ticket_from_mail(SENDER)
        ticket.message_subscribe(partner_ids=colleague.partner_id.ids)

        answer, mails = self._answer(ticket)

        notification = answer.notification_ids.filtered(
            lambda n: n.res_partner_id == colleague.partner_id
        )
        self.assertEqual(notification.mapped("notification_type"), ["inbox"])
        self.assertFalse(self._mails_to(mails, "it.kollega@test.mimer.nu"))

    def test_note_mention_stays_in_the_inbox_of_an_employee(self):
        employee = self._inbox_user(
            "Anställd B", "anstalld.b@test.mimer.nu", EMPLOYEE
        )
        ticket = self._ticket_from_mail(SENDER)

        with self.mock_mail_gateway():
            note = ticket.with_user(self.handler).message_post(
                body="Kan du titta på den här?",
                message_type="comment",
                subtype_xmlid="mail.mt_note",
                partner_ids=employee.partner_id.ids,
            )

        notification = note.notification_ids.filtered(
            lambda n: n.res_partner_id == employee.partner_id
        )
        self.assertEqual(notification.mapped("notification_type"), ["inbox"])
        self.assertFalse(self._mails_to(self._mails, "anstalld.b@test.mimer.nu"))

    # the requester's answer reaches IT handlers on "I Odoo" by email

    FIRST_MESSAGE_ID = "<first@test.mimer.nu>"

    def _following_inbox_handler(self, ticket):
        """The team's handler, notified in Odoo's inbox, following ``ticket``."""
        self.handler.notification_type = "inbox"
        ticket.message_subscribe(partner_ids=self.handler.partner_id.ids)
        return self.handler

    def _answered_by_mail(self, ticket, sender=SENDER, extra="", msg_id=None):
        """The sender mails an answer to the ticket's first mail: the posted
        message and the mails that left Odoo because of it."""
        msg_id = msg_id or "<answer@test.mimer.nu>"
        with self.mock_mail_gateway():
            ticket_id = process_mail(
                self.env,
                self.team_address,
                "Re: Skrivaren på plan 3",
                msg_id,
                sender=sender,
                body="Det fungerar fortfarande inte.",
                extra=reply_headers(self.FIRST_MESSAGE_ID) + extra,
            )
        self.assertEqual(ticket_id, ticket.id)
        message = ticket.message_ids.filtered(lambda m: m.message_id == msg_id)
        self.assertEqual(len(message), 1)
        return message, self._mails

    def _handler_notification(self, message):
        return message.notification_ids.filtered(
            lambda n: n.res_partner_id == self.handler.partner_id
        )

    def _assert_handler_mailed_once(self, message, mails):
        self.assertEqual(
            self._handler_notification(message).mapped("notification_type"),
            ["email"],
        )
        self.assertEqual(len(self._mails_to(mails, "it.handlaggare@test.mimer.nu")), 1)

    def _assert_handler_not_mailed(self, message, mails):
        self.assertEqual(
            self._handler_notification(message).mapped("notification_type"),
            ["inbox"],
        )
        self.assertFalse(self._mails_to(mails, "it.handlaggare@test.mimer.nu"))

    def test_contact_requester_answer_mails_a_handler_on_inbox(self):
        self.env["res.partner"].create(
            {"name": "Anna Andersson", "email": "anna.andersson@mimer.nu"}
        )
        ticket = self._ticket_from_mail(SENDER)
        self._following_inbox_handler(ticket)

        message, mails = self._answered_by_mail(ticket)

        self._assert_handler_mailed_once(message, mails)

    def test_employee_requester_answer_mails_a_handler_on_inbox(self):
        self._inbox_user("Anställd A", "anstalld.a@test.mimer.nu", EMPLOYEE)
        sender = "Anställd A <anstalld.a@test.mimer.nu>"
        ticket = self._ticket_from_mail(sender)
        self._following_inbox_handler(ticket)

        message, mails = self._answered_by_mail(ticket, sender=sender)

        self._assert_handler_mailed_once(message, mails)

    def test_portal_answer_of_an_employee_mails_a_handler_on_inbox(self):
        employee = self._inbox_user(
            "Anställd A", "anstalld.a@test.mimer.nu", EMPLOYEE
        )
        ticket = self._ticket_from_mail("Anställd A <anstalld.a@test.mimer.nu>")
        self._following_inbox_handler(ticket)

        with self.mock_mail_gateway():
            message = send_message_as(
                employee, ticket, "Jag har provat det.", suggested_recipients=False
            )
        mails = self._mails

        self._assert_handler_mailed_once(message, mails)

    def test_answer_of_a_cc_colleague_mails_a_handler_on_inbox(self):
        self.env["res.partner"].create(
            {"name": "Anna Andersson", "email": "anna.andersson@mimer.nu"}
        )
        self._inbox_user("Anställd B", "anstalld.b@test.mimer.nu", EMPLOYEE)
        ticket = self._ticket_from_mail(SENDER, extra="Cc: anstalld.b@test.mimer.nu\n")
        self._following_inbox_handler(ticket)

        message, mails = self._answered_by_mail(
            ticket, sender="Anställd B <anstalld.b@test.mimer.nu>"
        )

        self._assert_handler_mailed_once(message, mails)

    def test_answer_of_a_supplier_mails_a_handler_on_inbox(self):
        ticket = self._ticket_from_mail(SUPPLIER)
        self._following_inbox_handler(ticket)

        message, mails = self._answered_by_mail(ticket, sender=SUPPLIER)

        self._assert_handler_mailed_once(message, mails)

    def test_answer_on_a_closed_ticket_stays_in_the_inbox_of_a_handler(self):
        contact = self.env["res.partner"].create(
            {"name": "Anna Andersson", "email": "anna.andersson@mimer.nu"}
        )
        ticket = self._ticket_from_mail(SENDER)
        self._following_inbox_handler(ticket)
        ticket.stage_id = self.env.ref("onecore_helpdesk.stage_closed")
        template = self.env.ref("onecore_helpdesk.mail_template_closed_reply")
        subject = template._render_field("subject", ticket.ids)[ticket.id]

        message, mails = self._answered_by_mail(ticket)

        self._assert_handler_not_mailed(message, mails)
        replies = self._new_mails.filtered(lambda mail: mail.subject == subject)
        self.assertEqual(
            [email_normalize(mail.email_to) for mail in replies],
            [email_normalize(contact.email)],
        )

    def test_new_tickets_stay_in_the_inbox_of_a_following_handler(self):
        self.env["res.partner"].create(
            {"name": "Anna Andersson", "email": "anna.andersson@mimer.nu"}
        )
        self.handler.notification_type = "inbox"
        self.team.message_subscribe(partner_ids=self.handler.partner_id.ids)

        with self.mock_mail_gateway():
            ticket = self._ticket_from_mail(SENDER)
            portal_ticket = self.Ticket.create(
                {
                    "name": "Skärmen flimrar",
                    "description": "Den flimrar.",
                    "team_id": self.team.id,
                    "partner_id": self.env.ref("base.partner_admin").id,
                }
            )
        mails = self._mails

        self.assertIn(self.handler.partner_id, ticket.message_partner_ids)
        self.assertIn(self.handler.partner_id, portal_ticket.message_partner_ids)
        self.assertFalse(self._mails_to(mails, "it.handlaggare@test.mimer.nu"))

    def test_note_mention_of_an_it_colleague_stays_in_the_inbox(self):
        colleague = self._inbox_user(
            "IT-kollega", "it.kollega@test.mimer.nu", TEAM_HANDLER
        )
        self.team.user_ids = [(4, colleague.id)]
        ticket = self._ticket_from_mail(SENDER)

        with self.mock_mail_gateway():
            note = ticket.with_user(self.handler).message_post(
                body="Kan du titta på den här?",
                message_type="comment",
                subtype_xmlid="mail.mt_note",
                partner_ids=colleague.partner_id.ids,
            )

        notification = note.notification_ids.filtered(
            lambda n: n.res_partner_id == colleague.partner_id
        )
        self.assertEqual(notification.mapped("notification_type"), ["inbox"])
        self.assertFalse(self._mails_to(self._mails, "it.kollega@test.mimer.nu"))

    def test_handlers_own_answer_does_not_mail_the_handler(self):
        self.env["res.partner"].create(
            {"name": "Anna Andersson", "email": "anna.andersson@mimer.nu"}
        )
        ticket = self._ticket_from_mail(SENDER)
        self._following_inbox_handler(ticket)

        answer, mails = self._answer(ticket)

        self.assertFalse(self._handler_notification(answer))
        self.assertFalse(self._mails_to(mails, "it.handlaggare@test.mimer.nu"))

    def test_answer_mails_a_handler_on_email_exactly_once(self):
        self.env["res.partner"].create(
            {"name": "Anna Andersson", "email": "anna.andersson@mimer.nu"}
        )
        ticket = self._ticket_from_mail(SENDER)
        self.handler.notification_type = "email"
        ticket.message_subscribe(partner_ids=self.handler.partner_id.ids)

        message, mails = self._answered_by_mail(ticket)

        self._assert_handler_mailed_once(message, mails)

    def test_handler_in_cc_of_the_answer_gets_no_mail_from_odoo(self):
        self.env["res.partner"].create(
            {"name": "Anna Andersson", "email": "anna.andersson@mimer.nu"}
        )
        ticket = self._ticket_from_mail(SENDER)
        self._following_inbox_handler(ticket)

        message, mails = self._answered_by_mail(
            ticket, extra="Cc: it.handlaggare@test.mimer.nu\n"
        )

        self.assertFalse(self._mails_to(mails, "it.handlaggare@test.mimer.nu"))

    def test_answer_is_not_copied_to_the_requester(self):
        self.env["res.partner"].create(
            {"name": "Anna Andersson", "email": "anna.andersson@mimer.nu"}
        )
        ticket = self._ticket_from_mail(SENDER)
        self._following_inbox_handler(ticket)

        _message, mails = self._answered_by_mail(ticket)

        self.assertFalse(self._mails_to(mails, "anna.andersson@mimer.nu"))

    def test_p1_alarm_is_the_only_mail_to_a_following_handler(self):
        self.env["res.partner"].create(
            {"name": "Anna Andersson", "email": "anna.andersson@mimer.nu"}
        )
        ticket = self._ticket_from_mail(SENDER)
        self._following_inbox_handler(ticket)

        with self.mock_mail_gateway():
            ticket.priority = "3"
        mails = self._mails

        alarms = self._new_mails.filtered(
            lambda mail: mail.subject.startswith("P1:")
            and mail.recipient_ids == self.handler.partner_id
        )
        self.assertEqual(len(alarms), 1)
        self.assertFalse(self._mails_to(mails, "it.handlaggare@test.mimer.nu"))
        self.assertEqual(
            len(
                self._new_mails.filtered(
                    lambda mail: self.handler.partner_id in mail.recipient_ids
                )
            ),
            1,
        )

    def test_automatic_reply_of_the_requester_stays_in_the_inbox(self):
        self.env["res.partner"].create(
            {"name": "Anna Andersson", "email": "anna.andersson@mimer.nu"}
        )
        ticket = self._ticket_from_mail(SENDER)
        self._following_inbox_handler(ticket)

        message, mails = self._answered_by_mail(
            ticket, extra="Auto-Submitted: auto-replied\n"
        )

        self._assert_handler_not_mailed(message, mails)

    def test_context_key_does_not_stop_a_portal_answer_mailing_a_handler(self):
        employee = self._inbox_user(
            "Anställd A", "anstalld.a@test.mimer.nu", EMPLOYEE
        )
        ticket = self._ticket_from_mail("Anställd A <anstalld.a@test.mimer.nu>")
        self._following_inbox_handler(ticket)

        with self.mock_mail_gateway():
            message = send_message_as(
                employee,
                ticket.with_context(automated_mail=True),
                "Jag har provat det.",
                suggested_recipients=False,
            )
        mails = self._mails

        self._assert_handler_mailed_once(message, mails)

    # an unknown sender gets a contact

    def _contacts_with_email(self, address):
        return self.env["res.partner"].search([("email_normalized", "=", address)])

    def test_mail_from_an_unknown_sender_creates_their_contact(self):
        self.assertFalse(self._contacts_with_email(SUPPLIER_ADDRESS))

        ticket = self._ticket_from_mail(SUPPLIER)

        contact = self._contacts_with_email(SUPPLIER_ADDRESS)
        self.assertEqual(len(contact), 1)
        self.assertEqual(ticket.partner_id, contact)
        self.assertEqual(contact.name, "Leverantör AB")
        self.assertEqual(contact.email, SUPPLIER_ADDRESS)
        first_message = ticket.message_ids.filtered(
            lambda m: m.message_id == "<first@test.mimer.nu>"
        )
        self.assertEqual(first_message.author_id, contact)

    def test_round_trip_with_an_unknown_sender(self):
        self.assertFalse(self.handler.has_group("base.group_partner_manager"))

        self._assert_round_trip(SUPPLIER)

    def test_second_mail_from_an_unknown_sender_reuses_the_contact(self):
        first = self._ticket_from_mail(SUPPLIER)
        second = self._ticket_from_mail(SUPPLIER, msg_id="<second@test.mimer.nu>")

        self.assertNotEqual(second, first)
        contact = self._contacts_with_email(SUPPLIER_ADDRESS)
        self.assertEqual(len(contact), 1)
        self.assertEqual(first.partner_id, contact)
        self.assertEqual(second.partner_id, contact)

    def test_mail_from_a_known_contact_creates_no_contact(self):
        contact = self.env["res.partner"].create(
            {"name": "Anna Andersson", "email": "anna.andersson@mimer.nu"}
        )
        partners_before = self.env["res.partner"].search_count([])

        ticket = self._ticket_from_mail(SENDER)

        self.assertEqual(ticket.partner_id, contact)
        self.assertEqual(self.env["res.partner"].search_count([]), partners_before)


@tagged("onecore", "post_install", "-at_install")
class TestItAnswerOverChatterRoutes(HttpCase, MailCase):
    """The handler's answer through the routes the backend chatter calls,
    /mail/data for the suggested recipients and /mail/message/post for the
    post: the same answer that ``send_message_as`` mirrors, for a known
    contact."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        alias_domain = cls.env["mail.alias.domain"].create({"name": "test.mimer.nu"})
        cls.env.company.alias_domain_id = alias_domain
        cls.team = cls.env.ref("onecore_helpdesk.team_it")
        cls.team.alias_name = "it-routes-test"
        cls.team_address = "it-routes-test@test.mimer.nu"
        cls.handler = create_user(
            cls.env,
            "IT-handläggare",
            "it.handlaggare@test.mimer.nu",
            TEAM_HANDLER,
            password=HANDLER_PASSWORD,
        )
        cls.team.user_ids = [(4, cls.handler.id)]

    def _suggested_recipients(self, ticket):
        data = self.make_jsonrpc_request(
            "/mail/data",
            {
                "fetch_params": [
                    [
                        "mail.thread",
                        {
                            "thread_model": "helpdesk.ticket",
                            "thread_id": ticket.id,
                            "request_list": ["suggestedRecipients"],
                        },
                    ]
                ]
            },
        )
        thread = next(t for t in data["mail.thread"] if t["id"] == ticket.id)
        return thread["suggestedRecipients"]

    def test_answer_reaches_a_known_contact_and_the_reply_comes_back(self):
        self.env["res.partner"].create(
            {"name": "Anna Andersson", "email": "anna.andersson@mimer.nu"}
        )
        ticket = self.env["helpdesk.ticket"].browse(
            process_mail(
                self.env,
                self.team_address,
                "Skrivaren på plan 3",
                "<first@test.mimer.nu>",
            )
        )
        self.authenticate(self.handler.login, HANDLER_PASSWORD)

        suggested = self._suggested_recipients(ticket)
        with self.mock_mail_gateway():
            posted = self.make_jsonrpc_request(
                "/mail/message/post",
                {
                    "thread_model": "helpdesk.ticket",
                    "thread_id": ticket.id,
                    "post_data": {
                        "body": "<p>Har du provat att starta om skrivaren?</p>",
                        "email_add_signature": True,
                        "message_type": "comment",
                        "subtype_xmlid": "mail.mt_comment",
                        "partner_emails": [r["email"] for r in suggested],
                    },
                },
            )
        mails = self._mails

        self.assertEqual(
            [recipient["email"] for recipient in suggested],
            ["anna.andersson@mimer.nu"],
        )
        self.assertEqual(len(mails), 1)
        self.assertEqual(
            [email_normalize(address) for address in mails[0]["email_to"]],
            ["anna.andersson@mimer.nu"],
        )
        self.assertEqual(email_normalize(mails[0]["reply_to"]), self.team_address)
        answer = self.env["mail.message"].browse(posted["message_id"])
        self.assertEqual(answer.author_id, self.handler.partner_id)
        self.assertEqual(mails[0]["message_id"], answer.message_id)

        tickets_before = self.env["helpdesk.ticket"].search_count([])
        reply_id = process_mail(
            self.env,
            self.team_address,
            "Re: Skrivaren på plan 3",
            "<reply@test.mimer.nu>",
            body="Ja, men den skriver fortfarande inte ut.",
            extra=reply_headers(mails[0]["message_id"]),
        )

        self.assertEqual(reply_id, ticket.id)
        self.assertEqual(self.env["helpdesk.ticket"].search_count([]), tickets_before)
        self.assertIn("<reply@test.mimer.nu>", ticket.message_ids.mapped("message_id"))
