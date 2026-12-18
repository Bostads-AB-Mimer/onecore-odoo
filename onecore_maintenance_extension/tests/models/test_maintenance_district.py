"""Model-level tests for MIM-1967 — "Tillhör distrikt" on maintenance requests
and the "Tilldela resursgrupp" button.

Covers the create() snapshot, the button action (notifications, contractor
guard), the system parameter that shows the button, the team seed and the cron
record.
"""
from unittest.mock import patch

import requests

from lxml import etree
from odoo.exceptions import UserError
from odoo.tests import Form, tagged
from odoo.tests.common import TransactionCase

from ...models.services.management_area_service import ASSIGN_DISTRICT_TEAM_PARAM
from ..utils.test_utils import (
    create_external_contractor_user,
    create_internal_user,
    create_maintenance_request,
    create_rental_property,
    create_rental_property_option,
)
from .services.test_management_area_service import (
    CORE_API_PATH,
    ManagementAreaTestMixin,
    kvv_payload,
)


@tagged("onecore")
class TestMaintenanceDistrict(ManagementAreaTestMixin, TransactionCase):
    def setUp(self):
        super().setUp()
        self.vast_team = self.env.ref("onecore_maintenance_extension.2")
        self.vast_team.cost_center_code = "61140"
        # The default test user (root) is in group_external_contractor (see
        # security/maintenance.xml), so the button must run as a real
        # internal user or its contractor guard fires.
        self.internal_user = create_internal_user(self.env)

    def _click_assign(self, request):
        return request.with_user(self.internal_user).action_assign_district_team()

    # ------------------------------------------------------------------
    # create()
    # ------------------------------------------------------------------
    def test_create_snapshots_district_from_onecore(self):
        rental_property = create_rental_property(
            self.env, rental_property_id="705-022-04-0201", estate_code="2201"
        )
        self._configure_onecore()
        with patch(CORE_API_PATH) as MockApi:
            MockApi.return_value.fetch_kvv_area_for_location.return_value = kvv_payload()
            request = create_maintenance_request(
                self.env,
                space_caption="Lägenhet",
                rental_property_id=rental_property.id,
            )
            fetch = MockApi.return_value.fetch_kvv_area_for_location

        # MIM-1997: the rental id is sent, not the property code — a split
        # property has buildings in different kvv areas.
        fetch.assert_called_once_with(rental_id="705-022-04-0201", timeout=5)
        self.assertEqual(request.cost_center_name, "Distrikt Väst")
        self.assertEqual(request.cost_center_code, "61140")
        self.assertEqual(request.kvv_area_code, "61141")
        self.assertTrue(request.management_area_lookup_at)
        # Snapshot is silent in the chatter
        self.assertFalse(
            request.message_ids.filtered(
                lambda m: "distrikt" in (m.body or "").lower()
            )
        )

    def test_create_keeps_values_stamped_by_caller(self):
        """core stamps the fields on mimer.nu requests -> no lookup."""
        self._configure_onecore()
        with patch(CORE_API_PATH) as MockApi:
            request = create_maintenance_request(
                self.env,
                kvv_area_code="61141",
                cost_center_code="61140",
                cost_center_name="Distrikt Väst",
            )
            MockApi.return_value.fetch_kvv_area_for_location.assert_not_called()
        self.assertEqual(request.cost_center_name, "Distrikt Väst")

    def test_create_without_onecore_leaves_fields_empty(self):
        request = self._apartment_request()
        self.assertFalse(request.cost_center_code)
        self.assertFalse(request.cost_center_name)
        self.assertFalse(request.management_area_lookup_at)

    # ------------------------------------------------------------------
    # Display helpers
    # ------------------------------------------------------------------
    def test_onchange_previews_district_before_save(self):
        """Picking a search hit shows the distrikt without saving first."""
        self._configure_onecore()
        option = create_rental_property_option(self.env, estate_code="2201")
        with patch(CORE_API_PATH) as MockApi:
            MockApi.return_value.fetch_kvv_area_for_location.return_value = kvv_payload()
            form = self.env["maintenance.request"].new({"space_caption": "Lägenhet"})
            form.rental_property_option_id = option
            form._onchange_management_area_preview()
        self.assertEqual(form.cost_center_display, "61140 - Distrikt Väst")
        self.assertEqual(form.kvv_area_display, "61141")

    def test_preview_and_create_share_one_api_call(self):
        self._configure_onecore()
        # Same rental id on the option and the snapshot -> same cache key
        option = create_rental_property_option(
            self.env, rental_id="705-022-04-0201", estate_code="2201"
        )
        rental_property = create_rental_property(
            self.env, rental_property_id="705-022-04-0201", estate_code="2201"
        )
        with patch(CORE_API_PATH) as MockApi:
            fetch = MockApi.return_value.fetch_kvv_area_for_location
            fetch.return_value = kvv_payload()
            form = self.env["maintenance.request"].new({"space_caption": "Lägenhet"})
            form.rental_property_option_id = option
            form._onchange_management_area_preview()
            request = create_maintenance_request(
                self.env,
                space_caption="Lägenhet",
                rental_property_id=rental_property.id,
            )
            self.assertEqual(fetch.call_count, 1)
        self.assertEqual(request.cost_center_name, "Distrikt Väst")

    def test_current_kvartersvard_resolved_from_master(self):
        """"Nuvarande kvartersvärd" comes from the cron-synced master, never
        from a snapshot on the request."""
        self.env["maintenance.kvv.area"].sudo().create(
            {
                "code": "61141",
                "name": "Distrikt Väst: BÄCKBY",
                "responsible_name": "Kim Kvartersvärd",
            }
        )
        request = self._apartment_request()
        request.sudo().write({"kvv_area_code": "61141"})
        self.assertEqual(request.kvv_area_responsible, "Kim Kvartersvärd")

        # Master row exists but nobody holds the area right now -> dash
        self.env["maintenance.kvv.area"].sudo().create({"code": "61199"})
        request.sudo().write({"kvv_area_code": "61199"})
        self.assertEqual(request.kvv_area_responsible, "–")

        # No master row at all: the sync has not run yet, so we know nothing
        # about the area. Hidden, not a dash claiming it has no steward.
        request.sudo().write({"kvv_area_code": "99999"})
        self.assertFalse(request.kvv_area_responsible)

        # No kvv area on the request -> hidden
        request.sudo().write({"kvv_area_code": False})
        self.assertFalse(request.kvv_area_responsible)

    def test_district_manager_formats_and_hides_when_missing(self):
        """Escalation step 3, resolved from the cost-center master."""
        district = self.env["maintenance.cost.center"].sudo().create(
            {"code": "61140", "name": "Distrikt Väst"}
        )
        request = self._apartment_request()
        self._set_district(request)

        # No chef yet -> empty, so the view hides the row
        self.assertFalse(request.district_manager)

        district.write({"lead_name": "Mats Hedlund"})
        request.invalidate_recordset(["district_manager"])
        self.assertEqual(request.district_manager, "Mats Hedlund")

        district.write({"deputy_name": "Conny Larsson"})
        request.invalidate_recordset(["district_manager"])
        self.assertEqual(request.district_manager, "Mats Hedlund (bitr. Conny Larsson)")

        # onecore's test data points both roles at the same person (61120)
        district.write({"deputy_name": "Mats Hedlund"})
        request.invalidate_recordset(["district_manager"])
        self.assertEqual(request.district_manager, "Mats Hedlund")

        district.write({"lead_name": False, "deputy_name": "Conny Larsson"})
        request.invalidate_recordset(["district_manager"])
        self.assertEqual(request.district_manager, "Conny Larsson (bitr.)")

        # District not in the master -> nothing to resolve
        request.sudo().write({"cost_center_code": "99999"})
        self.assertFalse(request.district_manager)

    def test_display_fields_show_codes(self):
        """MIM-1967 (PO): the code is what's rendered — captions are not unique
        and grouping already runs on the code."""
        request = self._apartment_request()
        request.sudo().write(
            {
                "kvv_area_code": "61112",
                "kvv_area_name": "Distrikt Mitt: MALMABERG, SKILJEBO",
                "cost_center_code": "61110",
                "cost_center_name": "Distrikt Mitt",
            }
        )
        self.assertEqual(request.kvv_area_display, "61112")
        # Same format as property-tree's dropdown
        self.assertEqual(request.cost_center_display, "61110 - Distrikt Mitt")

        # Fallbacks: name only if the code is missing, name alone if no code
        request.sudo().write({"kvv_area_code": False})
        self.assertEqual(request.kvv_area_display, "Distrikt Mitt: MALMABERG, SKILJEBO")
        request.sudo().write({"cost_center_code": False})
        self.assertEqual(request.cost_center_display, "Distrikt Mitt")

    # ------------------------------------------------------------------
    # Button
    # ------------------------------------------------------------------
    def test_action_assigns_team_and_notifies(self):
        request = self._apartment_request()
        self._set_district(request)

        action = self._click_assign(request)

        self.assertEqual(action["tag"], "display_notification")
        self.assertEqual(action["params"]["type"], "success")
        self.assertIn("Distrikt Väst", action["params"]["message"])
        self.assertEqual(request.maintenance_team_id, self.vast_team)
        # FieldChangeTracker logs the team change
        self.assertTrue(
            request.message_ids.filtered(lambda m: "Distrikt Väst" in (m.body or ""))
        )

    def test_action_always_reloads_the_form(self):
        """Every outcome must chain act_window_close, otherwise the form keeps
        showing the old team/resurs/steg until the user reloads by hand."""
        # 1. team changed
        changed = self._apartment_request()
        self._set_district(changed)
        # 2. already on the district team
        unchanged = self._apartment_request(maintenance_team_id=self.vast_team.id)
        self._set_district(unchanged)
        # 3. warning: district exists but no team carries that cost center
        warning = self._apartment_request()
        self._set_district(warning, cc_code="61199", cc_name="Distrikt Okänt")

        expected = {"type": "ir.actions.act_window_close"}
        for request, outcome in (
            (changed, "success"),
            (unchanged, "info"),
            (warning, "warning"),
        ):
            action = self._click_assign(request)
            self.assertEqual(action["params"]["type"], outcome)
            self.assertEqual(action["params"].get("next"), expected, outcome)

    def test_action_info_when_already_on_team(self):
        request = self._apartment_request(maintenance_team_id=self.vast_team.id)
        self._set_district(request)
        action = self._click_assign(request)
        self.assertEqual(action["params"]["type"], "info")

    def test_action_warns_when_no_team_matches_and_keeps_district(self):
        request = self._apartment_request()
        self._configure_onecore()
        with patch(CORE_API_PATH) as MockApi:
            MockApi.return_value.fetch_kvv_area_for_location.return_value = kvv_payload(
                cc_code="61199", cc_name="Distrikt Okänt"
            )
            action = self._click_assign(request)
        self.assertEqual(action["params"]["type"], "warning")
        self.assertIn("Ingen resursgrupp", action["params"]["message"])
        self.assertEqual(request.cost_center_name, "Distrikt Okänt")

    def test_action_warns_when_district_unknown(self):
        request = self._apartment_request()  # OneCore unconfigured
        action = self._click_assign(request)
        self.assertEqual(action["params"]["type"], "warning")
        self.assertIn("saknar distrikt", action["params"]["message"])

    def test_action_blocked_for_external_contractor(self):
        contractor = create_external_contractor_user(self.env)
        contractor_team = self.env["maintenance.team"].create(
            {"name": "Entreprenör", "member_ids": [(4, contractor.id)]}
        )
        request = self._apartment_request(maintenance_team_id=contractor_team.id)
        self._set_district(request)
        with self.assertRaises(UserError):
            request.with_user(contractor).action_assign_district_team()
        self.assertEqual(request.maintenance_team_id, contractor_team)

    # ------------------------------------------------------------------
    # Rollout switch
    # ------------------------------------------------------------------
    def test_button_is_off_until_the_parameter_is_set(self):
        """Off when the parameter is missing, so prod keeps the button hidden
        until the district groups are activated. Read as a plain internal
        user: system parameters are admin-only."""
        request = self._apartment_request().with_user(self.internal_user)
        Param = self.env["ir.config_parameter"].sudo()
        for value, expected in ((False, False), ("0", False), ("1", True), ("True", True)):
            with self.subTest(value=value):
                # set_param(key, False) removes the parameter.
                Param.set_param(ASSIGN_DISTRICT_TEAM_PARAM, value)
                request.invalidate_recordset(["assign_district_team_enabled"])
                self.assertEqual(request.assign_district_team_enabled, expected)

    def test_form_button_is_hidden_by_the_switch(self):
        """The button must be in the form, not commented out again, and
        hidden by the switch, or prod shows it before the districts start."""
        arch = etree.fromstring(
            self.env["maintenance.request"]
            .with_user(self.internal_user)
            .get_view(view_type="form")["arch"]
        )

        buttons = arch.xpath("//button[@name='action_assign_district_team']")
        self.assertEqual(len(buttons), 1)
        self.assertIn("not assign_district_team_enabled", buttons[0].get("invisible"))

    # ------------------------------------------------------------------
    # Seed data / cron / refactor
    # ------------------------------------------------------------------
    def test_district_teams_seeded_with_cost_centers(self):
        ref = self.env.ref
        self.assertEqual(ref("onecore_maintenance_extension.2").cost_center_code, "61140")
        self.assertEqual(ref("onecore_maintenance_extension.3").cost_center_code, "61130")
        self.assertEqual(ref("onecore_maintenance_extension.4").cost_center_code, "61120")
        self.assertEqual(ref("onecore_maintenance_extension.5").cost_center_code, "61110")
        self.assertEqual(ref("onecore_maintenance_extension.6").cost_center_code, "61150")
        self.assertFalse(ref("onecore_maintenance_extension.7").cost_center_code)

    def test_crons_exist_with_separate_cadences(self):
        """Two jobs: the master sync is nightly (one call for 33 areas), the
        backfill hourly (cost is the trees, not the batch size)."""
        backfill = self.env.ref(
            "onecore_maintenance_extension.ir_cron_backfill_management_area"
        )
        sync = self.env.ref("onecore_maintenance_extension.ir_cron_sync_kvv_areas")

        for cron in (backfill, sync):
            self.assertEqual(cron.model_id.model, "maintenance.request")
            self.assertTrue(cron.active)

        self.assertIn("_cron_backfill_management_area", backfill.code)
        self.assertEqual((backfill.interval_number, backfill.interval_type), (1, "hours"))
        self.assertIn("_cron_sync_kvv_areas", sync.code)
        self.assertEqual((sync.interval_number, sync.interval_type), (1, "days"))


@tagged("onecore")
class TestDistrictTeamOnNewRequest(ManagementAreaTestMixin, TransactionCase):
    """MIM-2428: on a new ärende the picked flat's district group shows in
    Resursgrupp, also when the form starts on the default group."""

    def setUp(self):
        super().setUp()
        self.user = create_internal_user(self.env)
        self.user_env = self.env(user=self.user)
        self.mitt = self.env.ref("onecore_maintenance_extension.5")
        self.vast = self.env.ref("onecore_maintenance_extension.2")
        self.mitt.cost_center_code = "61110"
        self.vast.cost_center_code = "61140"
        self.start = self.env["maintenance.team"].search(
            [("company_id", "=", self.user.company_id.id)], order="id", limit=1
        )
        # A group that is not the form's starting group (Vitvaru is the oldest
        # one, so the starting group in the seed data).
        self.vitvaror = self.env.ref("onecore_maintenance_extension.1")
        if self.vitvaror == self.start:
            self.vitvaror = self.env.ref("onecore_maintenance_extension.6")
        self._configure_onecore()
        self.mitt_flat = create_rental_property_option(
            self.user_env, rental_id="705-022-04-0301", estate_code="3301"
        )
        self.vast_flat = create_rental_property_option(
            self.user_env, rental_id="705-022-04-0201", estate_code="2201"
        )
        self.other_flat = create_rental_property_option(
            self.user_env, rental_id="705-022-04-0401", estate_code="4401"
        )
        self.answers = {
            "705-022-04-0301": kvv_payload(
                kvv_code="61111", cc_code="61110", cc_name="Distrikt Mitt"
            ),
            "705-022-04-0201": kvv_payload(),
            "705-022-04-0401": None,
            "705-022-04-0501": kvv_payload(
                kvv_code="61199", cc_code="61199", cc_name="Distrikt Okänt"
            ),
        }

    def _form(self, **context):
        self.assertNotIn(self.start, self.mitt | self.vast)
        form = Form(self.user_env["maintenance.request"].with_context(**context))
        form.name = "Distriktgrupp"
        form.maintenance_request_category_id = self.env.ref(
            "onecore_maintenance_extension.category_1"
        )
        form.space_caption = "Lägenhet"
        return form

    def _pick(self, form, option):
        def answer(rental_id=None, **kwargs):
            return self.answers[rental_id]

        with patch(CORE_API_PATH) as MockApi:
            MockApi.return_value.fetch_kvv_area_for_location.side_effect = answer
            form.rental_property_option_id = option

    def test_picking_a_district_flat_shows_its_group_and_keeps_it_on_save(self):
        form = self._form()
        self._pick(form, self.mitt_flat)
        self.assertEqual(form.maintenance_team_id, self.mitt)
        self.assertEqual(form.maintenance_team_id.cost_center_code, "61110")
        request = form.save()
        self.assertEqual(request.maintenance_team_id, self.mitt)

    def test_picking_a_second_district_flat_follows_it(self):
        form = self._form()
        self._pick(form, self.mitt_flat)
        self._pick(form, self.vast_flat)
        self.assertEqual(form.maintenance_team_id, self.vast)

    def test_card_group_stays_when_the_district_changes(self):
        form = self._form(default_maintenance_team_id=self.vast.id)
        self._pick(form, self.vast_flat)
        self.assertEqual(form.maintenance_team_id, self.vast)
        self._pick(form, self.mitt_flat)
        self.assertEqual(form.maintenance_team_id, self.vast)

    def test_guard_card_group_stays_on_a_district_pick(self):
        form = self._form(default_maintenance_team_id=self.vitvaror.id)
        self._pick(form, self.mitt_flat)
        self.assertEqual(form.maintenance_team_id, self.vitvaror)

    def test_guard_card_with_the_starting_group_stays_on_a_district_pick(self):
        form = self._form(default_maintenance_team_id=self.start.id)
        self._pick(form, self.mitt_flat)
        self.assertEqual(form.maintenance_team_id, self.start)

    def test_guard_group_set_by_hand_stays_on_a_district_pick(self):
        form = self._form()
        form.maintenance_team_id = self.vitvaror
        self._pick(form, self.mitt_flat)
        self.assertEqual(form.maintenance_team_id, self.vitvaror)

    def test_guard_no_district_from_onecore_keeps_the_starting_group(self):
        form = self._form()
        self._pick(form, self.other_flat)
        self.assertEqual(form.maintenance_team_id, self.start)

    def test_guard_onecore_error_keeps_the_starting_group(self):
        form = self._form()
        with patch(CORE_API_PATH) as MockApi:
            MockApi.return_value.fetch_kvv_area_for_location.side_effect = (
                requests.ConnectionError("down")
            )
            form.rental_property_option_id = self.mitt_flat
        self.assertEqual(form.maintenance_team_id, self.start)

    def test_guard_district_without_an_active_group_keeps_the_starting_group(self):
        flat = create_rental_property_option(
            self.user_env, rental_id="705-022-04-0501", estate_code="5501"
        )
        form = self._form()
        self._pick(form, flat)
        self.assertEqual(form.maintenance_team_id, self.start)

    def test_flat_without_district_after_a_district_flat_resets_the_group(self):
        form = self._form()
        self._pick(form, self.mitt_flat)
        self.assertEqual(form.maintenance_team_id, self.mitt)
        self._pick(form, self.other_flat)
        self.assertEqual(form.maintenance_team_id, self.start)
        self.assertFalse(form.cost_center_display)

    def test_district_without_a_group_after_a_district_flat_resets_the_group(self):
        flat = create_rental_property_option(
            self.user_env, rental_id="705-022-04-0501", estate_code="5501"
        )
        form = self._form()
        self._pick(form, self.mitt_flat)
        self.assertEqual(form.maintenance_team_id, self.mitt)
        self._pick(form, flat)
        self.assertEqual(form.maintenance_team_id, self.start)
        self.assertEqual(form.cost_center_display, "61199 - Distrikt Okänt")

    def test_guard_card_group_stays_when_the_next_flat_has_no_district(self):
        form = self._form(default_maintenance_team_id=self.vitvaror.id)
        self._pick(form, self.mitt_flat)
        self._pick(form, self.other_flat)
        self.assertEqual(form.maintenance_team_id, self.vitvaror)
