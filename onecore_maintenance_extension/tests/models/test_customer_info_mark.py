"""Ny kundinfo marked internally, without a change of status.

A handläggare marks an open ärende as Ny kundinfo with a note
(CustomerInfoService.mark, the customer info wizard). The note is logged as an
internal note that notifies nobody; the stored flag customer_info_marked puts
the ärende in the "Ny kundinfo" filter, in the resource group card's and the
overview's Ny kundinfo numbers and near the top of the list. Anyone who may
write the ärende, contractors included, clears it for everyone with "Markera
som läst" (acknowledge), which tells the tenant nothing. Contractors cannot
mark, and neither can anyone on a makulerat or Avslutad ärende.
"""

import re
from datetime import timedelta

from odoo import fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase

from ...models.constants import RECEIPT_TO_TENANT_MESSAGE_TYPE
from ..utils.test_utils import (
    create_external_contractor_user,
    create_internal_user,
    create_legacy_request_without_place,
    create_maintenance_request,
    create_maintenance_team,
)

WIZARD = "maintenance.request.customer.info.wizard"
NOTE = "Hyresgästen ringde: inte hemma tisdag"
EMPTY_NOTE_MESSAGE = "Skriv vad som är nytt."
CONTRACTOR_MESSAGE = "Entreprenörer kan inte markera ny kundinfo."
SPACES = ("Lägenhet", "Bilplats", "Lokal")
# Codes no seeded team or synced area carries, so only this test's data counts.
DISTRICT = "69190"
AREA_CODE = "69191"
STEWARD_SUB = "keycloak-sub-customer-info-steward"


def _service(env):
    # Imported here, not at module level, so each test fails on its own while
    # the service does not exist instead of the whole module failing to load.
    from ...models.services.customer_info_service import CustomerInfoService

    return CustomerInfoService(env)


def _overview_service(env):
    from ...models.services.area_overview_service import AreaOverviewService

    return AreaOverviewService(env)


def _archived_message(request):
    return (
        f"od-{request.id} är makulerat. Återöppna det för att markera ny kundinfo."
    )


def _closed_message(request):
    return f"od-{request.id} är avslutat och kan inte markeras som ny kundinfo."


@tagged("onecore")
class TestCustomerInfoMark(TransactionCase):
    def setUp(self):
        super().setUp()
        self.internal_user = create_internal_user(self.env)
        self.external_user = create_external_contractor_user(self.env)
        self.team = create_maintenance_team(
            self.env, member_ids=[(4, self.external_user.id)]
        )
        # A team without contractors, for the card numbers.
        self.plain_team = create_maintenance_team(self.env)
        self.stage_resurs = self.env.ref("maintenance.stage_1")
        self.stage_paborjad = self.env.ref("maintenance.stage_3")
        self.stage_utford = self.env.ref("maintenance.stage_5")
        self.stage_avslutad = self.env.ref("maintenance.stage_6")

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _request(self, space_caption="Övrigt", team=None, user=None, **vals):
        """An ärende on ``team`` (the contractor's by default), re-browsed
        without the creating_records context create() leaves on it."""
        env = self.env(user=user) if user else self.env
        team = team or self.team
        if space_caption == "Övrigt":
            created = create_maintenance_request(
                env, maintenance_team_id=team.id, **vals
            )
        else:
            created = create_legacy_request_without_place(
                env, space_caption, maintenance_team_id=team.id, **vals
            )
        return self.env["maintenance.request"].browse(created.id)

    def _each_space(self, stage=None):
        """One ärende per Utrymme (Lägenhet, Bilplats, Lokal), moved to
        ``stage`` when given. Callers loop over them in a subTest each."""
        requests = []
        for space in SPACES:
            request = self._request(space)
            if stage:
                self._move(stage, request)
            requests.append(request)
        return requests

    def _move(self, stage, request, resource=None):
        """Move to stage as a handläggare: every stage after Väntar på
        handläggning needs an assigned resource."""
        resource = resource or self.internal_user
        as_user = request.with_user(self.internal_user)
        as_user.write({"user_id": resource.id})
        if stage != self.stage_resurs:
            as_user.write({"stage_id": stage.id})

    def _mark(self, request, note=NOTE, user=None):
        user = user or self.internal_user
        return _service(self.env(user=user)).mark(request.with_user(user), note)

    def _wizard(self, request, note=NOTE, user=None):
        """The wizard the way the client opens it: through the button's
        action and its default_request_id context."""
        user = user or self.internal_user
        action = request.with_user(user).action_open_customer_info_wizard()
        return (
            self.env[WIZARD]
            .with_user(user)
            .with_context(**action["context"])
            .create({"note": note})
        )

    def _fresh(self, request):
        request.invalidate_recordset()
        return request

    def _messages(self, request):
        return self.env["mail.message"].search(
            [("model", "=", "maintenance.request"), ("res_id", "=", request.id)]
        )

    def _set_flag(self, request, value=True):
        """Set the flag as the server does (superuser)."""
        request.sudo().write({"customer_info_marked": value})

    # ------------------------------------------------------------------
    # Step 1: the flag, its numbers and its order
    # ------------------------------------------------------------------
    def test_marked_request_counts_on_its_team_card(self):
        request = self._request(team=self.plain_team)
        self._move(self.stage_resurs, request)
        self._set_flag(request)
        self.env.invalidate_all()

        team = self.plain_team.with_user(self.internal_user)
        self.assertEqual(team.new_info_request_count, 1)
        self.assertEqual(
            self.env["maintenance.request"]
            .with_user(self.internal_user)
            .search(
                [
                    ("maintenance_team_id", "=", self.plain_team.id),
                    ("card_bucket", "=", "queue:new_info"),
                ]
            ),
            request,
        )

    def test_marked_and_archived_is_not_counted(self):
        request = self._request(team=self.plain_team)
        self._move(self.stage_resurs, request)
        self._set_flag(request)
        request.sudo().write({"archive": True})
        self.env.invalidate_all()

        team = self.plain_team.with_user(self.internal_user)
        self.assertEqual(team.new_info_request_count, 0)

    def test_marked_request_counts_in_its_district(self):
        district_team = create_maintenance_team(
            self.env, name="Distrikt Kundinfo (test)", cost_center_code=DISTRICT
        )
        request = self._request(team=self.plain_team, cost_center_code=DISTRICT)
        self._move(self.stage_paborjad, request)
        self._set_flag(request)
        self.env.invalidate_all()

        counts = _overview_service(self.env(user=self.internal_user)).district_counts(
            district_team
        )
        self.assertEqual(counts[district_team.id]["new_info"], 1)

    def test_marked_request_counts_once_for_the_steward(self):
        steward = create_internal_user(self.env, oauth_uid=STEWARD_SUB)
        area = (
            self.env["maintenance.kvv.area"]
            .sudo()
            .create(
                {
                    "code": AREA_CODE,
                    "name": "Kundinfo 1",
                    "cost_center_code": DISTRICT,
                    "responsible_name": steward.name,
                    "responsible_keycloak_id": STEWARD_SUB,
                }
            )
        )
        # Ordered by the steward and assigned to them: both roles, one count.
        request = self._request(
            team=self.plain_team, user=steward, kvv_area_code=AREA_CODE
        )
        self.assertEqual(request.owner_user_id, steward)
        self._move(self.stage_paborjad, request, resource=steward)
        self._set_flag(request)
        self.env.invalidate_all()

        counts = _overview_service(self.env(user=self.internal_user)).steward_counts(
            area
        )
        self.assertEqual(counts[area.id]["new_info"], 1)

    def _dated(self, days_ago):
        request = self._request(team=self.plain_team)
        request.request_date = fields.Date.context_today(request) - timedelta(
            days=days_ago
        )
        return request

    def _searched(self, requests):
        return (
            self.env["maintenance.request"]
            .with_user(self.internal_user)
            .search([("id", "in", requests.ids)])
            .ids
        )

    def test_marked_request_sorts_first_until_cleared(self):
        newer = self._dated(0)
        older = self._dated(1)
        both = newer | older
        self.assertEqual(self._searched(both), [newer.id, older.id])

        self._set_flag(older)
        self.assertEqual(self._searched(both), [older.id, newer.id])

        self._set_flag(older, False)
        self.assertEqual(self._searched(both), [newer.id, older.id])

    def test_marked_sorts_after_customer_message_before_supplier_and_new_tenant(self):
        # Dated so that date order alone would give the reverse.
        new_tenant = self._dated(0)
        supplier = self._dated(1)
        marked = self._dated(2)
        customer = self._dated(3)
        Request = self.env["maintenance.request"].sudo()
        Request.browse(new_tenant.id).recently_added_tenant = True
        Request.browse(supplier.id).last_supplier_message_at = "2026-09-30 08:00:00"
        Request.browse(customer.id).last_customer_message_at = "2026-09-30 08:00:00"
        self._set_flag(marked)
        self.env.invalidate_all()

        self.assertEqual(
            self._searched(new_tenant | supplier | marked | customer),
            [customer.id, marked.id, supplier.id, new_tenant.id],
        )

    def test_client_write_of_the_flag_is_ignored(self):
        request = self._request()
        request.with_user(self.internal_user).write({"customer_info_marked": True})
        self.assertIs(self._fresh(request).customer_info_marked, False)

    def test_client_create_with_the_flag_as_default_is_ignored(self):
        env = self.env(
            user=self.internal_user,
            context=dict(self.env.context, default_customer_info_marked=True),
        )
        created = create_maintenance_request(env, maintenance_team_id=self.team.id)
        request = self.env["maintenance.request"].browse(created.id)
        self.assertIs(request.customer_info_marked, False)

    def test_server_write_of_the_flag_logs_no_change_note(self):
        request = self._request()
        before = self._messages(request)
        self._set_flag(request)
        self._set_flag(request, False)
        self.assertFalse(self._messages(request) - before)

    def test_has_new_customer_info_search(self):
        marked = self._request(team=self.plain_team)
        self._set_flag(marked)
        unread = self._request(team=self.plain_team)
        unread.sudo().last_customer_message_at = "2026-09-30 08:00:00"
        new_tenant = self._request(team=self.plain_team)
        new_tenant.sudo().recently_added_tenant = True
        plain = self._request(team=self.plain_team)
        everything = marked | unread | new_tenant | plain
        self.env.invalidate_all()
        Request = self.env["maintenance.request"].with_user(self.internal_user)

        self.assertEqual(
            Request.search(
                [("id", "in", everything.ids), ("has_new_customer_info", "=", False)]
            ),
            plain,
        )
        self.assertEqual(
            Request.search(
                [("id", "in", everything.ids), ("has_new_customer_info", "=", True)]
            ),
            marked | unread | new_tenant,
        )

    # ------------------------------------------------------------------
    # Step 2: mark
    # ------------------------------------------------------------------
    def test_wizard_marks_without_changing_the_stage(self):
        for request in self._each_space(self.stage_paborjad):
            with self.subTest(space_caption=request.space_caption):
                action = self._wizard(request).action_confirm()
                self.assertEqual(
                    action, {"type": "ir.actions.client", "tag": "soft_reload"}
                )
                request = self._fresh(request)
                self.assertIs(request.customer_info_marked, True)
                self.assertEqual(request.stage_id, self.stage_paborjad)

    def test_wizard_logs_one_silent_internal_note(self):
        follower = create_internal_user(self.env)
        for request in self._each_space(self.stage_paborjad):
            with self.subTest(space_caption=request.space_caption):
                request.message_subscribe(partner_ids=follower.partner_id.ids)
                before = self._messages(request)

                self._wizard(request).action_confirm()

                new = self._messages(request) - before
                self.assertEqual(len(new), 1)
                self.assertEqual(new.message_type, "comment")
                self.assertEqual(new.subtype_id, self.env.ref("mail.mt_note"))
                self.assertIs(new.is_internal, True)
                self.assertEqual(new.author_id, self.internal_user.partner_id)
                self.assertIn(f"Ny kundinfo: {NOTE}", new.body)
                self.assertFalse(
                    self.env["mail.notification"].search(
                        [("mail_message_id", "in", new.ids)]
                    )
                )

    def test_mark_tells_the_tenant_nothing(self):
        for request in self._each_space(self.stage_paborjad):
            with self.subTest(space_caption=request.space_caption):
                before = self._messages(request)
                self._mark(request)
                new = self._messages(request) - before
                self.assertEqual(len(new), 1)
                self.assertNotIn(RECEIPT_TO_TENANT_MESSAGE_TYPE, new.mapped("message_type"))
                self.assertFalse(
                    [t for t in new.mapped("message_type") if t.startswith("tenant_")]
                )

    def test_empty_note_is_refused(self):
        for request in self._each_space(self.stage_paborjad):
            with self.subTest(space_caption=request.space_caption):
                for note in ("", "   ", "  \n\t ", None, 42):
                    with self.subTest(note=note):
                        with self.assertRaisesRegex(
                            UserError, re.escape(EMPTY_NOTE_MESSAGE)
                        ):
                            self._mark(request, note=note)
                        self.assertIs(self._fresh(request).customer_info_marked, False)
                with self.assertRaisesRegex(UserError, re.escape(EMPTY_NOTE_MESSAGE)):
                    self._wizard(request, note="   ").action_confirm()
                self.assertIs(self._fresh(request).customer_info_marked, False)

    def test_contractor_cannot_open_the_wizard(self):
        for request in self._each_space(self.stage_paborjad):
            with self.subTest(space_caption=request.space_caption):
                with self.assertRaises(UserError) as caught:
                    request.with_user(
                        self.external_user
                    ).action_open_customer_info_wizard()
                self.assertEqual(str(caught.exception), CONTRACTOR_MESSAGE)

    def test_contractor_cannot_mark_through_the_service(self):
        for request in self._each_space(self.stage_paborjad):
            with self.subTest(space_caption=request.space_caption):
                before = self._messages(request)
                with self.assertRaises(UserError) as caught:
                    self._mark(request, user=self.external_user)
                self.assertEqual(str(caught.exception), CONTRACTOR_MESSAGE)
                self.assertIs(self._fresh(request).customer_info_marked, False)
                self.assertFalse(self._messages(request) - before)

    def test_can_mark_is_off_for_contractors(self):
        for request in self._each_space(self.stage_paborjad):
            with self.subTest(space_caption=request.space_caption):
                self.assertIs(
                    request.with_user(self.internal_user).can_mark_customer_info, True
                )
                self.assertIs(
                    request.with_user(self.external_user).can_mark_customer_info, False
                )

    def test_archived_cannot_be_marked(self):
        for request in self._each_space(self.stage_paborjad):
            with self.subTest(space_caption=request.space_caption):
                request.sudo().write({"archive": True})
                with self.assertRaises(UserError) as caught:
                    self._mark(request)
                self.assertEqual(str(caught.exception), _archived_message(request))
                with self.assertRaises(UserError) as caught:
                    request.with_user(self.internal_user).action_open_customer_info_wizard()
                self.assertEqual(str(caught.exception), _archived_message(request))
                request = self._fresh(request)
                self.assertIs(request.customer_info_marked, False)
                self.assertIs(
                    request.with_user(self.internal_user).can_mark_customer_info, False
                )

    def test_avslutad_cannot_be_marked(self):
        for request in self._each_space(self.stage_avslutad):
            with self.subTest(space_caption=request.space_caption):
                with self.assertRaises(UserError) as caught:
                    self._mark(request)
                self.assertEqual(str(caught.exception), _closed_message(request))
                with self.assertRaises(UserError) as caught:
                    request.with_user(self.internal_user).action_open_customer_info_wizard()
                self.assertEqual(str(caught.exception), _closed_message(request))
                request = self._fresh(request)
                self.assertIs(request.customer_info_marked, False)
                self.assertIs(
                    request.with_user(self.internal_user).can_mark_customer_info, False
                )

    def test_utford_can_be_marked(self):
        for request in self._each_space(self.stage_utford):
            with self.subTest(space_caption=request.space_caption):
                self.assertIs(
                    request.with_user(self.internal_user).can_mark_customer_info, True
                )
                self._mark(request)
                request = self._fresh(request)
                self.assertIs(request.customer_info_marked, True)
                self.assertEqual(request.stage_id, self.stage_utford)

    def test_mark_twice_logs_two_notes(self):
        for request in self._each_space(self.stage_paborjad):
            with self.subTest(space_caption=request.space_caption):
                before = self._messages(request)
                self._mark(request, note="Första samtalet")
                self._mark(request, note="Andra samtalet")
                self.assertIs(self._fresh(request).customer_info_marked, True)
                new = self._messages(request) - before
                self.assertEqual(len(new), 2)
                self.assertEqual(
                    sorted("Ny kundinfo:" in body for body in new.mapped("body")),
                    [True, True],
                )

    # ------------------------------------------------------------------
    # Step 2: acknowledge
    # ------------------------------------------------------------------
    def test_internal_user_acknowledges_without_a_message(self):
        for request in self._each_space(self.stage_paborjad):
            with self.subTest(space_caption=request.space_caption):
                self._mark(request)
                before = self._messages(request)

                result = request.with_user(
                    self.internal_user
                ).action_acknowledge_customer_info_mark()

                self.assertIs(result, True)
                self.assertIs(self._fresh(request).customer_info_marked, False)
                self.assertFalse(self._messages(request) - before)

    def test_contractor_acknowledges_for_everyone(self):
        for request in self._each_space(self.stage_paborjad):
            with self.subTest(space_caption=request.space_caption):
                self._mark(request)
                before = self._messages(request)

                request.with_user(self.external_user).action_acknowledge_customer_info_mark()

                request = self._fresh(request)
                self.assertIs(request.customer_info_marked, False)
                self.assertIs(
                    request.with_user(self.internal_user).customer_info_marked, False
                )
                self.assertFalse(self._messages(request) - before)

    def test_contractor_outside_the_team_cannot_acknowledge(self):
        # The contractor is not a member of plain_team and does not follow,
        # order or hold the ärende, so they may not write it.
        request = self._request(team=self.plain_team, user=self.internal_user)
        self._move(self.stage_paborjad, request)
        self._mark(request)

        with self.assertRaises(AccessError):
            request.with_user(
                self.external_user
            ).action_acknowledge_customer_info_mark()
        with self.assertRaises(AccessError):
            _service(self.env(user=self.external_user)).acknowledge(
                request.with_user(self.external_user)
            )

        self.assertIs(self._fresh(request).customer_info_marked, True)

    def test_acknowledging_an_unmarked_request_changes_nothing(self):
        for request in self._each_space(self.stage_paborjad):
            with self.subTest(space_caption=request.space_caption):
                before = self._messages(request)

                result = request.with_user(
                    self.internal_user
                ).action_acknowledge_customer_info_mark()

                self.assertIs(result, True)
                request = self._fresh(request)
                self.assertIs(request.customer_info_marked, False)
                self.assertFalse(self._messages(request) - before)
