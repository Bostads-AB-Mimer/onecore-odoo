"""Tests for migrations/19.0.1.0.15/pre-migration.py.

The script drops leftover address/estate columns on maintenance_request, so
Odoo creates them again and computes them for every existing ärende. DDL is
transactional in PostgreSQL, so the test transaction's rollback restores the
columns.
"""

import importlib.util
import os

from odoo.tests import tagged
from odoo.tests.common import TransactionCase
from odoo.tools.sql import column_exists


def _load_migration():
    """Load the pre-migration by file path: migration directories are not
    valid package names."""
    module_root = os.path.dirname(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    )
    path = os.path.join(module_root, "migrations", "19.0.1.0.15", "pre-migration.py")
    spec = importlib.util.spec_from_file_location("location_columns", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@tagged("onecore")
class TestLocationColumnsMigration(TransactionCase):
    def test_drops_existing_columns_and_can_run_again(self):
        migration = _load_migration()
        cr = self.env.cr
        self.assertTrue(column_exists(cr, "maintenance_request", "address"))
        self.assertTrue(column_exists(cr, "maintenance_request", "estate"))

        migration.migrate(cr, "19.0.1.0.14")

        self.assertFalse(column_exists(cr, "maintenance_request", "address"))
        self.assertFalse(column_exists(cr, "maintenance_request", "estate"))

        # A second run finds nothing to drop and does not fail.
        migration.migrate(cr, "19.0.1.0.14")
        self.assertFalse(column_exists(cr, "maintenance_request", "address"))
