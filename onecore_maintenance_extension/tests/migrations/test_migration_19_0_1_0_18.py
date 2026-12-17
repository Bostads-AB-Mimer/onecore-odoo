"""Tests for migrations/19.0.1.0.18/post-migration.py.

Call notes ("Ringde hyresgästen på …") on ärenden were posted as
notification + mail.mt_note, which the log's default view hides. The
migration turns them into comments, like the note the phone button posts
now. Old rows are made with the phone button and set back to notification
with raw SQL, so the test runs on the body the button really stores.
"""

import importlib.util
import os

from odoo.tests import tagged
from odoo.tests.common import TransactionCase

from ..utils.test_utils import (
    create_internal_user,
    create_maintenance_request,
    create_tenant,
)


def _load_migration():
    """Load migrations/19.0.1.0.18/post-migration.py by file path: migration
    directories are not valid package names."""
    module_root = os.path.dirname(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    )
    path = os.path.join(module_root, "migrations", "19.0.1.0.18", "post-migration.py")
    spec = importlib.util.spec_from_file_location("call_note_post_migration", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@tagged("onecore")
class TestMigration19_0_1_0_18(TransactionCase):
    def setUp(self):
        super().setUp()
        self.migration = _load_migration()
        self.user = create_internal_user(self.env)
        tenant = create_tenant(self.env, phone_number="070-123 45 67")
        self.request = create_maintenance_request(self.env, tenant_id=tenant.id)
        self.note_subtype = self.env.ref("mail.mt_note")

    def _old_call_note(self):
        """A call note as it was stored before the upgrade."""
        before = self._request_messages()
        self.request.with_user(self.user).call_phone_number()
        note = self._request_messages() - before
        self.assertEqual(len(note), 1)
        self._set(note, message_type="notification")
        return note

    def _request_messages(self):
        return self.env["mail.message"].search(
            [
                ("model", "=", "maintenance.request"),
                ("res_id", "=", self.request.id),
            ]
        )

    def _set(self, message, **values):
        self.env.flush_all()
        columns = ", ".join(f"{column} = %s" for column in values)
        self.env.cr.execute(
            f"UPDATE mail_message SET {columns} WHERE id = %s",
            (*values.values(), message.id),
        )
        self.env.invalidate_all()

    def _row(self, message):
        self.env.flush_all()
        self.env.cr.execute(
            "SELECT message_type, write_date, ctid::text FROM mail_message "
            "WHERE id = %s",
            (message.id,),
        )
        return self.env.cr.fetchone()

    def _migrate(self):
        self.env.flush_all()
        self.migration.migrate(self.env.cr, "19.0.1.0.17")
        self.env.invalidate_all()

    def test_old_call_note_becomes_a_comment(self):
        note = self._old_call_note()
        _type, write_date, _ctid = self._row(note)
        messages_before = self._request_messages()

        self._migrate()

        message_type, write_date_after, _ctid = self._row(note)
        self.assertEqual(message_type, "comment")
        self.assertEqual(write_date_after, write_date)
        self.assertEqual(self._request_messages(), messages_before)

    def test_quoted_sentence_and_other_models_are_untouched(self):
        """Guard: a change note that quotes the sentence, and a note with the
        call note's body on another model, stay notifications."""
        call_note = self._old_call_note()
        change_note = self.request.message_post(
            body="Beskrivning",
            message_type="notification",
            subtype_xmlid="mail.mt_note",
        )
        self._set(
            change_note,
            body="<div>Beskrivning: – → Ringde hyresgästen på 070</div>",
        )
        partner = self.env["res.partner"].create({"name": "Kontakt"})
        partner_note = partner.message_post(
            body="Kontakt",
            message_type="notification",
            subtype_xmlid="mail.mt_note",
        )
        self._set(partner_note, body=str(call_note.body))

        self._migrate()

        self.assertEqual(self._row(change_note)[0], "notification")
        self.assertEqual(self._row(partner_note)[0], "notification")
        self.assertEqual(self._row(call_note)[0], "comment")

    def test_second_run_changes_nothing(self):
        """Guard: the migration can be re-run. An UPDATE always writes a new
        row version, so an unchanged ctid means the row was not written."""
        note = self._old_call_note()
        self._migrate()
        first = self._row(note)
        self.assertEqual(first[0], "comment")

        self._migrate()

        self.assertEqual(self._row(note), first)
