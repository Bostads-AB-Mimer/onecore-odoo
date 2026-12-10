"""Tests for HomeActionService: which start page (res.users.action_id) a
kvartersvärd or distriktschef gets, applied only to users without one, and the
nightly cron that applies it after the area and cost-center syncs.

Kvartersvärdar are matched on maintenance.kvv.area.responsible_keycloak_id,
chefs and deputies on maintenance.cost.center.lead_keycloak_id /
deputy_keycloak_id, always against the user's stored oauth_uid.
"""
from unittest.mock import patch

from odoo.tests import tagged
from odoo.tests.common import TransactionCase
from odoo.tools import mute_logger

from ...utils.test_utils import (
    create_external_contractor_user,
    create_internal_user,
)
from ....models.services.management_area_service import ManagementAreaService


@tagged("onecore")
class TestHomeActionService(TransactionCase):
    def setUp(self):
        super().setUp()
        # Imported here so the rest of the suite still collects while the
        # module does not exist.
        from ....models.services.home_action_service import HomeActionService

        self.HomeActionService = HomeActionService
        self.service = HomeActionService(self.env)

        # res.users.action_id points at ir.actions.actions; records of
        # different models never compare equal, so browse the refs as that.
        Actions = self.env["ir.actions.actions"]
        self.my_area = Actions.browse(
            self.env.ref("onecore_maintenance_extension.action_my_kvv_area_requests").id
        )
        self.my_district = Actions.browse(
            self.env.ref("onecore_maintenance_extension.action_my_district_requests").id
        )
        self.stock_requests = Actions.browse(
            self.env.ref("maintenance.hr_equipment_request_action").id
        )

        KvvArea = self.env["maintenance.kvv.area"].sudo()
        KvvArea.create(
            {"code": "61141", "name": "Väst 1", "cost_center_code": "61140",
             "responsible_keycloak_id": "kc-kvv"}
        )
        KvvArea.create(
            {"code": "61142", "name": "Väst 2", "cost_center_code": "61140",
             "responsible_keycloak_id": "kc-both"}
        )
        KvvArea.create(
            {"code": "61143", "name": "Väst 3", "cost_center_code": "61140",
             "responsible_keycloak_id": "kc-archived"}
        )
        KvvArea.create(
            {"code": "61144", "name": "Väst 4", "cost_center_code": "61140",
             "responsible_keycloak_id": "kc-contractor"}
        )
        KvvArea.create(
            {"code": "61145", "name": "Väst 5", "cost_center_code": "61140",
             "responsible_keycloak_id": "kc-chosen"}
        )
        # Nobody resolved in Keycloak: arrives as no id at all
        KvvArea.create({"code": "61146", "name": "Väst 6", "cost_center_code": "61140"})

        CostCenter = self.env["maintenance.cost.center"].sudo()
        CostCenter.create(
            {"code": "61140", "name": "Distrikt Väst",
             "lead_keycloak_id": "kc-lead", "deputy_keycloak_id": "kc-dep"}
        )
        CostCenter.create(
            {"code": "61120", "name": "Distrikt Öst", "lead_keycloak_id": "kc-both"}
        )
        # Mimer Student: a chef and no deputy
        CostCenter.create(
            {"code": "61150", "name": "Mimer Student", "lead_keycloak_id": "kc-student"}
        )

        self.kvv = create_internal_user(self.env, oauth_uid="kc-kvv")
        self.lead = create_internal_user(self.env, oauth_uid="kc-lead")
        self.deputy = create_internal_user(self.env, oauth_uid="kc-dep")
        self.both = create_internal_user(self.env, oauth_uid="kc-both")
        self.chosen = create_internal_user(
            self.env, oauth_uid="kc-chosen", action_id=self.stock_requests.id
        )
        self.archived = create_internal_user(
            self.env, oauth_uid="kc-archived", active=False
        )
        self.contractor = create_external_contractor_user(
            self.env, oauth_uid="kc-contractor"
        )
        self.no_keycloak = create_internal_user(self.env)
        self.nobody = create_internal_user(self.env, oauth_uid="kc-nobody")

        for user in (self.kvv, self.lead, self.deputy, self.both, self.archived,
                     self.contractor, self.no_keycloak, self.nobody):
            self.assertFalse(user.action_id, "fixture: no start page yet")

    def _clear_masters(self):
        self.env["maintenance.kvv.area"].sudo().search([]).unlink()
        self.env["maintenance.cost.center"].sudo().search([]).unlink()

    # ------------------------------------------------------------------
    # area_lead_keycloak_ids
    # ------------------------------------------------------------------
    def test_area_lead_keycloak_ids_unions_stewards_chefs_and_deputies(self):
        self.assertEqual(
            self.service.area_lead_keycloak_ids(),
            {"kc-kvv", "kc-both", "kc-archived", "kc-contractor", "kc-chosen",
             "kc-lead", "kc-dep", "kc-student"},
        )

    def test_area_lead_keycloak_ids_is_empty_without_masters(self):
        self._clear_masters()

        self.assertEqual(self.service.area_lead_keycloak_ids(), set())

    # ------------------------------------------------------------------
    # apply
    # ------------------------------------------------------------------
    def test_kvv_without_start_page_gets_my_area(self):
        changed = self.service.apply(self.kvv)

        self.assertEqual(changed, self.kvv)
        self.assertEqual(self.kvv.action_id, self.my_area)

    def test_chef_and_deputy_get_my_district(self):
        changed = self.service.apply(self.lead | self.deputy)

        self.assertEqual(changed, self.lead | self.deputy)
        self.assertEqual(self.lead.action_id, self.my_district)
        self.assertEqual(self.deputy.action_id, self.my_district)

    def test_kvv_who_is_also_chef_gets_my_area(self):
        self.service.apply(self.both)

        self.assertEqual(self.both.action_id, self.my_area)

    def test_a_chosen_start_page_is_kept(self):
        changed = self.service.apply(self.chosen | self.kvv)

        self.assertEqual(changed, self.kvv)
        self.assertEqual(self.chosen.action_id, self.stock_requests)

    def test_users_who_do_not_qualify_are_left_alone(self):
        changed = self.service.apply(
            self.no_keycloak | self.archived | self.contractor | self.nobody | self.kvv
        )

        self.assertEqual(changed, self.kvv)
        for user in (self.no_keycloak, self.archived, self.contractor, self.nobody):
            with self.subTest(user=user.oauth_uid):
                self.assertFalse(user.action_id)

    def test_without_masters_nobody_changes(self):
        self._clear_masters()

        changed = self.service.apply(self.kvv | self.lead | self.deputy)

        self.assertFalse(changed)
        self.assertFalse((self.kvv | self.lead | self.deputy).mapped("action_id"))
        self.assertFalse(self.service.apply_all())

    def test_mixed_recordset_changes_only_the_qualifying_users(self):
        everyone = (
            self.kvv | self.lead | self.deputy | self.both | self.chosen
            | self.archived | self.contractor | self.no_keycloak | self.nobody
        )

        changed = self.service.apply(everyone)

        self.assertEqual(changed, self.kvv | self.lead | self.deputy | self.both)
        self.assertEqual(
            {user.oauth_uid: user.action_id for user in everyone},
            {
                "kc-kvv": self.my_area,
                "kc-lead": self.my_district,
                "kc-dep": self.my_district,
                "kc-both": self.my_area,
                "kc-chosen": self.stock_requests,
                "kc-archived": self.env["ir.actions.actions"],
                "kc-contractor": self.env["ir.actions.actions"],
                False: self.env["ir.actions.actions"],
                "kc-nobody": self.env["ir.actions.actions"],
            },
        )

    # ------------------------------------------------------------------
    # apply_all
    # ------------------------------------------------------------------
    def test_apply_all_finds_and_sets_the_qualifying_users(self):
        changed = self.service.apply_all()

        self.assertEqual(changed, self.kvv | self.lead | self.deputy | self.both)
        self.assertEqual(self.kvv.action_id, self.my_area)
        self.assertEqual(self.both.action_id, self.my_area)
        self.assertEqual(self.lead.action_id, self.my_district)
        self.assertEqual(self.deputy.action_id, self.my_district)
        self.assertEqual(self.chosen.action_id, self.stock_requests)
        self.assertFalse(self.archived.action_id)
        self.assertFalse(self.contractor.action_id)
        self.assertFalse(self.nobody.action_id)

    # ------------------------------------------------------------------
    # Nightly cron (_cron_sync_kvv_areas)
    # ------------------------------------------------------------------
    def test_cron_applies_start_pages_after_the_syncs(self):
        with patch.object(
            ManagementAreaService, "sync_kvv_areas", return_value=2
        ), patch.object(ManagementAreaService, "sync_cost_centers", return_value=1):
            result = self.env["maintenance.request"]._cron_sync_kvv_areas()

        self.assertEqual(result, 3)
        self.assertEqual(self.kvv.action_id, self.my_area)
        self.assertEqual(self.lead.action_id, self.my_district)
        self.assertEqual(self.chosen.action_id, self.stock_requests)

    def test_cron_applies_from_stored_rows_when_onecore_is_not_configured(self):
        self.env["ir.config_parameter"].sudo().set_param("onecore_base_url", "")

        result = self.env["maintenance.request"]._cron_sync_kvv_areas()

        self.assertEqual(result, 0)
        self.assertEqual(self.kvv.action_id, self.my_area)
        self.assertEqual(self.deputy.action_id, self.my_district)

    def test_cron_keeps_the_sync_when_applying_start_pages_fails(self):
        """A database error while applying start pages aborts the
        transaction; it must roll back only that step, so the syncs stand."""

        def failing_apply_all(service):
            service.env.cr.execute("SELECT 1 / 0")

        with patch.object(
            ManagementAreaService, "sync_kvv_areas", return_value=2
        ), patch.object(
            ManagementAreaService, "sync_cost_centers", return_value=1
        ), patch.object(
            self.HomeActionService, "apply_all", autospec=True,
            side_effect=failing_apply_all,
        ) as apply_all, mute_logger("odoo.sql_db"), self.assertLogs(
            "odoo.addons.onecore_maintenance_extension.models.maintenance", "ERROR"
        ):
            result = self.env["maintenance.request"]._cron_sync_kvv_areas()

        self.assertEqual(result, 3)
        self.assertTrue(apply_all.called)
        # The cursor still works after the step failed
        self.env.cr.execute("SELECT 1")
        self.assertEqual(self.env.cr.fetchone(), (1,))
