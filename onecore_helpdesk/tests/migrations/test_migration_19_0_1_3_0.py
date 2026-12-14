"""Tests for migrations/19.0.1.3.0/post-migration.py.

The P1 alarm's template and rule are noupdate data, so an upgrade alone leaves
a database that already has them on their first release.

The database starts as such a database does: the rule fires when the priority
is set to P1, it has only the mail action, and the template mails every member.
"""

import importlib.util
import os
from ast import literal_eval

from odoo.tests import TransactionCase, tagged

RELEASED_PARTNER_TO = (
    "{{ ','.join(str(partner_id) for partner_id in "
    "object.team_id.user_ids.partner_id.ids) }}"
)


def _load_migration():
    """Load migrations/19.0.1.3.0/post-migration.py by file path: migration
    directories are not valid package names."""
    module_root = os.path.dirname(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    )
    path = os.path.join(module_root, "migrations", "19.0.1.3.0", "post-migration.py")
    spec = importlib.util.spec_from_file_location("p1_alarm", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@tagged("onecore", "post_install", "-at_install")
class TestP1AlarmMigration(TransactionCase):
    def setUp(self):
        super().setUp()
        ref = self.env.ref
        self.rule = ref("onecore_helpdesk.automation_p1_alarm")
        self.template = ref("onecore_helpdesk.mail_template_p1_alarm")
        mark_sent = ref(
            "onecore_helpdesk.action_p1_alarm_mark_sent", raise_if_not_found=False
        )
        if mark_sent:
            mark_sent.unlink()
        self.rule.write(
            {
                "trigger": "on_priority_set",
                "trg_selection_field_id": ref(
                    "helpdesk_mgmt.selection__helpdesk_ticket__priority__3"
                ).id,
            }
        )
        self.rule.filter_domain = '[("priority", "=", "3")]'
        self.template.partner_to = RELEASED_PARTNER_TO

    def _migrate(self):
        _load_migration().migrate(self.env.cr, "19.0.1.1.0")

    def _assert_current_alarm(self):
        ref = self.env.ref
        self.assertEqual(self.rule.trigger, "on_create_or_write")
        self.assertEqual(
            [tuple(leaf) for leaf in literal_eval(self.rule.filter_domain or "[]")],
            [
                ("priority", "=", "3"),
                ("team_id", "!=", False),
                ("p1_alarm_sent", "=", False),
            ],
        )
        self.assertEqual(
            self.rule.trigger_field_ids,
            ref("helpdesk_mgmt.field_helpdesk_ticket__priority")
            + ref("helpdesk_mgmt.field_helpdesk_ticket__team_id"),
        )
        # mail first, then mark the ticket as alarmed
        self.assertEqual(
            self.rule.action_server_ids.mapped("state"), ["mail_post", "object_write"]
        )
        self.assertIn("filtered('email')", self.template.partner_to)

    def test_migration_updates_the_released_alarm(self):
        self._migrate()

        self._assert_current_alarm()

    def test_migration_can_run_twice(self):
        self._migrate()
        self._migrate()

        self._assert_current_alarm()
