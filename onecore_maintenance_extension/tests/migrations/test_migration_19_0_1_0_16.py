"""Tests for migrations/19.0.1.0.16 (pre- and post-migration).

The pre-migration adds the supplier_message_unread column, so that Odoo does
not compute it for every row at upgrade and move their write_date. DDL is
transactional in PostgreSQL, so the test transaction's rollback restores the
table.

Requests that already hold an unread supplier note when the module is
upgraded get last_supplier_message_at, and so supplier_message_unread, from
the notes themselves. The notes are created as mail.message rows directly, as
they sit in the database before the upgrade: message_post would stamp the
request itself.
"""

import importlib.util
import os
from datetime import datetime, timedelta

from odoo.tests import tagged
from odoo.tests.common import TransactionCase
from odoo.tools.sql import column_exists

from ..utils.test_utils import (
    create_external_contractor_user,
    create_internal_user,
    create_maintenance_request,
    create_maintenance_team,
)

NOTE_DATE = datetime(2026, 10, 1, 8, 0, 0)


def _load_migration(name="post-migration"):
    """Load a script of migrations/19.0.1.0.16 by file path: migration
    directories are not valid package names."""
    module_root = os.path.dirname(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    )
    path = os.path.join(module_root, "migrations", "19.0.1.0.16", f"{name}.py")
    spec = importlib.util.spec_from_file_location(
        f"supplier_message_{name.replace('-', '_')}", path
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@tagged("onecore")
class TestSupplierMessageMigration(TransactionCase):
    def setUp(self):
        super().setUp()
        self.migration = _load_migration()
        self.internal_user = create_internal_user(self.env)
        self.external_user = create_external_contractor_user(self.env)
        self.team = create_maintenance_team(
            self.env, member_ids=[(4, self.external_user.id)]
        )
        self.request = create_maintenance_request(
            self.env, maintenance_team_id=self.team.id
        )
        self.note_subtype = self.env.ref("mail.mt_note")

    def _note(self, author, request=None, date=NOTE_DATE, inform=True, subtype=None):
        request = request or self.request
        return self.env["mail.message"].sudo().create(
            {
                "model": "maintenance.request",
                "res_id": request.id,
                "message_type": "comment",
                "subtype_id": (subtype or self.note_subtype).id,
                "author_id": author.partner_id.id,
                "informs_opposite_party": inform,
                "body": "hej",
                "date": date,
            }
        )

    def _backfill(self):
        self.env.flush_all()
        count = self.migration.backfill_supplier_messages(self.env)
        self.env.invalidate_all()
        return count

    def _state(self, request=None):
        request = request or self.request
        return request.last_supplier_message_at, request.supplier_message_unread

    def test_unacked_note_is_flagged_with_the_newest_date(self):
        self._note(self.external_user)
        later = NOTE_DATE + timedelta(hours=2)
        self._note(self.external_user, date=later)

        self.assertEqual(self._backfill(), 1)

        self.assertEqual(self._state(), (later, True))

    def test_migrate_runs_the_backfill(self):
        self._note(self.external_user)
        self.env.flush_all()

        self.migration.migrate(self.env.cr, "19.0.1.0.15")
        self.env.invalidate_all()

        self.assertEqual(self._state(), (NOTE_DATE, True))

    def test_note_acked_after_it_was_posted_is_not_flagged(self):
        self._note(self.external_user)
        self.request.supplier_dialog_ack_at = NOTE_DATE + timedelta(hours=1)

        self._backfill()

        self.assertEqual(self._state(), (NOTE_DATE, False))

    def test_internal_and_unflagged_notes_are_left_alone(self):
        self._note(self.internal_user)
        self._note(self.external_user, inform=False)
        self._note(self.external_user, subtype=self.env.ref("mail.mt_comment"))

        self.assertEqual(self._backfill(), 0)

        self.assertEqual(self._state(), (False, False))

    def test_note_by_a_since_archived_contractor_is_flagged(self):
        self._note(self.external_user)
        self.external_user.active = False

        self._backfill()

        self.assertEqual(self._state(), (NOTE_DATE, True))

    def test_closed_and_archived_requests_with_an_unread_note_are_flagged(self):
        closed = create_maintenance_request(self.env, maintenance_team_id=self.team.id)
        closed = self.env["maintenance.request"].browse(closed.id)
        closed.with_user(self.internal_user).write({"user_id": self.internal_user.id})
        closed.with_user(self.internal_user).write(
            {"stage_id": self.env.ref("maintenance.stage_6").id}
        )
        archived = create_maintenance_request(self.env, maintenance_team_id=self.team.id)
        archived = self.env["maintenance.request"].browse(archived.id)
        archived.archive = True
        self._note(self.external_user, request=closed)
        self._note(self.external_user, request=archived)

        self._backfill()

        self.assertEqual(self._state(closed), (NOTE_DATE, True))
        self.assertEqual(self._state(archived), (NOTE_DATE, True))

    def test_second_run_updates_nothing_and_keeps_a_later_ack(self):
        self._note(self.external_user)
        self.assertEqual(self._backfill(), 1)
        self.request.supplier_dialog_ack_at = NOTE_DATE + timedelta(days=1)

        self.assertEqual(self._backfill(), 0)

        self.assertEqual(self._state(), (NOTE_DATE, False))
        self.assertEqual(
            self.request.supplier_dialog_ack_at, NOTE_DATE + timedelta(days=1)
        )

    def test_backfill_sets_the_flag_without_touching_write_date_or_uid(self):
        acked = create_maintenance_request(self.env, maintenance_team_id=self.team.id)
        acked_before = create_maintenance_request(
            self.env, maintenance_team_id=self.team.id
        )
        acked.supplier_dialog_ack_at = NOTE_DATE + timedelta(hours=1)
        acked_before.supplier_dialog_ack_at = NOTE_DATE - timedelta(hours=1)
        requests = self.request + acked + acked_before
        for request in requests:
            self._note(self.external_user, request=request)
        # Everything in a test runs at one transaction time: an old stamp
        # makes a move of write_date visible.
        old_write = (datetime(2020, 1, 1, 12, 0, 0), self.internal_user.id)
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE maintenance_request SET write_date = %s, write_uid = %s "
            "WHERE id IN %s",
            (*old_write, tuple(requests.ids)),
        )
        self.env.invalidate_all()

        self.assertEqual(self._backfill(), 3)

        self.assertEqual(self._state(), (NOTE_DATE, True))
        self.assertEqual(self._state(acked), (NOTE_DATE, False))
        self.assertEqual(self._state(acked_before), (NOTE_DATE, True))
        for request in requests:
            self.assertEqual((request.write_date, request.write_uid.id), old_write)


@tagged("onecore")
class TestSupplierMessagePreMigration(TransactionCase):
    def setUp(self):
        super().setUp()
        self.request = create_maintenance_request(self.env)
        self.env.flush_all()

    def _pre_migrate(self):
        _load_migration("pre-migration").migrate(self.env.cr, "19.0.1.0.15")

    def _flag(self):
        self.env.cr.execute(
            "SELECT supplier_message_unread FROM maintenance_request WHERE id = %s",
            (self.request.id,),
        )
        return self.env.cr.fetchone()[0]

    def test_missing_column_is_created_with_false_on_existing_rows(self):
        self.env.cr.execute(
            "ALTER TABLE maintenance_request DROP COLUMN supplier_message_unread"
        )

        self._pre_migrate()

        self.assertTrue(
            column_exists(self.env.cr, "maintenance_request", "supplier_message_unread")
        )
        self.assertIs(self._flag(), False)
        self.env.cr.execute(
            "SELECT data_type FROM information_schema.columns "
            "WHERE table_name = 'maintenance_request' "
            "AND column_name = 'supplier_message_unread'"
        )
        self.assertEqual(self.env.cr.fetchone()[0], "boolean")

    def test_existing_column_is_left_as_it_is(self):
        self.env.cr.execute(
            "UPDATE maintenance_request SET supplier_message_unread = TRUE "
            "WHERE id = %s",
            (self.request.id,),
        )

        self._pre_migrate()
        self._pre_migrate()

        self.assertIs(self._flag(), True)
