"""The "Tilldela kvartersvärd" button: sets Resurs to the kvartersvärd of the
request's kvv area, or says why it cannot.

Covers the system parameter that shows the button, the button action with each
of its refusals, and the button in the form view.
"""
from unittest.mock import patch

from lxml import etree
from odoo.exceptions import UserError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase

from ..utils.test_utils import (
    create_external_contractor_user,
    create_facility,
    create_internal_user,
    create_maintenance_request,
    create_parking_space,
    create_rental_property,
)
from .services.test_management_area_service import (
    CORE_API_PATH,
    ManagementAreaTestMixin,
    kvv_payload,
)

PARAM = "onecore_maintenance_extension.assign_kvv_responsible_enabled"
# No apostrophes: the name is looked up as written in messages.
KVV_NAME = "Kim Testsson"
KVV_SUB = "sub-kvv"


@tagged("onecore")
class TestAssignKvvResponsible(ManagementAreaTestMixin, TransactionCase):
    def setUp(self):
        super().setUp()
        self.vast_team = self.env.ref("onecore_maintenance_extension.2")
        self.vast_team.cost_center_code = "61140"
        self.kvv_user = create_internal_user(
            self.env, name=KVV_NAME, oauth_uid=KVV_SUB
        )
        self.vast_team.member_ids = [(4, self.kvv_user.id)]
        # The default test user (root) is in group_external_contractor, so the
        # button must run as a real internal user.
        self.internal_user = create_internal_user(self.env)

    def _create_master_row(self, **kwargs):
        vals = {
            "code": "61141",
            "name": "Distrikt Väst: BÄCKBY",
            "responsible_name": KVV_NAME,
            "responsible_keycloak_id": KVV_SUB,
        }
        vals.update(kwargs)
        return self.env["maintenance.kvv.area"].sudo().create(vals)

    def _district_request(self, **kwargs):
        """Unassigned ärende on Distrikt Väst in kvv area 61141."""
        vals = {
            "maintenance_team_id": self.vast_team.id,
            "kvv_area_code": "61141",
            "cost_center_code": "61140",
            "cost_center_name": "Distrikt Väst",
        }
        vals.update(kwargs)
        request = create_maintenance_request(self.env, **vals)
        # Drop the create() context, as a click from the web client would.
        return self.env["maintenance.request"].browse(request.id)

    def _click(self, request):
        """Click the button, check what every outcome shares and return the
        notification params."""
        action = request.with_user(self.internal_user).action_assign_kvv_responsible()
        self.assertEqual(action["tag"], "display_notification")
        params = action["params"]
        self.assertEqual(params["title"], "Tilldela kvartersvärd")
        self.assertEqual(params["next"], {"type": "ir.actions.act_window_close"})
        return params

    def _assert_assigned(self, request):
        params = self._click(request)
        self.assertEqual(params["type"], "success", params["message"])
        self.assertIn(KVV_NAME, params["message"])
        self.assertEqual(request.user_id, self.kvv_user)
        self.assertEqual(request.stage_id, self.env.ref("maintenance.stage_1"))

    def _assert_refused(self, request):
        """The click warns, names the ärende and changes neither Resurs nor
        stage. Returns the message."""
        user, stage = request.user_id, request.stage_id
        params = self._click(request)
        self.assertEqual(params["type"], "warning", params["message"])
        self.assertIn(f"od-{request.id}", params["message"])
        self.assertEqual(request.user_id, user)
        self.assertEqual(request.stage_id, stage)
        return params["message"]

    # ------------------------------------------------------------------
    # Rollout switch
    # ------------------------------------------------------------------
    def test_button_is_off_until_the_parameter_is_set(self):
        request = self._district_request().with_user(self.internal_user)
        Param = self.env["ir.config_parameter"].sudo()
        for value, expected in ((False, False), ("0", False), ("1", True), ("True", True)):
            with self.subTest(value=value):
                # set_param(key, False) removes the parameter.
                Param.set_param(PARAM, value)
                request.invalidate_recordset(["assign_kvv_responsible_enabled"])
                self.assertEqual(request.assign_kvv_responsible_enabled, expected)

    # ------------------------------------------------------------------
    # Assignment
    # ------------------------------------------------------------------
    def test_assigns_the_kvartersvard_of_the_area(self):
        self._create_master_row()
        request = self._district_request()
        self.assertFalse(request.user_id)
        self.assertEqual(request.stage_id, self.env.ref("maintenance.stage_0"))

        self._assert_assigned(request)

    def test_ordering_department_stays_kundcenter(self):
        self._create_master_row()
        kc_user = create_internal_user(self.env, ad_office_location="Kundcenterenheten")
        self.env.ref("onecore_maintenance_extension.7").member_ids = [(4, kc_user.id)]
        created = create_maintenance_request(
            self.env(user=kc_user),
            maintenance_team_id=self.vast_team.id,
            kvv_area_code="61141",
        )
        request = self.env["maintenance.request"].browse(created.id)
        self.assertEqual(request.ordering_department, "Förmedlat av Kundcenter")

        self._assert_assigned(request)

        self.assertEqual(request.ordering_department, "Förmedlat av Kundcenter")
        self.assertEqual(request.owner_user_id, kc_user)
        self.assertEqual(request.maintenance_team_id, self.vast_team)

    def test_acute_priority_counts_as_set(self):
        self._create_master_row()
        request = self._district_request(priority_expanded="0")

        self._assert_assigned(request)

    def test_assigns_on_each_contract_kind(self):
        self._create_master_row()
        places = (
            ("Lägenhet", "rental_property_id", create_rental_property),
            ("Bilplats", "parking_space_id", create_parking_space),
            ("Lokal", "facility_id", create_facility),
        )
        for space_caption, field, create_place in places:
            with self.subTest(space_caption=space_caption):
                request = self._district_request(
                    space_caption=space_caption,
                    **{field: create_place(self.env).id},
                )
                self._assert_assigned(request)

    # ------------------------------------------------------------------
    # The kvartersvärd cannot be resolved
    # ------------------------------------------------------------------
    def test_warns_when_the_area_is_not_synced(self):
        request = self._district_request()

        message = self._assert_refused(request)

        self.assertIn("synk", message)

    def test_warns_when_the_area_has_no_kvartersvard(self):
        self._create_master_row(responsible_name=False, responsible_keycloak_id=False)
        request = self._district_request()

        message = self._assert_refused(request)

        self.assertIn("kvartersvärd", message.lower())
        self.assertNotIn("synk", message)

    def test_warns_when_the_kvartersvard_has_no_odoo_user(self):
        self._create_master_row(responsible_keycloak_id="sub-never-logged-in")
        request = self._district_request()

        message = self._assert_refused(request)

        self.assertIn(KVV_NAME, message)

    def test_warns_when_the_kvartersvard_user_is_archived(self):
        self._create_master_row()
        self.kvv_user.active = False
        request = self._district_request()

        message = self._assert_refused(request)

        self.assertIn(KVV_NAME, message)

    def test_warns_when_the_kvartersvard_is_not_in_the_group(self):
        self._create_master_row()
        self.vast_team.member_ids = [(3, self.kvv_user.id)]
        request = self._district_request()

        message = self._assert_refused(request)

        self.assertIn(KVV_NAME, message)
        self.assertIn(self.vast_team.with_user(self.internal_user).name, message)

    # ------------------------------------------------------------------
    # The ärende does not qualify
    # ------------------------------------------------------------------
    def test_warns_to_set_priority_first(self):
        self._create_master_row()
        request = self._district_request(priority_expanded=False)
        self.assertFalse(request.priority_expanded)

        message = self._assert_refused(request)

        self.assertIn("prioritet", message.lower())

    def test_keeps_an_existing_resurs(self):
        self._create_master_row()
        other = create_internal_user(self.env, name="Robin Testsson")
        self.vast_team.member_ids = [(4, other.id)]
        request = self._district_request(user_id=other.id)
        stage = request.stage_id

        params = self._click(request)

        self.assertEqual(params["type"], "info")
        self.assertEqual(params["message"], "Ärendet har redan resursen Robin Testsson.")
        self.assertEqual(request.user_id, other)
        self.assertEqual(request.stage_id, stage)

    def test_warns_when_the_group_is_not_a_district_group(self):
        self._create_master_row()
        kundcenter = self.env.ref("onecore_maintenance_extension.7")
        kundcenter.member_ids = [(4, self.kvv_user.id)]
        request = self._district_request(maintenance_team_id=kundcenter.id)

        message = self._assert_refused(request)

        self.assertIn("distrikt", message.lower())

    def test_refuses_an_archived_request(self):
        self._create_master_row()
        request = self._district_request()
        request.sudo().write({"archive": True})

        self._assert_refused(request)

    def test_refuses_a_closed_request(self):
        self._create_master_row()
        request = self._district_request()
        # As an internal user: root is a contractor and may not close.
        request.with_user(self.internal_user).write(
            {"stage_id": self.env.ref("maintenance.stage_6").id}
        )
        self.assertTrue(request.stage_id.done)

        self._assert_refused(request)

    # ------------------------------------------------------------------
    # Missing kvv area
    # ------------------------------------------------------------------
    def _apartment_request_without_area(self):
        request = self._apartment_request(maintenance_team_id=self.vast_team.id)
        self.assertFalse(request.kvv_area_code)
        return request

    def test_looks_up_a_missing_kvv_area_in_onecore(self):
        self._create_master_row()
        request = self._apartment_request_without_area()
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi:
            MockApi.return_value.fetch_kvv_area_for_location.return_value = kvv_payload()
            self._assert_assigned(request)

        self.assertEqual(request.kvv_area_code, "61141")

    def test_warns_when_the_kvv_area_cannot_be_looked_up(self):
        self._create_master_row()
        request = self._apartment_request_without_area()  # OneCore unconfigured

        message = self._assert_refused(request)

        self.assertIn("saknar kvartersvärdsområde", message)

    # ------------------------------------------------------------------
    # Access
    # ------------------------------------------------------------------
    def test_blocked_for_external_contractor(self):
        self._create_master_row()
        contractor = create_external_contractor_user(self.env)
        self.vast_team.member_ids = [(4, contractor.id)]
        request = self._district_request()

        # AccessError is a UserError, so the text tells the guard apart.
        with self.assertRaisesRegex(
            UserError, "Endast interna användare.*kvartersvärd"
        ):
            request.with_user(contractor).action_assign_kvv_responsible()

        self.assertFalse(request.user_id)

    # ------------------------------------------------------------------
    # Form view
    # ------------------------------------------------------------------
    def test_form_button_and_when_it_is_hidden(self):
        arch = etree.fromstring(
            self.env["maintenance.request"]
            .with_user(self.internal_user)
            .get_view(view_type="form")["arch"]
        )

        buttons = arch.xpath("//button[@name='action_assign_kvv_responsible']")

        self.assertEqual(len(buttons), 1)
        self.assertEqual(buttons[0].get("type"), "object")
        self.assertEqual(buttons[0].get("string"), "Tilldela kvartersvärd")
        hidden_when = buttons[0].get("invisible").split(" or ")
        for condition in (
            "not assign_kvv_responsible_enabled",
            "user_id",
            "not maintenance_team_cost_center_code",
            "not id",
            "user_is_external_contractor",
        ):
            self.assertIn(condition, hidden_when)
