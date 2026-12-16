"""The kanban_state ball (Normal / Blockerat / Klart) is gone from the
request views: form (desktop and phone), kanban and the mobile view. The
statusbar stays. Arches are read the way the client gets them. A change of
the hidden value leaves no trace in the chatter."""
from lxml import etree
from odoo.tests import tagged
from odoo.tests.common import TransactionCase

from ..utils.test_utils import (
    create_external_contractor_user,
    create_internal_user,
    create_maintenance_request,
)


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


@tagged("onecore")
class TestKanbanStateNotTracked(TransactionCase):
    def setUp(self):
        super().setUp()
        self.internal = create_internal_user(self.env)
        self.stage_tilldelad = self.env.ref("maintenance.stage_1")
        self.stage_paborjad = self.env.ref("maintenance.stage_3")
        request = create_maintenance_request(
            self.env, stage_id=self.stage_tilldelad.id, user_id=self.internal.id
        )
        request.write({"kanban_state": "done"})
        self._flush_tracking()
        # create() returns records with creating_records=True, which skips
        # FieldChangeTracker; clear it so its notes can show up.
        self.request = request.with_user(self.internal).with_context(
            creating_records=False
        )
        self.messages_before = self._messages()

    def _flush_tracking(self):
        # Tracking messages are posted in a precommit hook
        self.env.flush_all()
        self.env.cr.flush()

    def _messages(self):
        self.request.invalidate_recordset(["message_ids"])
        return self.request.sudo().message_ids

    def _new_messages(self):
        return self._messages() - self.messages_before

    def _assert_no_kanban_state_trace(self):
        new = self._new_messages()
        self.assertFalse(
            new.tracking_value_ids.filtered(lambda t: t.field_id.name == "kanban_state")
        )
        # FieldChangeTracker's note names the field label (Kanban State /
        # Kanbanetapp).
        self.assertFalse(new.filtered(lambda m: "Kanban" in str(m.body or "")))

    def test_stage_change_resetting_ball_logs_nothing(self):
        """Stock write() resets kanban_state to normal on a stage change."""
        self.request.write({"stage_id": self.stage_paborjad.id})
        self._flush_tracking()

        self.assertEqual(self.request.kanban_state, "normal")
        self._assert_no_kanban_state_trace()
        # The stage change itself is still logged.
        status_subtype = self.env.ref("maintenance.mt_req_status")
        self.assertTrue(self._new_messages().filtered(lambda m: m.subtype_id == status_subtype))

    def test_direct_write_logs_nothing(self):
        self.request.write({"kanban_state": "blocked"})
        self._flush_tracking()

        self.assertEqual(self.request.kanban_state, "blocked")
        self._assert_no_kanban_state_trace()
