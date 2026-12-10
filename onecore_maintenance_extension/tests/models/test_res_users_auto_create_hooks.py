"""Tests for what this module contributes to a user onecore_auth creates at
their first Keycloak login (MIM-2010).

The hooks are called directly. That the user actually ends up with the values
is covered end to end in onecore_auth/tests/test_auto_create_user.py; what
matters here is this module's half of the contract.
"""
from odoo.tests import TransactionCase, tagged


# post_install: onecore_auth defines the other half of the hooks, and with the
# whole registry loaded the result does not depend on the module load order.
@tagged("onecore", "post_install", "-at_install")
class TestAutoCreateHooks(TransactionCase):
    def test_group_hook_adds_request_admin(self):
        """Without Admin Ärendehantering an internal user sees no requests."""
        group_ids = self.env["res.users"]._auto_create_group_ids()

        self.assertIn(self.env.ref("maintenance.group_equipment_manager").id, group_ids)

    def test_values_hook_sets_inbox_notifications(self):
        """Odoo's default is "By e-mail"; the "Olästa meddelanden" filter and
        the unread indicators only work for "In Odoo"."""
        values = self.env["res.users"]._auto_create_user_values({})

        self.assertEqual(values["notification_type"], "inbox")

    def test_relink_hook_adds_request_admin_for_an_employee_only(self):
        """Every mimer.nu account needs Admin Ärendehantering; the external
        contractors are the one group that works without it."""
        from ..utils.test_utils import (
            create_external_contractor_user,
            create_internal_user,
        )

        manager_id = self.env.ref("maintenance.group_equipment_manager").id
        employee = create_internal_user(self.env)
        contractor = create_external_contractor_user(self.env)
        Users = self.env["res.users"]

        self.assertIn(manager_id, Users._auto_relink_group_ids(employee))
        self.assertNotIn(manager_id, Users._auto_relink_group_ids(contractor))

    def test_hooks_merge_with_the_other_modules_contribution(self):
        """The hooks are cooperative (getattr(super()) rather than a plain
        override) because this module and onecore_auth do not depend on each
        other and may load in either order. Whatever the MRO turned out to
        be, nobody's contribution may be shadowed."""
        Users = self.env["res.users"]
        if "onecore_auth" not in self.env.registry._init_modules:
            self.skipTest("onecore_auth is not installed")

        group_ids = Users._auto_create_group_ids()
        values = Users._auto_create_user_values({})

        for group in Users._default_groups():
            self.assertIn(group.id, group_ids)
        self.assertIn(self.env.ref("maintenance.group_equipment_manager").id, group_ids)
        self.assertEqual(values["notification_type"], "inbox")
        self.assertEqual(values["tz"], "Europe/Stockholm")

    # ------------------------------------------------------------------
    # MIM-1978: start page at every Keycloak login
    # ------------------------------------------------------------------
    def test_after_signin_hook_gives_a_kvv_their_start_page(self):
        from ..utils.test_utils import create_internal_user

        self.env["maintenance.kvv.area"].sudo().create(
            {"code": "61141", "name": "Väst 1", "responsible_keycloak_id": "kc-hook"}
        )
        kvv = create_internal_user(self.env, oauth_uid="kc-hook")
        self.assertFalse(kvv.action_id)

        self.env["res.users"]._after_keycloak_signin(kvv.login, {"user_id": "kc-hook"})

        self.assertEqual(
            kvv.action_id.id,
            self.env.ref("onecore_maintenance_extension.action_my_kvv_area_requests").id,
        )

    def test_after_signin_hook_keeps_a_chosen_start_page(self):
        from ..utils.test_utils import create_internal_user

        self.env["maintenance.cost.center"].sudo().create(
            {"code": "61140", "name": "Distrikt Väst", "lead_keycloak_id": "kc-chef"}
        )
        stock = self.env.ref("maintenance.hr_equipment_request_action")
        chef = create_internal_user(self.env, oauth_uid="kc-chef", action_id=stock.id)
        fresh_chef = create_internal_user(self.env, oauth_uid="kc-chef")

        Users = self.env["res.users"]
        Users._after_keycloak_signin(chef.login, {"user_id": "kc-chef"})
        Users._after_keycloak_signin(fresh_chef.login, {"user_id": "kc-chef"})

        self.assertEqual(chef.action_id.id, stock.id)
        self.assertEqual(
            fresh_chef.action_id.id,
            self.env.ref("onecore_maintenance_extension.action_my_district_requests").id,
        )
