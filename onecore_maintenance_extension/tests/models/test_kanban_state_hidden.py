"""The kanban_state ball (Normal / Blockerat / Klart) is gone from the
request views: form (desktop and phone), kanban and the mobile view. The
statusbar stays. Arches are read the way the client gets them."""
from lxml import etree
from odoo.tests import tagged
from odoo.tests.common import TransactionCase

from ..utils.test_utils import create_external_contractor_user, create_internal_user


@tagged("onecore")
class TestKanbanStateHidden(TransactionCase):
    def setUp(self):
        super().setUp()
        self.internal = create_internal_user(self.env)
        self.contractor = create_external_contractor_user(self.env)

    def _arch(self, user, view_type):
        view = self.env["maintenance.request"].with_user(user).get_view(view_type=view_type)
        return etree.fromstring(view["arch"])

    def _field_names(self, arch):
        return {node.get("name") for node in arch.iter("field")}

    def test_form_has_no_ball_but_keeps_statusbar(self):
        for label, user in (("internal", self.internal), ("contractor", self.contractor)):
            with self.subTest(user=label):
                arch = self._arch(user, "form")
                self.assertNotIn("kanban_state", self._field_names(arch))
                self.assertNotIn("kanban_state", set(arch.xpath("//@widget")))
                self.assertTrue(arch.xpath("//field[@name='stage_id'][@widget='statusbar']"))

    def test_kanban_has_no_progressbar_or_ball(self):
        for label, user in (("internal", self.internal), ("contractor", self.contractor)):
            with self.subTest(user=label):
                arch = self._arch(user, "kanban")
                self.assertNotIn("kanban_state", self._field_names(arch))
                self.assertEqual(arch.xpath("//progressbar"), [])

    def test_mobile_view_lacks_ball(self):
        arch = self._arch(self.internal, "mobile")
        self.assertNotIn("kanban_state", self._field_names(arch))
        self.assertIn("stage_id", self._field_names(arch))
