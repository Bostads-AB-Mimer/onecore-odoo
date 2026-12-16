"""Tests for migrations/19.0.1.0.17/pre-migration.py.

The presets "5" (5 dagar) and "10" (10 dagar) are removed: ärenden and
categories on "5" move to "7", those on "10" to Antal veckor 2, and stored
ir.default rows on either are deleted. The ORM
refuses both values once they are gone, so rows on them are written with raw
SQL, as they sit in the database before the upgrade. DDL is transactional in
PostgreSQL, so the test transaction's rollback restores a dropped column.
"""

import importlib.util
import json
import logging
import os
from datetime import date, datetime
from unittest.mock import patch

from odoo.tests import tagged
from odoo.tests.common import TransactionCase

from ...models.constants import PRIORITY_CUSTOM
from ..utils.test_utils import create_internal_user, create_maintenance_request

TABLE = "maintenance_request"
CATEGORY_TABLE = "maintenance_request_category"
OLD_WRITE_DATE = datetime(2020, 1, 1, 12, 0, 0)


def _load_migration():
    """Load migrations/19.0.1.0.17/pre-migration.py by file path: migration
    directories are not valid package names."""
    module_root = os.path.dirname(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    )
    path = os.path.join(module_root, "migrations", "19.0.1.0.17", "pre-migration.py")
    spec = importlib.util.spec_from_file_location("removed_presets_pre_migration", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@tagged("onecore")
class TestRemovedPriorityPresetsMigration(TransactionCase):
    """_remap_requests: "5" -> "7", "10" -> custom with 2 weeks."""

    def setUp(self):
        super().setUp()
        self.migration = _load_migration()
        self.internal_user = create_internal_user(self.env)

    def _request_on(self, value, days, due_date=None, **sql_values):
        """An ärende whose row holds ``value`` with the days and label it had
        before the upgrade, and an old write_date."""
        request = create_maintenance_request(self.env, priority_expanded="7")
        self.env.flush_all()
        values = {
            "priority_expanded": value,
            "priority_days": days,
            "priority_label": "%d dagar" % days,
            "due_date": due_date or request.request_date,
            "write_date": OLD_WRITE_DATE,
            "write_uid": self.internal_user.id,
            **sql_values,
        }
        columns = ", ".join(f"{column} = %s" for column in values)
        self.env.cr.execute(
            f"UPDATE {TABLE} SET {columns} WHERE id = %s",
            (*values.values(), request.id),
        )
        return request

    def _row(self, request):
        self.env.cr.execute(
            f"""SELECT priority_expanded, priority_weeks, priority_days,
                       priority_label, due_date, write_date, write_uid
                FROM {TABLE} WHERE id = %s""",
            (request.id,),
        )
        return self.env.cr.fetchone()

    def _remap(self):
        count = self.migration._remap_requests(self.env.cr)
        self.env.invalidate_all()
        return count

    def test_five_days_moves_to_seven_days_and_keeps_due_date(self):
        request = self._request_on(
            "5", 5, due_date=date(2026, 12, 20), priority_weeks=3
        )

        self._remap()

        self.assertEqual(
            self._row(request)[:5], ("7", 0, 7, "7 dagar", date(2026, 12, 20))
        )

    def test_ten_days_moves_to_two_weeks_and_keeps_due_date(self):
        request = self._request_on("10", 10, due_date=date(2026, 12, 25))

        self._remap()

        self.assertEqual(
            self._row(request)[:5],
            (PRIORITY_CUSTOM, 2, 14, "2 veckor", date(2026, 12, 25)),
        )
        self.assertEqual(request.due_date, date(2026, 12, 25))

    def test_write_date_and_write_uid_are_kept(self):
        five = self._request_on("5", 5)
        ten = self._request_on("10", 10)

        self.migration.migrate(self.env.cr, "19.0.1.0.16")
        self.env.invalidate_all()

        for request in (five, ten):
            self.assertEqual(
                self._row(request)[5:], (OLD_WRITE_DATE, self.internal_user.id)
            )
        self.assertEqual(five.priority_expanded, "7")
        self.assertEqual(ten.priority_label, "2 veckor")

    def test_closed_and_archived_requests_are_moved(self):
        closed = self._request_on(
            "10", 10, stage_id=self.env.ref("maintenance.stage_6").id
        )
        archived = self._request_on("10", 10, archive=True)

        self._remap()

        for request in (closed, archived):
            self.assertEqual(self._row(request)[:4], (PRIORITY_CUSTOM, 2, 14, "2 veckor"))

    def test_remaining_values_and_no_priority_are_untouched(self):
        requests = [
            create_maintenance_request(self.env, priority_expanded="0"),
            create_maintenance_request(self.env, priority_expanded="1"),
            create_maintenance_request(self.env, priority_expanded="7"),
            create_maintenance_request(
                self.env, priority_expanded=PRIORITY_CUSTOM, priority_weeks=3
            ),
            create_maintenance_request(self.env, priority_expanded=False),
        ]
        self.env.flush_all()
        before = [self._row(request) for request in requests]

        self._remap()

        self.assertEqual([self._row(request) for request in requests], before)
        self.assertEqual(before[3][:4], (PRIORITY_CUSTOM, 3, 21, "3 veckor"))
        self.assertIsNone(before[4][0])

    def test_without_computed_columns_only_priority_and_weeks_are_written(self):
        """Below 19.0.1.0.12, priority_days and priority_label are created by
        init_models after this runs."""
        five = self._request_on("5", 5)
        ten = self._request_on("10", 10)
        missing = {"priority_days", "priority_label"}

        with patch.object(
            self.migration,
            "column_exists",
            side_effect=lambda cr, table, column: column not in missing,
        ):
            self.assertEqual(self._remap(), 2)

        self.assertEqual(self._row(five)[:4], ("7", 0, 5, "5 dagar"))
        self.assertEqual(self._row(ten)[:4], (PRIORITY_CUSTOM, 2, 10, "10 dagar"))

    def test_moved_ids_are_logged(self):
        five = self._request_on("5", 5)
        ten = self._request_on("10", 10)

        # The int: Odoo registers its own level under the name "INFO".
        with self.assertLogs(self.migration._logger.name, logging.INFO) as logs:
            self._remap()

        output = "\n".join(logs.output)
        self.assertIn("Moved 1 maintenance request(s) from priority 5 to 7.", output)
        self.assertIn(
            "Moved maintenance request(s) from priority 5 to 7, ids: %d" % five.id,
            output,
        )
        self.assertIn(
            "Moved maintenance request(s) from priority 10 to %s, ids: %d"
            % (PRIORITY_CUSTOM, ten.id),
            output,
        )

    def test_second_run_changes_nothing(self):
        five = self._request_on("5", 5)
        ten = self._request_on("10", 10)
        self.assertEqual(self._remap(), 2)
        after_first = (self._row(five), self._row(ten))

        self.assertEqual(self._remap(), 0)

        self.assertEqual((self._row(five), self._row(ten)), after_first)


@tagged("onecore")
class TestRemovedPriorityPresetsCategoryMigration(TransactionCase):
    """_remap_categories: default_priority_expanded "5" -> "7", "10" -> custom
    with default_priority_weeks 2."""

    def setUp(self):
        super().setUp()
        self.migration = _load_migration()
        Category = self.env["maintenance.request.category"]
        self.cat_5 = Category.create({"name": "Test 5 dagar"})
        self.cat_10 = Category.create({"name": "Test 10 dagar"})
        self.cat_7 = Category.create(
            {"name": "Test 7 dagar", "default_priority_expanded": "7"}
        )
        self.cat_none = Category.create({"name": "Test utan prioritet"})
        self.env.flush_all()
        for category, value in ((self.cat_5, "5"), (self.cat_10, "10")):
            self.env.cr.execute(
                f"UPDATE {CATEGORY_TABLE} SET default_priority_expanded = %s "
                "WHERE id = %s",
                (value, category.id),
            )

    def _row(self, category):
        self.env.cr.execute(
            f"""SELECT default_priority_expanded, default_priority_weeks
                FROM {CATEGORY_TABLE} WHERE id = %s""",
            (category.id,),
        )
        return self.env.cr.fetchone()

    def _remap(self):
        count = self.migration._remap_categories(self.env.cr)
        self.env.invalidate_all()
        return count

    def test_five_and_ten_categories_are_moved(self):
        self.env.cr.execute(
            f"UPDATE {CATEGORY_TABLE} SET default_priority_weeks = 3 WHERE id = %s",
            (self.cat_5.id,),
        )

        self.assertEqual(self._remap(), 2)

        self.assertEqual(self._row(self.cat_5), ("7", 0))
        self.assertEqual(self._row(self.cat_10), (PRIORITY_CUSTOM, 2))

    def test_new_request_in_a_moved_ten_category_gets_two_weeks(self):
        self._remap()

        request = create_maintenance_request(
            self.env,
            maintenance_request_category_id=self.cat_10.id,
            priority_expanded=False,
        )

        self.assertEqual(
            (request.priority_expanded, request.priority_weeks, request.priority_label),
            (PRIORITY_CUSTOM, 2, "2 veckor"),
        )

    def test_seven_and_empty_categories_are_untouched(self):
        before = (self._row(self.cat_7), self._row(self.cat_none))

        self._remap()

        self.assertEqual((self._row(self.cat_7), self._row(self.cat_none)), before)
        self.assertEqual((before[0][0], before[1][0]), ("7", None))

    def test_missing_priority_column_is_skipped(self):
        self.env.cr.execute(
            f"ALTER TABLE {CATEGORY_TABLE} DROP COLUMN default_priority_expanded"
        )

        self.assertEqual(self.migration._remap_categories(self.env.cr), 0)

    def test_missing_weeks_column_is_skipped(self):
        self.env.cr.execute(
            f"ALTER TABLE {CATEGORY_TABLE} DROP COLUMN default_priority_weeks"
        )

        self.assertEqual(self.migration._remap_categories(self.env.cr), 0)
        self.env.cr.execute(
            f"SELECT default_priority_expanded FROM {CATEGORY_TABLE} WHERE id = %s",
            (self.cat_10.id,),
        )
        self.assertEqual(self.env.cr.fetchone()[0], "10")


@tagged("onecore")
class TestRemovedPriorityPresetsDefaultsMigration(TransactionCase):
    """_delete_stored_defaults: ir.default rows on "5" or "10" are deleted."""

    def setUp(self):
        super().setUp()
        self.migration = _load_migration()
        self.user = create_internal_user(self.env)

    def _stored_default(self, model, field_name, value, user_id=None):
        """An ir.default row as it sits in the database before the upgrade:
        the ORM refuses the removed values."""
        field = self.env["ir.model.fields"]._get(model, field_name)
        self.env.cr.execute(
            "INSERT INTO ir_default (field_id, json_value, user_id) "
            "VALUES (%s, %s, %s) RETURNING id",
            (field.id, json.dumps(value), user_id),
        )
        default_id = self.env.cr.fetchone()[0]
        # The registry after an upgrade starts without cached defaults.
        self.env.registry.clear_cache()
        return default_id

    def _existing(self, ids):
        self.env.cr.execute("SELECT id FROM ir_default WHERE id IN %s", (tuple(ids),))
        return {row[0] for row in self.env.cr.fetchall()}

    def test_defaults_on_five_and_ten_are_deleted_and_others_kept(self):
        removed = [
            self._stored_default("maintenance.request", "priority_expanded", "5"),
            self._stored_default(
                "maintenance.request", "priority_expanded", "10", self.user.id
            ),
            self._stored_default(
                "maintenance.request.category", "default_priority_expanded", "10"
            ),
        ]
        kept = [
            self._stored_default(
                "maintenance.request", "priority_expanded", "7", self.user.id
            ),
            self._stored_default(
                "maintenance.request.category", "default_priority_weeks", 5
            ),
        ]

        self.assertEqual(self.migration._delete_stored_defaults(self.env.cr), 3)

        self.assertEqual(self._existing(removed + kept), set(kept))
        self.assertEqual(self.migration._delete_stored_defaults(self.env.cr), 0)

    def test_category_create_works_after_a_ten_default_is_deleted(self):
        self._stored_default(
            "maintenance.request.category", "default_priority_expanded", "10"
        )

        self.migration.migrate(self.env.cr, "19.0.1.0.16")

        category = self.env["maintenance.request.category"].create(
            {"name": "Test efter migrering"}
        )
        self.assertFalse(category.default_priority_expanded)
