"""The "Menyanpassning" (action_id) dropdown on the admin user form offers
only the five start pages that work: Ärenden, Resursgrupper, Mitt distrikt,
Mitt område and Översikt."""
from lxml import etree

from odoo.tests import tagged
from odoo.tests.common import TransactionCase
from odoo.tools.safe_eval import safe_eval


@tagged("onecore", "post_install", "-at_install")
class TestHomeActionView(TransactionCase):
    def setUp(self):
        super().setUp()
        self.start_pages = (
            self.env.ref("maintenance.hr_equipment_request_action")
            | self.env.ref("maintenance.maintenance_dashboard_action")
            | self.env.ref("onecore_maintenance_extension.action_my_district_requests")
            | self.env.ref("onecore_maintenance_extension.action_my_kvv_area_requests")
        )

    def _expected_ids(self):
        # A client action, so its id is added to the window actions' ids.
        overview = self.env.ref("onecore_maintenance_extension.action_area_overview")
        return sorted(self.start_pages.ids + [overview.id])

    def _action_id_domain(self):
        arch = self.env["res.users"].get_view(
            self.env.ref("base.view_users_form").id, "form"
        )["arch"]
        fields = etree.fromstring(arch).xpath("//field[@name='action_id']")
        self.assertEqual(len(fields), 1, "Menyanpassning is on the user form once")
        domain = fields[0].get("domain")
        self.assertTrue(domain, "Menyanpassning has no domain")
        return safe_eval(domain)

    def test_dropdown_domain_holds_exactly_the_five_start_pages(self):
        domain = self._action_id_domain()

        self.assertEqual(len(domain), 1)
        field, operator, ids = domain[0]
        self.assertEqual((field, operator), ("id", "in"))
        self.assertEqual(sorted(ids), self._expected_ids())

    def test_dropdown_lists_only_the_five_start_pages(self):
        domain = self._action_id_domain()

        found = self.env["ir.actions.actions"].name_search("", domain, limit=None)

        self.assertEqual(
            sorted(action_id for action_id, _name in found),
            self._expected_ids(),
        )
