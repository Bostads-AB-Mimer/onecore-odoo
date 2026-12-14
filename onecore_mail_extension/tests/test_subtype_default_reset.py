"""MIM-2138 — the internal subtypes keep Odoo's default (not followed)."""

import importlib.util
import os

from odoo.tests import TransactionCase, tagged


def _load_reset_migration():
    """Load migrations/19.0.1.0.3/post-migration.py by path, since the
    directory name is not a valid Python identifier."""
    module_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    path = os.path.join(module_root, "migrations", "19.0.1.0.3", "post-migration.py")
    spec = importlib.util.spec_from_file_location("mim_2138_post_migration", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@tagged("onecore", "post_install", "-at_install")
class TestSubtypeDefaultReset(TransactionCase):
    def setUp(self):
        super().setUp()
        self.note = self.env.ref("mail.mt_note")
        self.activities = self.env.ref("mail.mt_activities")

    def test_fresh_install_leaves_internal_subtypes_not_default(self):
        self.assertIs(self.note.default, False)
        self.assertIs(self.activities.default, False)

    def test_reset_turns_the_default_off_and_can_be_rerun(self):
        migration = _load_reset_migration()
        (self.note + self.activities).write({"default": True})

        migration.reset_internal_subtype_defaults(self.env)

        self.assertIs(self.note.default, False)
        self.assertIs(self.activities.default, False)

        migration.reset_internal_subtype_defaults(self.env)

        self.assertIs(self.note.default, False)
        self.assertIs(self.activities.default, False)
