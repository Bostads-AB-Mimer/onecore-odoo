from lxml import etree

from odoo.tests.common import TransactionCase
from odoo.tests import tagged
from odoo.exceptions import AccessError

from ..utils.test_utils import create_maintenance_request


@tagged("onecore")
class TestMaintenanceBasicUserSecurity(TransactionCase):
    def setUp(self):
        super().setUp()

        self.basic_user_with_maintenance_permissions = self.env["res.users"].create(
            {
                "name": "Basic User With Permissions",
                "login": "basic_with_perms@test.com",
                "email": "basic_with_perms@test.com",
                "group_ids": [(6, 0, [
                    self.env.ref("base.group_user").id,
                    self.env.ref("maintenance.group_equipment_manager").id,
                ])],
            }
        )

        self.basic_user_without_maintenance_permissions = self.env["res.users"].create(
            {
                "name": "Basic User Without Permissions",
                "login": "basic_no_perms@test.com",
                "email": "basic_no_perms@test.com",
                "group_ids": [(6, 0, [
                    self.env.ref("base.group_user").id,
                ])],
            }
        )

    def test_basic_user_with_permissions_can_create_maintenance_records(self):
        """Basic users with maintenance permissions should be able to create maintenance records"""
        basic_user_env = self.env(user=self.basic_user_with_maintenance_permissions)

        request = create_maintenance_request(basic_user_env)
        self.assertTrue(request.exists())

    def test_basic_user_without_permissions_cannot_create_maintenance_records(self):
        """Basic users without maintenance permissions should not be able to create maintenance records"""
        unprivileged_env = self.env(user=self.basic_user_without_maintenance_permissions)

        with self.assertRaises(AccessError):
            create_maintenance_request(unprivileged_env)

    def test_basic_user_with_permissions_can_read_maintenance_records(self):
        """Basic users with maintenance permissions should be able to read maintenance records"""
        request = create_maintenance_request(self.env)

        basic_user_env = self.env(user=self.basic_user_with_maintenance_permissions)
        request_as_user = basic_user_env["maintenance.request"].browse(request.id)
        self.assertEqual(request_as_user.id, request.id)

    def test_basic_user_without_permissions_cannot_read_maintenance_records(self):
        """Basic users without maintenance permissions should not be able to read maintenance records"""
        request = create_maintenance_request(self.env)

        unprivileged_env = self.env(user=self.basic_user_without_maintenance_permissions)
        with self.assertRaises(AccessError):
            unprivileged_env["maintenance.request"].browse(request.id).name

    def test_basic_user_with_permissions_can_update_maintenance_records(self):
        """Basic users with maintenance permissions should be able to update maintenance records"""
        request = create_maintenance_request(self.env)

        basic_user_env = self.env(user=self.basic_user_with_maintenance_permissions)
        request_as_user = basic_user_env["maintenance.request"].browse(request.id)
        request_as_user.write({"name": "Updated by basic user with permissions"})
        self.assertEqual(request_as_user.name, "Updated by basic user with permissions")

    def test_basic_user_without_permissions_cannot_update_maintenance_records(self):
        """Basic users without maintenance permissions should not be able to update maintenance records"""
        request = create_maintenance_request(self.env)

        unprivileged_env = self.env(user=self.basic_user_without_maintenance_permissions)
        request_as_unprivileged = unprivileged_env["maintenance.request"].browse(request.id)
        with self.assertRaises(AccessError):
            request_as_unprivileged.write({"name": "Unauthorized update"})

    def _create_system_admin(self):
        return self.env["res.users"].create(
            {
                "name": "System Admin",
                "login": "sysadmin_mim2348@test.com",
                "email": "sysadmin_mim2348@test.com",
                "group_ids": [(6, 0, [
                    self.env.ref("base.group_user").id,
                    self.env.ref("base.group_system").id,
                    self.env.ref("maintenance.group_equipment_manager").id,
                ])],
            }
        )

    def _view_root_delete(self, user):
        form_view = self.env.ref("maintenance.hr_equipment_request_view_form")
        list_view = self.env.ref("maintenance.hr_equipment_request_view_tree")
        result = (
            self.env["maintenance.request"]
            .with_user(user)
            .get_views([(form_view.id, "form"), (list_view.id, "list")])
        )
        form_root = etree.fromstring(result["views"]["form"]["arch"])
        list_root = etree.fromstring(result["views"]["list"]["arch"])
        return form_root.get("delete"), list_root.get("delete")

    def test_basic_user_with_permissions_cannot_delete_maintenance_records(self):
        """Handläggare (equipment managers) are refused when deleting an ärende"""
        request = create_maintenance_request(self.env)

        basic_user_env = self.env(user=self.basic_user_with_maintenance_permissions)
        request_as_user = basic_user_env["maintenance.request"].browse(request.id)
        with self.assertRaises(AccessError):
            request_as_user.unlink()
        self.assertTrue(self.env["maintenance.request"].browse(request.id).exists())

    def test_system_admin_can_delete_maintenance_records(self):
        """System administrators can delete an ärende"""
        request = create_maintenance_request(self.env)
        sysadmin = self._create_system_admin()

        request.with_user(sysadmin).unlink()
        self.assertFalse(self.env["maintenance.request"].browse(request.id).exists())

    def test_basic_user_with_permissions_views_have_no_delete(self):
        """Form and list views render delete="False" for handläggare"""
        form_delete, list_delete = self._view_root_delete(
            self.basic_user_with_maintenance_permissions
        )
        self.assertEqual(form_delete, "False")
        self.assertEqual(list_delete, "False")

    def test_system_admin_form_view_keeps_delete(self):
        """The form view does not disable delete for system administrators"""
        form_delete, _list_delete = self._view_root_delete(self._create_system_admin())
        self.assertNotEqual(form_delete, "False")

    def test_basic_user_with_permissions_can_copy_maintenance_records(self):
        """Handläggare can still duplicate an ärende"""
        request = create_maintenance_request(self.env)

        copy = request.with_user(self.basic_user_with_maintenance_permissions).copy()
        self.assertTrue(copy.exists())
        self.assertNotEqual(copy.id, request.id)

    def test_only_system_group_has_unlink_on_maintenance_request(self):
        """Only base.group_system holds unlink rights on maintenance.request"""
        accesses = self.env["ir.model.access"].search(
            [
                ("model_id.model", "=", "maintenance.request"),
                ("perm_unlink", "=", True),
            ]
        )
        self.assertEqual(accesses.group_id, self.env.ref("base.group_system"))

    def test_basic_user_without_permissions_cannot_delete_maintenance_records(self):
        """Basic users without equipment manager group should not be able to delete maintenance records"""
        request = create_maintenance_request(self.env)

        unprivileged_env = self.env(user=self.basic_user_without_maintenance_permissions)
        request_as_unprivileged = unprivileged_env["maintenance.request"].browse(request.id)
        with self.assertRaises(AccessError):
            request_as_unprivileged.unlink()

    def test_basic_user_ui_visibility_flags(self):
        """Basic users with maintenance permissions should have correct UI visibility flags set"""
        request = create_maintenance_request(self.env)

        basic_user_env = self.env(user=self.basic_user_with_maintenance_permissions)
        request_as_basic_user = basic_user_env["maintenance.request"].search([('id', '=', request.id)])
        self.assertFalse(request_as_basic_user.user_is_external_contractor)
