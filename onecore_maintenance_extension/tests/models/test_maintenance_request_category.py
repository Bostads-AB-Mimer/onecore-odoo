from odoo.exceptions import ValidationError
from odoo.tests.common import TransactionCase
from odoo.tests import Form, tagged

from ..utils.test_utils import create_internal_user, setup_faker

WEEKS_OUT_OF_RANGE_MESSAGE = "Antal veckor måste vara mellan 1 och 52."


@tagged("onecore")
class TestMaintenanceRequestCategory(TransactionCase):
    def setUp(self):
        super().setUp()
        self.fake = setup_faker()

    def test_maintenance_request_category_default_values(self):
        """Test category default values."""
        category = self.env["maintenance.request.category"].create(
            {"name": self.fake.category_name()}
        )
        self.assertTrue(category.active)
        self.assertEqual(category.color, 0)

    def _create_category(self, **kwargs):
        vals = {"name": self.fake.category_name()}
        vals.update(kwargs)
        return self.env["maintenance.request.category"].create(vals)

    def test_new_category_has_no_default_priority(self):
        category = self._create_category()

        self.assertIs(category.default_priority_expanded, False)
        self.assertEqual(category._default_priority_vals(), {})

    def test_preset_default_priority_vals(self):
        category = self._create_category(default_priority_expanded="7")

        self.assertEqual(
            category._default_priority_vals(),
            {"priority_expanded": "7", "priority_weeks": 0},
        )

    def test_akut_default_priority_counts_as_set(self):
        category = self._create_category(default_priority_expanded="0")

        self.assertEqual(
            category._default_priority_vals(),
            {"priority_expanded": "0", "priority_weeks": 0},
        )

    def test_custom_default_priority_vals(self):
        category = self._create_category(
            default_priority_expanded="custom", default_priority_weeks=3
        )

        self.assertEqual(
            category._default_priority_vals(),
            {"priority_expanded": "custom", "priority_weeks": 3},
        )

    def test_custom_default_priority_with_zero_weeks_is_refused(self):
        with self.assertRaises(ValidationError) as caught:
            self._create_category(
                default_priority_expanded="custom", default_priority_weeks=0
            )

        self.assertEqual(str(caught.exception), WEEKS_OUT_OF_RANGE_MESSAGE)

    def test_custom_default_priority_with_53_weeks_is_refused(self):
        with self.assertRaises(ValidationError) as caught:
            self._create_category(
                default_priority_expanded="custom", default_priority_weeks=53
            )

        self.assertEqual(str(caught.exception), WEEKS_OUT_OF_RANGE_MESSAGE)

    def test_custom_default_priority_accepts_the_week_limits(self):
        lowest = self._create_category(
            default_priority_expanded="custom", default_priority_weeks=1
        )
        highest = self._create_category(
            default_priority_expanded="custom", default_priority_weeks=52
        )

        self.assertEqual(lowest.default_priority_weeks, 1)
        self.assertEqual(highest.default_priority_weeks, 52)

    def test_preset_default_priority_ignores_zero_weeks(self):
        category = self._create_category(
            default_priority_expanded="7", default_priority_weeks=0
        )

        self.assertEqual(category.default_priority_expanded, "7")
        self.assertEqual(category.default_priority_weeks, 0)

    def test_category_form_saves_custom_default_priority(self):
        user = create_internal_user(self.env)
        form = Form(
            self.env(user=user)["maintenance.request.category"],
            view="onecore_maintenance_extension.view_maintenance_request_category_form",
        )
        form.name = "Formkategori"
        form.default_priority_expanded = "custom"
        form.default_priority_weeks = 2

        category = form.save()

        self.assertEqual(category.default_priority_expanded, "custom")
        self.assertEqual(category.default_priority_weeks, 2)
