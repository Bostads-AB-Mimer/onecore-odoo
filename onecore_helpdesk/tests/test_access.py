from urllib.parse import urlparse

from lxml import etree

from odoo import http
from odoo.exceptions import AccessError
from odoo.tests import HttpCase, TransactionCase, tagged

EMPLOYEE = "base.group_user"
TEAM_HANDLER = "helpdesk_mgmt.group_helpdesk_user_team"
ALL_TICKETS_HANDLER = "helpdesk_mgmt.group_helpdesk_user"


def create_user(env, name, login, group_xmlid, password=None):
    vals = {
        "name": name,
        "login": login,
        "email": login,
        "group_ids": [(6, 0, [env.ref(group_xmlid).id])],
    }
    if password:
        vals["password"] = password
    return env["res.users"].create(vals)


def create_ticket(env, name, requester, team, category=None):
    """Without a category the ticket gets the team's default category."""
    vals = {
        "name": name,
        "description": "Beskrivning",
        "partner_id": requester.id,
        "team_id": team.id,
    }
    if category:
        vals["category_id"] = category.id
    return env["helpdesk.ticket"].create(vals)


@tagged("onecore", "post_install", "-at_install")
class TestItTicketAccess(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Ticket = cls.env["helpdesk.ticket"]
        cls.team = cls.env.ref("onecore_helpdesk.team_it")
        other_team = cls.env["helpdesk.ticket.team"].create({"name": "Kommunikation"})
        # the new team has no default category, and every ticket needs one
        other_category = cls.env["helpdesk.ticket.category"].create(
            {"name": "Pressfrågor"}
        )

        cls.employee_a = create_user(
            cls.env, "Anställd A", "anstalld.a@test.mimer.nu", EMPLOYEE
        )
        cls.employee_b = create_user(
            cls.env, "Anställd B", "anstalld.b@test.mimer.nu", EMPLOYEE
        )
        cls.handler_1 = create_user(
            cls.env, "IT-handläggare 1", "it.handlaggare1@test.mimer.nu", TEAM_HANDLER
        )
        cls.handler_2 = create_user(
            cls.env, "IT-handläggare 2", "it.handlaggare2@test.mimer.nu", TEAM_HANDLER
        )
        cls.all_tickets_handler = create_user(
            cls.env,
            "Helpdesk-användare",
            "helpdesk.anvandare@test.mimer.nu",
            ALL_TICKETS_HANDLER,
        )
        cls.team.user_ids = [(4, cls.handler_1.id), (4, cls.handler_2.id)]

        cls.ticket = create_ticket(
            cls.env, "Skrivaren på plan 3", cls.employee_a.partner_id, cls.team
        )
        outside_requester = cls.env["res.partner"].create({"name": "Extern beställare"})
        cls.other_team_ticket = create_ticket(
            cls.env,
            "Pressmeddelande",
            outside_requester,
            other_team,
            category=other_category,
        )
        cls.all_tickets = cls.ticket | cls.other_team_ticket

    def test_requester_sees_own_ticket(self):
        self.assertNotIn(self.employee_a.partner_id, self.ticket.message_partner_ids)

        self.ticket.with_user(self.employee_a).check_access("read")
        self.assertEqual(self.Ticket.with_user(self.employee_a).search([]), self.ticket)

    def test_another_employee_sees_nothing(self):
        self.assertFalse(self.Ticket.with_user(self.employee_b).search([]))
        with self.assertRaises(AccessError):
            self.ticket.with_user(self.employee_b).read(["name"])

    def test_follower_sees_the_ticket(self):
        self.ticket.message_subscribe(partner_ids=self.employee_b.partner_id.ids)

        self.ticket.with_user(self.employee_b).check_access("read")
        self.assertEqual(self.Ticket.with_user(self.employee_b).search([]), self.ticket)

    def test_employee_cannot_change_tickets_in_the_backend(self):
        with self.assertRaises(AccessError):
            self.ticket.with_user(self.employee_a).write({"name": "Ny rubrik"})
        with self.assertRaises(AccessError):
            self.Ticket.with_user(self.employee_a).create(
                {"name": "Ny skärm", "description": "Beskrivning"}
            )

    def test_team_handler_sees_the_team_tickets_only(self):
        visible = self.Ticket.with_user(self.handler_1).search(
            [("id", "in", self.all_tickets.ids)]
        )

        self.assertEqual(visible, self.ticket)

    def test_team_handler_can_take_over_a_colleagues_ticket(self):
        self.ticket.user_id = self.handler_1

        colleague_view = self.Ticket.with_user(self.handler_2).search(
            [("user_id", "=", self.handler_1.id)]
        )
        self.assertEqual(colleague_view, self.ticket)

        colleague_view.user_id = self.handler_2
        self.assertEqual(self.ticket.user_id, self.handler_2)

    def test_all_tickets_handler_sees_every_team(self):
        visible = self.Ticket.with_user(self.all_tickets_handler).search(
            [("id", "in", self.all_tickets.ids)]
        )

        self.assertEqual(visible, self.all_tickets)


@tagged("onecore", "post_install", "-at_install")
class TestItTicketPortalAccess(HttpCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        team = cls.env.ref("onecore_helpdesk.team_it")
        employee_a = create_user(
            cls.env,
            "Anställd A",
            "anstalld.a@test.mimer.nu",
            EMPLOYEE,
            password="anstalld-a-test",
        )
        employee_b = create_user(
            cls.env, "Anställd B", "anstalld.b@test.mimer.nu", EMPLOYEE
        )
        cls.own_ticket = create_ticket(
            cls.env, "Skrivaren på plan 3", employee_a.partner_id, team
        )
        cls.colleague_ticket = create_ticket(
            cls.env, "Ny dockningsstation", employee_b.partner_id, team
        )

    def setUp(self):
        super().setUp()
        self.authenticate("anstalld.a@test.mimer.nu", "anstalld-a-test")

    def test_my_tickets_lists_only_own_tickets(self):
        response = self.url_open("/my/tickets")

        self.assertEqual(response.status_code, 200)
        self.assertIn("Skrivaren på plan 3", response.text)
        self.assertNotIn("Ny dockningsstation", response.text)

    def test_ticket_page_opens_only_for_own_ticket(self):
        response = self.url_open(f"/my/ticket/{self.own_ticket.id}")
        self.assertEqual(response.status_code, 200)
        self.assertIn("Skrivaren på plan 3", response.text)

        response = self.url_open(
            f"/my/ticket/{self.colleague_ticket.id}", allow_redirects=False
        )
        self.assertEqual(response.status_code, 303)
        self.assertTrue(response.headers["Location"].endswith("/my"))


@tagged("onecore", "post_install", "-at_install")
class TestItTicketPortalClose(HttpCase):
    """The close link on the portal ticket page: a POST with a CSRF token, by
    someone who can read the ticket, to a status the ticket's team offers for
    closing from the portal."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        team = cls.env.ref("onecore_helpdesk.team_it")
        cls.stage_closed = cls.env.ref("onecore_helpdesk.stage_closed")
        # archived by onecore_helpdesk, close_from_portal in helpdesk_mgmt
        cls.stage_done = cls.env.ref("helpdesk_mgmt.helpdesk_ticket_stage_done")
        cls.employee_a = create_user(
            cls.env,
            "Anställd A",
            "anstalld.a@test.mimer.nu",
            EMPLOYEE,
            password="anstalld-a-test",
        )
        employee_b = create_user(
            cls.env, "Anställd B", "anstalld.b@test.mimer.nu", EMPLOYEE
        )
        cls.own_ticket = create_ticket(
            cls.env, "Skrivaren på plan 3", cls.employee_a.partner_id, team
        )
        cls.colleague_ticket = create_ticket(
            cls.env, "Ny dockningsstation", employee_b.partner_id, team
        )
        cls.start_stage = cls.own_ticket.stage_id

    def setUp(self):
        super().setUp()
        self.authenticate("anstalld.a@test.mimer.nu", "anstalld-a-test")

    def _offer_closed_stage(self):
        self.stage_closed.close_from_portal = True

    def _close(self, ticket_id, stage, method="POST", with_token=True):
        data = {"ticket_id": str(ticket_id), "stage_id": str(stage.id)}
        if method == "GET":
            query = "&".join(f"{key}={value}" for key, value in data.items())
            return self.url_open(f"/ticket/close?{query}", allow_redirects=False)
        if with_token:
            data["csrf_token"] = http.Request.csrf_token(self)
        return self.url_open("/ticket/close", data=data, allow_redirects=False)

    def _stage(self, ticket):
        ticket.invalidate_recordset(["stage_id"])
        return ticket.stage_id

    def assertRedirectsToTicket(self, response, ticket):
        self.assertIn(response.status_code, (302, 303))
        self.assertEqual(
            urlparse(response.headers["Location"]).path, f"/my/ticket/{ticket.id}"
        )

    def test_no_status_closes_from_the_portal_with_the_seeded_statuses(self):
        # OCA's Done and Cancelled are archived but carry close_from_portal
        self.assertTrue(self.stage_done.close_from_portal)
        self.assertFalse(self.stage_done.active)

        stages = self.own_ticket.with_user(self.employee_a)._portal_close_stages()

        self.assertEqual(stages, self.env["helpdesk.ticket.stage"])

    def test_a_flagged_status_closes_from_the_portal_until_the_ticket_is_closed(self):
        self._offer_closed_stage()
        ticket = self.own_ticket.with_user(self.employee_a)

        self.assertEqual(ticket._portal_close_stages(), self.stage_closed)

        self.own_ticket.stage_id = self.stage_closed

        self.assertEqual(ticket._portal_close_stages(), self.env["helpdesk.ticket.stage"])

    def test_ticket_page_close_form_posts_with_a_csrf_token(self):
        view = self.env.ref("helpdesk_mgmt.portal_helpdesk_ticket_page")

        arch = etree.fromstring(view.get_combined_arch())
        forms = arch.xpath("//div[@name='ticket_close_buttons']//form")

        self.assertEqual(len(forms), 1)
        self.assertEqual(forms[0].get("method", "").lower(), "post")
        tokens = forms[0].xpath(".//input[@name='csrf_token']")
        self.assertEqual(len(tokens), 1)
        self.assertEqual(tokens[0].get("type"), "hidden")
        self.assertIn("request.csrf_token()", tokens[0].get("t-att-value", ""))

    def test_get_does_not_close_a_colleagues_ticket(self):
        self._close(self.colleague_ticket.id, self.stage_done, method="GET")

        self.assertEqual(self._stage(self.colleague_ticket), self.start_stage)

    def test_get_does_not_close_own_ticket(self):
        self._offer_closed_stage()

        response = self._close(self.own_ticket.id, self.stage_closed, method="GET")

        self.assertEqual(response.status_code, 405)
        self.assertEqual(self._stage(self.own_ticket), self.start_stage)

    def test_post_without_csrf_token_does_not_close(self):
        self._offer_closed_stage()

        self._close(self.own_ticket.id, self.stage_closed, with_token=False)

        self.assertEqual(self._stage(self.own_ticket), self.start_stage)

    def test_post_does_not_close_a_ticket_the_employee_cannot_read(self):
        self._offer_closed_stage()

        response = self._close(self.colleague_ticket.id, self.stage_closed)

        self.assertEqual(response.status_code, 404)
        self.assertEqual(self._stage(self.colleague_ticket), self.start_stage)

    def test_post_to_a_status_not_offered_changes_nothing(self):
        response = self._close(self.own_ticket.id, self.stage_done)

        self.assertRedirectsToTicket(response, self.own_ticket)
        self.assertEqual(self._stage(self.own_ticket), self.start_stage)

    def test_post_closes_own_ticket_to_an_offered_status(self):
        self._offer_closed_stage()

        response = self._close(self.own_ticket.id, self.stage_closed)

        self.assertRedirectsToTicket(response, self.own_ticket)
        self.assertEqual(self._stage(self.own_ticket), self.stage_closed)

    def test_follower_closes_a_followed_ticket(self):
        self._offer_closed_stage()
        self.colleague_ticket.message_subscribe(
            partner_ids=self.employee_a.partner_id.ids
        )

        response = self._close(self.colleague_ticket.id, self.stage_closed)

        self.assertRedirectsToTicket(response, self.colleague_ticket)
        self.assertEqual(self._stage(self.colleague_ticket), self.stage_closed)

    def test_post_with_a_ticket_id_that_is_not_a_number_is_not_found(self):
        self._offer_closed_stage()
        data = {
            "ticket_id": "abc",
            "stage_id": str(self.stage_closed.id),
            "csrf_token": http.Request.csrf_token(self),
        }

        response = self.url_open("/ticket/close", data=data, allow_redirects=False)

        self.assertEqual(response.status_code, 404)
        self.assertEqual(self._stage(self.own_ticket), self.start_stage)
        self.assertEqual(self._stage(self.colleague_ticket), self.start_stage)
