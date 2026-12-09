"""Adress sorts in Swedish, number-aware order.

``maintenance_request.address`` carries an ICU collation that the model's
``init()`` sets on every install and upgrade. DDL is transactional in
PostgreSQL, so the test transaction's rollback restores the column.
"""
from odoo.tests import tagged
from odoo.tests.common import TransactionCase

from ..utils.test_utils import (
    column_collation,
    create_internal_user,
    create_maintenance_request,
    create_rental_property_option,
    create_staircase_option,
)

TABLE = "maintenance_request"


@tagged("onecore")
class TestAddressCollation(TransactionCase):
    def setUp(self):
        super().setUp()
        self.user = create_internal_user(self.env)
        self.user_env = self.env(user=self.user)

    def _collation(self):
        return column_collation(self.env.cr, TABLE, "address")

    def _flat(self, address):
        return create_maintenance_request(
            self.user_env,
            space_caption="Lägenhet",
            rental_property_option_id=create_rental_property_option(
                self.user_env, address=address
            ).id,
        )

    def _staircase(self, name):
        return create_maintenance_request(
            self.user_env,
            space_caption="Uppgång",
            staircase_option_id=create_staircase_option(self.user_env, name=name).id,
        )

    def _svarvargatan(self):
        """Return the requests on 8 A, 10 and 12, created out of order."""
        ten = self._flat("Svarvargatan 10")
        twelve = self._staircase("SVARVARGATAN 12")
        eight = self._flat("Svarvargatan 8 A")
        return eight, ten, twelve

    def _sorted_addresses(self, requests, order):
        found = self.user_env["maintenance.request"].search(
            [("id", "in", [r.id for r in requests])], order=order
        )
        return found.mapped("address")

    def _upgrade_model(self):
        """Run the schema step ``-u`` runs for the model."""
        self.env.registry.init_models(
            self.env.cr,
            ["maintenance.request"],
            {"module": "onecore_maintenance_extension"},
            install=False,
        )

    def _reset_collation(self):
        self.env.cr.execute(
            f'ALTER TABLE {TABLE} ALTER COLUMN address TYPE varchar COLLATE "default"'
        )

    def test_installed_module_has_the_swedish_collation_on_address(self):
        self.assertEqual(self._collation(), "sv_natural")

    def test_sort_ascending_orders_numbers_by_value_whatever_the_case(self):
        requests = self._svarvargatan()

        self.assertEqual(
            self._sorted_addresses(requests, "address"),
            ["Svarvargatan 8 A", "Svarvargatan 10", "SVARVARGATAN 12"],
        )

    def test_sort_descending_orders_numbers_by_value_whatever_the_case(self):
        requests = self._svarvargatan()

        self.assertEqual(
            self._sorted_addresses(requests, "address desc"),
            ["SVARVARGATAN 12", "Svarvargatan 10", "Svarvargatan 8 A"],
        )

    def test_sort_puts_the_swedish_letters_after_z(self):
        requests = [
            self._flat(address)
            for address in ("Zetagatan 1", "Östra vägen 2", "Ängen 4", "Åsgatan 1")
        ]

        self.assertEqual(
            self._sorted_addresses(requests, "address"),
            ["Zetagatan 1", "Åsgatan 1", "Ängen 4", "Östra vägen 2"],
        )

    def test_search_ignores_case_on_the_collated_column(self):
        eight, ten, twelve = self._svarvargatan()

        found = self.user_env["maintenance.request"].search(
            [("address", "ilike", "svarvargatan")]
        )

        self.assertEqual(self._collation(), "sv_natural")
        self.assertEqual(found, eight | ten | twelve)

    def test_upgrade_keeps_the_collation(self):
        self.env.flush_all()

        self._upgrade_model()

        self.assertEqual(self._collation(), "sv_natural")

    def test_upgrade_puts_a_lost_collation_back(self):
        self.env.flush_all()
        self._reset_collation()

        self._upgrade_model()

        self.assertEqual(self._collation(), "sv_natural")

    def test_a_refused_collation_change_does_not_fail_the_upgrade(self):
        """PostgreSQL refuses to alter a column that a view reads."""
        self.env.flush_all()
        self._reset_collation()
        self.env.cr.execute(
            f"CREATE VIEW test_address_view AS SELECT address FROM {TABLE}"
        )

        with self.assertLogs(
            "odoo.addons.onecore_maintenance_extension.models.utils.sql_collation",
            level="WARNING",
        ):
            self._upgrade_model()

        self.assertEqual(self._collation(), "default")

    def test_ensure_column_collation_can_run_twice(self):
        from ...models.utils.sql_collation import ensure_column_collation

        self.env.flush_all()
        self._reset_collation()
        args = (self.env.cr, TABLE, "address", "sv_natural", "sv-u-kn-true")

        first = ensure_column_collation(*args)
        second = ensure_column_collation(*args)

        self.assertIs(first, True)
        self.assertIs(second, True)
        self.assertEqual(self._collation(), "sv_natural")
