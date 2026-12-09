"""Tests for migrations/19.0.1.0.15 (pre- and post-migration).

The pre-migration renames leftover address/estate columns on
maintenance_request, Odoo creates and computes the columns anew, and the
post-migration copies an old value back where the compute found none. The
test replays that order: pre-migration, init_models() for the model (which
also checks its indexes and flushes the computes), post-migration. DDL is
transactional in PostgreSQL, so the test transaction's rollback restores the
table.
"""

import importlib.util
import os

from odoo.tests import tagged
from odoo.tests.common import TransactionCase
from odoo.tools.sql import column_exists

from ..utils.test_utils import (
    column_collation,
    create_building,
    create_maintenance_request,
    create_legacy_request_without_place,
    create_staircase,
)

TABLE = "maintenance_request"


def _load(name):
    """Load a script of migrations/19.0.1.0.15 by file path: migration
    directories are not valid package names."""
    module_root = os.path.dirname(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    )
    path = os.path.join(module_root, "migrations", "19.0.1.0.15", f"{name}.py")
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@tagged("onecore")
class TestLocationColumnsMigration(TransactionCase):
    def setUp(self):
        super().setUp()
        self.pre = _load("pre-migration")
        self.post = _load("post-migration")
        self.cr = self.env.cr

    def _stale(self, request, address, estate):
        """Write a value straight into the columns, as the 2024 field did."""
        self.env.flush_all()
        self.cr.execute(
            f"UPDATE {TABLE} SET address = %s, estate = %s WHERE id = %s",
            (address, estate, request.id),
        )

    def _upgrade(self):
        """Pre-migration, Odoo recreating and computing the columns, then the
        post-migration."""
        self.env.flush_all()
        self.pre.migrate(self.cr, "19.0.1.0.14")
        self.env.invalidate_all()
        self.env.registry.init_models(
            self.cr,
            ["maintenance.request"],
            {"module": "onecore_maintenance_extension"},
            install=False,
        )
        self.post.migrate(self.cr, "19.0.1.0.14")
        self.env.invalidate_all()

    def _read(self, request):
        self.cr.execute(
            f"SELECT address, estate FROM {TABLE} WHERE id = %s", (request.id,)
        )
        return self.cr.fetchone()

    def test_unlinked_row_keeps_its_old_address(self):
        request = create_maintenance_request(self.env, space_caption="Övrigt")
        self._stale(request, "Gamla gatan 3", "GAMLA 3")

        self._upgrade()

        self.assertEqual(self._read(request), ("Gamla gatan 3", "GAMLA 3"))

    def test_linked_row_gets_the_computed_value_not_the_old_one(self):
        request = create_legacy_request_without_place(self.env, space_caption="Byggnad")
        building = create_building(
            self.env,
            maintenance_request_id=request.id,
            name="Nya gatan 1",
            property_name="NYA 1",
        )
        request.write({"building_id": building.id})
        self._stale(request, "STALE", "STALE")

        self._upgrade()

        self.assertEqual(self._read(request), ("Nya gatan 1", "NYA 1"))

    def test_linked_row_without_an_estate_keeps_none_of_the_old_values(self):
        """An uppgång gives an address but no Fastighet: the old Fastighet is
        not put back next to the computed address."""
        request = create_legacy_request_without_place(self.env, space_caption="Uppgång")
        staircase = create_staircase(
            self.env, maintenance_request_id=request.id, name="SVARVARGATAN 8 B"
        )
        request.write({"staircase_id": staircase.id})
        self._stale(request, "STALE", "STALE")

        self._upgrade()

        self.assertEqual(self._read(request), ("SVARVARGATAN 8 B", None))

    def test_blank_old_address_falls_back_to_the_old_estate(self):
        """As the compute does: Adress ends with the Fastighet."""
        request = create_maintenance_request(self.env, space_caption="Övrigt")
        self._stale(request, "", "GAMLA 5")

        self._upgrade()

        self.assertEqual(self._read(request), ("GAMLA 5", "GAMLA 5"))

    def test_blank_old_value_is_not_restored(self):
        request = create_maintenance_request(self.env, space_caption="Övrigt")
        self._stale(request, "   ", "")

        self._upgrade()

        self.assertEqual(self._read(request), (None, None))

    def test_renamed_columns_are_dropped_and_a_rerun_keeps_the_values(self):
        unlinked = create_maintenance_request(self.env, space_caption="Övrigt")
        self._stale(unlinked, "Gamla gatan 3", "GAMLA 3")
        self._upgrade()
        for column in ("address_pre_2117", "estate_pre_2117"):
            self.assertFalse(column_exists(self.cr, TABLE, column))

        self._upgrade()

        self.assertEqual(self._read(unlinked), ("Gamla gatan 3", "GAMLA 3"))
        for column in ("address_pre_2117", "estate_pre_2117"):
            self.assertFalse(column_exists(self.cr, TABLE, column))

    def test_post_migration_without_renamed_columns_does_nothing(self):
        request = create_maintenance_request(self.env, space_caption="Övrigt")
        self.env.flush_all()

        self.post.migrate(self.cr, "19.0.1.0.14")

        self.assertEqual(self._read(request), (None, None))
        self.assertTrue(column_exists(self.cr, TABLE, "address"))

    def test_upgrade_gives_the_new_address_column_the_swedish_collation(self):
        self._upgrade()

        self.assertEqual(column_collation(self.cr, TABLE, "address"), "sv_natural")

    def test_upgrade_keeps_the_trigram_index_on_the_new_column(self):
        if not self.env.registry.has_trigram:
            self.skipTest("pg_trgm is not installed in this database")
        # An index named for the old column, which the rename would carry
        # along if the pre-migration did not drop it.
        self.env.flush_all()
        self.cr.execute(f'DROP INDEX IF EXISTS "{TABLE}__address_index"')
        self.cr.execute(f'CREATE INDEX "{TABLE}__address_index" ON {TABLE} (address)')
        self._upgrade()
        self.cr.execute(
            "SELECT indexdef FROM pg_indexes WHERE tablename = %s AND indexname = %s",
            (TABLE, f"{TABLE}__address_index"),
        )
        row = self.cr.fetchone()
        self.assertTrue(row)
        self.assertIn("gin_trgm_ops", row[0])
        self.assertIn("(address ", row[0])
