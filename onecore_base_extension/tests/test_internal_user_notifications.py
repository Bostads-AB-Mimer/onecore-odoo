"""Internal users get their notifications "In Odoo", portal users keep e-mail.

notification_type is a stored compute on membership in
mail.group_mail_notification_type_inbox, so what is checked here is both the
field and the group.
"""

import importlib.util
import os

from lxml import etree

from odoo import Command
from odoo.tests import Form, tagged
from odoo.tests.common import TransactionCase


def _load_inbox_migration():
    """Load migrations/19.0.1.0.4/post-migration.py by path (the directory
    name is not a valid Python identifier)."""
    module_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    path = os.path.join(module_root, "migrations", "19.0.1.0.4", "post-migration.py")
    spec = importlib.util.spec_from_file_location("inbox_notifications_migration", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@tagged("onecore", "post_install", "-at_install")
class TestInternalUserNotifications(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.group_user = cls.env.ref("base.group_user")
        cls.group_portal = cls.env.ref("base.group_portal")
        cls.group_system = cls.env.ref("base.group_system")
        cls.inbox_group = cls.env.ref("mail.group_mail_notification_type_inbox")
        cls.Users = cls.env["res.users"].with_context(no_reset_password=True)

    def _create_internal(self, login, **extra):
        vals = {
            "name": login,
            "login": login,
            "group_ids": [Command.set([self.group_user.id])],
        }
        vals.update(extra)
        return self.Users.create(vals)

    def _create_portal(self, login):
        return self.Users.create(
            {
                "name": login,
                "login": login,
                "group_ids": [Command.set([self.group_portal.id])],
            }
        )

    def _set_email(self, user):
        """Put a user in the state an internal user had before: on e-mail and
        out of the inbox group."""
        user.write({"notification_type": "email"})
        self.assertEqual(user.notification_type, "email")
        self.assertNotIn(self.inbox_group, user.group_ids)

    # ------------------------------------------------------------------
    # Create
    # ------------------------------------------------------------------
    def test_internal_user_created_without_notification_type_gets_inbox(self):
        user = self._create_internal("notif_plain@example.com")

        self.assertEqual(user.notification_type, "inbox")
        self.assertIn(self.inbox_group, user.group_ids)

    def test_user_created_in_the_admin_form_gets_inbox(self):
        """The form sends Odoo's default 'email' along with the other fields."""
        with Form(self.Users, view="base.view_users_form") as form:
            form.name = "Notif Form"
            form.login = "notif_form@example.com"
        user = form.record

        self.assertFalse(user.share)
        self.assertEqual(user.notification_type, "inbox")
        self.assertIn(self.inbox_group, user.group_ids)

    def test_explicit_email_on_create_of_an_internal_user_is_overridden(self):
        user = self._create_internal(
            "notif_explicit@example.com", notification_type="email"
        )

        self.assertEqual(user.notification_type, "inbox")
        self.assertIn(self.inbox_group, user.group_ids)

    def test_batch_create_gives_inbox_to_internal_and_email_to_portal(self):
        internal, portal = self.Users.create(
            [
                {
                    "name": "Notif Batch Internal",
                    "login": "notif_batch_internal@example.com",
                    "group_ids": [Command.set([self.group_user.id])],
                },
                {
                    "name": "Notif Batch Portal",
                    "login": "notif_batch_portal@example.com",
                    "group_ids": [Command.set([self.group_portal.id])],
                },
            ]
        )

        self.assertEqual(internal.notification_type, "inbox")
        self.assertIn(self.inbox_group, internal.group_ids)
        self.assertTrue(portal.share)
        self.assertEqual(portal.notification_type, "email")
        self.assertNotIn(self.inbox_group, portal.group_ids)

    def test_inbox_survives_a_later_group_change(self):
        user = self._create_internal("notif_groups@example.com")

        user.write(
            {"group_ids": [Command.link(self.env.ref("base.group_partner_manager").id)]}
        )

        self.assertEqual(user.notification_type, "inbox")
        self.assertIn(self.inbox_group, user.group_ids)

    def test_admin_can_switch_an_internal_user_to_email_afterwards(self):
        user = self._create_internal("notif_switch@example.com")
        self.assertEqual(user.notification_type, "inbox")

        user.write({"notification_type": "email"})

        self.assertEqual(user.notification_type, "email")
        self.assertNotIn(self.inbox_group, user.group_ids)

    # ------------------------------------------------------------------
    # Migration
    # ------------------------------------------------------------------
    def test_migration_links_a_user_whose_column_says_inbox_without_the_group(self):
        """The hand UPDATE in prod set only the column; the next group change
        would put the user back on e-mail."""
        migration = _load_inbox_migration()
        user = self._create_internal("notif_sql@example.com")
        self._set_email(user)
        self.env.cr.execute(
            "UPDATE res_users SET notification_type = 'inbox' WHERE id = %s",
            [user.id],
        )
        self.env.invalidate_all()

        migration.migrate(self.env.cr, "19.0.1.0.3")
        self.env.invalidate_all()

        self.assertIn(self.inbox_group, user.group_ids)
        user.write(
            {"group_ids": [Command.link(self.env.ref("base.group_partner_manager").id)]}
        )
        self.assertEqual(user.notification_type, "inbox")

    def test_migration_moves_an_active_internal_user_from_email_to_inbox(self):
        migration = _load_inbox_migration()
        user = self._create_internal("notif_active@example.com")
        self._set_email(user)

        migration.migrate(self.env.cr, "19.0.1.0.3")
        self.env.invalidate_all()

        self.assertEqual(user.notification_type, "inbox")
        self.assertIn(self.inbox_group, user.group_ids)

    def test_migration_moves_an_archived_internal_user_from_email_to_inbox(self):
        migration = _load_inbox_migration()
        user = self._create_internal("notif_archived@example.com")
        self._set_email(user)
        user.active = False

        migration.migrate(self.env.cr, "19.0.1.0.3")
        self.env.invalidate_all()

        self.assertEqual(user.notification_type, "inbox")
        self.assertIn(self.inbox_group, user.group_ids)

    def test_migration_leaves_a_portal_user_on_email(self):
        migration = _load_inbox_migration()
        portal = self._create_portal("notif_mig_portal@example.com")

        migration.migrate(self.env.cr, "19.0.1.0.3")
        self.env.invalidate_all()

        self.assertEqual(portal.notification_type, "email")
        self.assertNotIn(self.inbox_group, portal.group_ids)

    def test_migration_can_run_twice(self):
        migration = _load_inbox_migration()
        user = self._create_internal("notif_twice@example.com")
        self._set_email(user)

        migration.migrate(self.env.cr, "19.0.1.0.3")
        migration.migrate(self.env.cr, "19.0.1.0.3")
        self.env.invalidate_all()

        self.assertEqual(user.notification_type, "inbox")
        self.assertIn(self.inbox_group, user.group_ids)

    # ------------------------------------------------------------------
    # Preferences
    # ------------------------------------------------------------------
    def _preferences_notification_fields(self, user):
        """How many notification_type fields the user's Preferences form has."""
        view = self.env.ref("base.view_users_form_simple_modif")
        views = (
            self.env["res.users"]
            .with_user(user)
            .get_views([(view.id, "form")])
        )
        arch = etree.fromstring(views["views"]["form"]["arch"])
        return len(arch.xpath("//field[@name='notification_type']"))

    def test_notification_choice_in_preferences_is_for_system_admins_only(self):
        non_admin = self._create_internal("notif_pref_user@example.com")
        admin = self.Users.create(
            {
                "name": "Notif Pref Admin",
                "login": "notif_pref_admin@example.com",
                "group_ids": [Command.set([self.group_user.id, self.group_system.id])],
            }
        )

        self.assertEqual(self._preferences_notification_fields(non_admin), 0)
        self.assertEqual(self._preferences_notification_fields(admin), 1)
