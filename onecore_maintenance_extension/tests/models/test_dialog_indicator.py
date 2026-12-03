"""Tests for the bidirectional log-note dialog indicator (orange chip)."""
from datetime import datetime, timedelta
from unittest.mock import patch

from odoo import fields
from odoo.addons.mail.tools.discuss import Store
from odoo.exceptions import AccessError
from odoo.tests.common import TransactionCase
from odoo.tests import tagged

from ..utils.test_utils import (
    create_internal_user,
    create_external_contractor_user,
    create_maintenance_request,
    create_maintenance_team,
    create_test_user,
)


@tagged("onecore")
class TestDialogIndicator(TransactionCase):
    def setUp(self):
        super().setUp()
        self.internal_user = create_internal_user(self.env)
        self.external_user = create_external_contractor_user(self.env)
        self.team = create_maintenance_team(
            self.env, member_ids=[(4, self.external_user.id)]
        )
        self.request = create_maintenance_request(
            self.env, maintenance_team_id=self.team.id
        )

    def _post_log_note(self, user, body="hej", inform=True):
        return self.request.with_user(user).message_post(
            body=body,
            message_type="comment",
            subtype_xmlid="mail.mt_note",
            informs_opposite_party=inform,
        )

    def _refresh(self, user):
        record = self.request.with_user(user)
        record.invalidate_recordset(
            [
                "has_unread_supplier_dialog",
                "has_unread_internal_dialog",
            ]
        )
        return record

    def test_internal_user_sees_supplier_log_note(self):
        self._post_log_note(self.external_user)
        record = self._refresh(self.internal_user)
        self.assertTrue(record.has_unread_supplier_dialog)
        self.assertFalse(record.has_unread_internal_dialog)

    def test_external_user_sees_internal_log_note(self):
        self._post_log_note(self.internal_user)
        record = self._refresh(self.external_user)
        self.assertTrue(record.has_unread_internal_dialog)
        self.assertFalse(record.has_unread_supplier_dialog)

    def test_internal_user_does_not_see_own_log_note(self):
        self._post_log_note(self.internal_user)
        record = self._refresh(self.internal_user)
        self.assertFalse(record.has_unread_supplier_dialog)

    def test_external_user_does_not_see_own_log_note(self):
        self._post_log_note(self.external_user)
        record = self._refresh(self.external_user)
        self.assertFalse(record.has_unread_internal_dialog)

    def test_unflagged_note_does_not_trigger_chip(self):
        # A log note posted without "inform the opposite party" must never
        # surface the indicator, even to the opposite side.
        self._post_log_note(self.external_user, inform=False)
        record = self._refresh(self.internal_user)
        self.assertFalse(record.has_unread_supplier_dialog)
        self.assertFalse(record.has_unread_internal_dialog)

    def test_inform_flag_is_an_allowed_message_param(self):
        # The chatter composer sends informs_opposite_party through
        # /mail/message/post, which only forwards keys in
        # _get_allowed_message_params(). Lock that wiring here.
        self.assertIn(
            "informs_opposite_party",
            self.request._get_allowed_message_params(),
        )

    def test_acknowledge_clears_supplier_dialog_for_internal(self):
        self._post_log_note(self.external_user)
        record = self._refresh(self.internal_user)
        self.assertTrue(record.has_unread_supplier_dialog)

        record.action_acknowledge_dialog()
        record = self._refresh(self.internal_user)
        self.assertFalse(record.has_unread_supplier_dialog)
        self.assertTrue(self.request.supplier_dialog_ack_at)

    def test_acknowledge_clears_internal_dialog_for_external(self):
        self._post_log_note(self.internal_user)
        record = self._refresh(self.external_user)
        self.assertTrue(record.has_unread_internal_dialog)

        record.action_acknowledge_dialog()
        record = self._refresh(self.external_user)
        self.assertFalse(record.has_unread_internal_dialog)
        self.assertTrue(self.request.internal_dialog_ack_at)

    def test_new_log_note_after_acknowledge_reappears(self):
        self._post_log_note(self.external_user)
        self._refresh(self.internal_user).action_acknowledge_dialog()
        self.assertFalse(
            self._refresh(self.internal_user).has_unread_supplier_dialog
        )

        new_note = self._post_log_note(self.external_user)
        # fields.Datetime.now() has second resolution, so a note posted in the
        # same second as the acknowledgement would be treated as read. Stamp it
        # one second later so the test does not depend on execution speed.
        later = self.request.supplier_dialog_ack_at + timedelta(seconds=1)
        new_note.sudo().write({"date": later})
        record = self._refresh(self.internal_user)
        self.assertTrue(record.has_unread_supplier_dialog)

    def test_tracking_notification_does_not_trigger_chip(self):
        # Status / field tracking produces message_type='notification', not
        # 'comment', so it must never trigger the chip. Ensure a stage exists so
        # the tracked write actually happens and the assertion is meaningful.
        stage = self.env["maintenance.stage"].search([], limit=1)
        if not stage:
            stage = self.env["maintenance.stage"].create({"name": "Test stage"})
        self.request.with_user(self.external_user).write({"stage_id": stage.id})
        record = self._refresh(self.internal_user)
        self.assertFalse(record.has_unread_supplier_dialog)

    def test_send_message_subtype_does_not_trigger_chip(self):
        # 'Send message' uses mt_comment, not mt_note — only log notes count.
        self.request.with_user(self.external_user).message_post(
            body="public message",
            message_type="comment",
            subtype_xmlid="mail.mt_comment",
        )
        record = self._refresh(self.internal_user)
        self.assertFalse(record.has_unread_supplier_dialog)

    def test_acknowledge_invalidates_indicator_without_manual_refresh(self):
        # The action must invalidate the non-stored compute so the button's
        # invisible attribute re-evaluates immediately in the UI.
        self._post_log_note(self.external_user)
        record = self.request.with_user(self.internal_user)
        self.assertTrue(record.has_unread_supplier_dialog)

        record.action_acknowledge_dialog()
        # No manual invalidate_recordset between action and read.
        self.assertFalse(record.has_unread_supplier_dialog)


@tagged("onecore")
class TestMailMessageDialogUnread(TransactionCase):
    """Tests the orange-background flag exposed on mail.message."""

    def setUp(self):
        super().setUp()
        self.internal_user = create_internal_user(self.env)
        self.external_user = create_external_contractor_user(self.env)
        self.team = create_maintenance_team(
            self.env, member_ids=[(4, self.external_user.id)]
        )
        self.request = create_maintenance_request(
            self.env, maintenance_team_id=self.team.id
        )

    def _post_log_note(self, user, body="hej", inform=True):
        return self.request.with_user(user).message_post(
            body=body,
            message_type="comment",
            subtype_xmlid="mail.mt_note",
            informs_opposite_party=inform,
        )

    def test_internal_user_flags_supplier_log_note(self):
        msg = self._post_log_note(self.external_user)
        msg.invalidate_recordset(["is_dialog_unread_for_side"])
        self.assertTrue(msg.with_user(self.internal_user).is_dialog_unread_for_side)

    def test_external_user_flags_internal_log_note(self):
        msg = self._post_log_note(self.internal_user)
        msg.invalidate_recordset(["is_dialog_unread_for_side"])
        self.assertTrue(msg.with_user(self.external_user).is_dialog_unread_for_side)

    def test_own_log_note_is_not_flagged(self):
        msg = self._post_log_note(self.internal_user)
        msg.invalidate_recordset(["is_dialog_unread_for_side"])
        self.assertFalse(msg.with_user(self.internal_user).is_dialog_unread_for_side)

    def test_unflagged_note_is_not_flagged(self):
        msg = self._post_log_note(self.external_user, inform=False)
        msg.invalidate_recordset(["is_dialog_unread_for_side"])
        self.assertFalse(msg.with_user(self.internal_user).is_dialog_unread_for_side)

    def test_acknowledge_clears_flag(self):
        msg = self._post_log_note(self.external_user)
        msg.invalidate_recordset(["is_dialog_unread_for_side"])
        self.assertTrue(msg.with_user(self.internal_user).is_dialog_unread_for_side)

        self.request.with_user(self.internal_user).action_acknowledge_dialog()
        self.assertFalse(msg.with_user(self.internal_user).is_dialog_unread_for_side)

    def test_send_message_subtype_is_not_flagged(self):
        msg = self.request.with_user(self.external_user).message_post(
            body="public",
            message_type="comment",
            subtype_xmlid="mail.mt_comment",
        )
        msg.invalidate_recordset(["is_dialog_unread_for_side"])
        self.assertFalse(msg.with_user(self.internal_user).is_dialog_unread_for_side)

    def test_note_by_a_since_archived_contractor_stays_flagged(self):
        msg = self._post_log_note(self.external_user)
        self.external_user.active = False
        msg.invalidate_recordset(["is_dialog_unread_for_side"])

        unread_ids = (
            self.env["maintenance.request"]
            .with_user(self.internal_user)
            ._dialog_unread_message_ids(msg.with_user(self.internal_user))
        )

        self.assertEqual(unread_ids, {msg.id})
        self.assertTrue(msg.with_user(self.internal_user).is_dialog_unread_for_side)

    def test_store_exposes_dialog_unread_flag(self):
        # Locks the server -> client wiring: _to_store_defaults must serialize
        # is_dialog_unread_for_side so the OWL Message component can toggle the
        # orange-background CSS class. The compute is covered above; this guards
        # the serialization hook, which no other test exercises.
        msg = self._post_log_note(self.external_user)
        msg.invalidate_recordset(["is_dialog_unread_for_side"])
        result = Store().add(msg.with_user(self.internal_user)).get_result()
        serialized = [
            m for m in result.get("mail.message", []) if m.get("id") == msg.id
        ]
        self.assertTrue(serialized, "the message must be present in the store payload")
        self.assertIn("is_dialog_unread_for_side", serialized[0])
        self.assertTrue(serialized[0]["is_dialog_unread_for_side"])


class SupplierMessageCase(TransactionCase):
    """A contractor in the request's team, and a Mimer handler."""

    def setUp(self):
        super().setUp()
        self.internal_user = create_internal_user(self.env)
        self.external_user = create_external_contractor_user(self.env)
        self.team = create_maintenance_team(
            self.env, member_ids=[(4, self.external_user.id)]
        )
        self.request = create_maintenance_request(
            self.env, maintenance_team_id=self.team.id
        )

    def _post_note(self, user, request=None, inform=True, subtype="mail.mt_note", **kwargs):
        request = request or self.request
        return request.with_user(user).message_post(
            body="hej",
            message_type="comment",
            subtype_xmlid=subtype,
            informs_opposite_party=inform,
            **kwargs,
        )


@tagged("onecore")
class TestSupplierMessageUnread(SupplierMessageCase):
    """The stored stamp and flag a contractor's flagged note sets for Mimer."""

    def _refresh(self, user):
        record = self.request.with_user(user)
        record.invalidate_recordset()
        return record

    def _post_note_at(self, server_time, **kwargs):
        """Post a contractor note while the server clock reads server_time."""
        with patch.object(fields.Datetime, "now", return_value=server_time):
            return self._post_note(self.external_user, **kwargs)

    def test_flagged_contractor_note_stamps_and_flags(self):
        before = fields.Datetime.now()
        self._post_note(self.external_user)
        after = fields.Datetime.now()

        record = self._refresh(self.internal_user)
        self.assertGreaterEqual(record.last_supplier_message_at, before)
        self.assertLessEqual(record.last_supplier_message_at, after)
        self.assertTrue(record.supplier_message_unread)

    def test_unflagged_contractor_note_does_not_flag(self):
        self._post_note(self.external_user, inform=False)
        record = self._refresh(self.internal_user)
        self.assertFalse(record.last_supplier_message_at)
        self.assertFalse(record.supplier_message_unread)

    def test_internal_note_does_not_flag(self):
        self._post_note(self.internal_user)
        record = self._refresh(self.internal_user)
        self.assertFalse(record.last_supplier_message_at)
        self.assertFalse(record.supplier_message_unread)

    def test_contractor_send_message_does_not_flag(self):
        self._post_note(self.external_user, subtype="mail.mt_comment")
        record = self._refresh(self.internal_user)
        self.assertFalse(record.last_supplier_message_at)
        self.assertFalse(record.supplier_message_unread)

    def test_contractor_on_followed_request_of_another_team_can_post(self):
        """The contractor reads the request through following it, not through
        its team, so it may not write it: the stamp must not need that."""
        other_team = create_maintenance_team(self.env)
        followed = create_maintenance_request(
            self.env, maintenance_team_id=other_team.id
        )
        followed.message_subscribe(partner_ids=self.external_user.partner_id.ids)

        self._post_note(self.external_user, request=followed)

        followed.invalidate_recordset()
        self.assertTrue(followed.last_supplier_message_at)
        self.assertTrue(followed.supplier_message_unread)

    def test_internal_ack_clears_flag_and_chip(self):
        self._post_note(self.external_user)
        self._refresh(self.internal_user).action_acknowledge_dialog()
        record = self._refresh(self.internal_user)
        self.assertFalse(record.supplier_message_unread)
        self.assertFalse(record.has_unread_supplier_dialog)

    def test_contractor_ack_keeps_the_flag(self):
        self._post_note(self.external_user)
        self._refresh(self.external_user).action_acknowledge_dialog()
        record = self._refresh(self.internal_user)
        self.assertTrue(record.supplier_message_unread)
        self.assertTrue(record.has_unread_supplier_dialog)

    def test_later_note_flags_again(self):
        self._post_note(self.external_user)
        self._refresh(self.internal_user).action_acknowledge_dialog()
        acked_at = self.request.supplier_dialog_ack_at

        self._post_note(self.external_user)

        record = self._refresh(self.internal_user)
        self.assertGreater(record.last_supplier_message_at, acked_at)
        self.assertTrue(record.supplier_message_unread)
        self.assertTrue(record.has_unread_supplier_dialog)

    def test_note_backdated_before_the_ack_still_flags(self):
        """The poster picks the note's date; the stamp must not follow it."""
        self._post_note(self.external_user)
        self._refresh(self.internal_user).action_acknowledge_dialog()
        acked_at = self.request.supplier_dialog_ack_at

        self._post_note(self.external_user, date=acked_at - timedelta(days=1))

        record = self._refresh(self.internal_user)
        self.assertGreater(record.last_supplier_message_at, acked_at)
        self.assertTrue(record.supplier_message_unread)
        self.assertTrue(record.has_unread_supplier_dialog)

    def test_future_dated_note_is_stamped_no_later_than_now(self):
        before = fields.Datetime.now()
        self._post_note(self.external_user, date="2999-01-01 00:00:00")
        after = fields.Datetime.now()

        record = self._refresh(self.internal_user)
        self.assertTrue(record.supplier_message_unread)
        self.assertGreaterEqual(record.last_supplier_message_at, before)
        self.assertLessEqual(record.last_supplier_message_at, after)

        record.action_acknowledge_dialog()
        self.assertFalse(self._refresh(self.internal_user).supplier_message_unread)

    def test_note_in_the_same_second_as_the_ack_flags(self):
        acked_at = datetime(2026, 10, 1, 8, 0, 0)
        self._post_note_at(acked_at - timedelta(hours=2))
        self.request.supplier_dialog_ack_at = acked_at

        self._post_note_at(acked_at)

        record = self._refresh(self.internal_user)
        self.assertEqual(
            record.last_supplier_message_at, acked_at + timedelta(seconds=1)
        )
        self.assertTrue(record.supplier_message_unread)

    def test_clock_moving_back_does_not_move_the_stamp_back(self):
        first_at = datetime(2026, 10, 1, 8, 0, 0)
        self._post_note_at(first_at)

        self._post_note_at(first_at - timedelta(days=1))

        record = self._refresh(self.internal_user)
        self.assertEqual(record.last_supplier_message_at, first_at)

    def test_deleted_note_keeps_chip_and_flag_until_acked(self):
        note = self._post_note(self.external_user)
        note.sudo().unlink()

        record = self._refresh(self.internal_user)
        self.assertTrue(record.supplier_message_unread)
        self.assertTrue(record.has_unread_supplier_dialog)

        record.action_acknowledge_dialog()
        record = self._refresh(self.internal_user)
        self.assertFalse(record.supplier_message_unread)
        self.assertFalse(record.has_unread_supplier_dialog)

    def test_stamp_logs_no_field_change_note(self):
        # create() leaves creating_records on the recordset, which makes
        # write() skip FieldChangeTracker; clear it so the tracker runs.
        request = self.request.with_context(creating_records=False)
        before = set(request.message_ids.ids)

        note = self._post_note(self.external_user, request=request)

        request.invalidate_recordset()
        self.assertTrue(request.last_supplier_message_at)
        self.assertEqual(
            request.message_ids.filtered(lambda m: m.id not in before),
            note,
        )


@tagged("onecore")
class TestSupplierStampClientValues(SupplierMessageCase):
    """Only the server sets the supplier stamps: create() and write() ignore
    values for them from anyone but the superuser."""

    NOTE_DATE = datetime(2026, 10, 1, 8, 0, 0)
    FORGED = {
        "last_supplier_message_at": "2026-09-01 08:00:00",
        "supplier_message_unread": False,
        "supplier_dialog_ack_at": "2026-11-01 08:00:00",
    }
    FORGED_ON_CREATE = {
        "last_supplier_message_at": "2026-10-01 08:00:00",
        "supplier_message_unread": True,
        "supplier_dialog_ack_at": "2026-09-01 08:00:00",
    }

    def _stamps(self, request):
        request.invalidate_recordset()
        request = request.sudo()
        return (
            request.last_supplier_message_at,
            request.supplier_message_unread,
            request.supplier_dialog_ack_at,
        )

    def _write_forged_values(self, user):
        # The stamp is the server's time at posting; pin it to compare below.
        with patch.object(fields.Datetime, "now", return_value=self.NOTE_DATE):
            self._post_note(self.external_user)
        record = self.env["maintenance.request"].with_user(user).browse(self.request.id)

        record.write(dict(self.FORGED, name="Renamed by client"))

        self.assertEqual(self._stamps(self.request), (self.NOTE_DATE, True, False))
        self.assertEqual(self.request.name, "Renamed by client")

    def test_contractor_write_cannot_set_the_stamps(self):
        self._write_forged_values(self.external_user)

    def test_internal_write_cannot_set_the_stamps(self):
        self._write_forged_values(self.internal_user)

    def test_internal_create_cannot_set_the_stamps(self):
        request = create_maintenance_request(
            self.env(user=self.internal_user),
            maintenance_team_id=self.team.id,
            name="Created by client",
            **self.FORGED_ON_CREATE,
        )

        self.assertEqual(self._stamps(request), (False, False, False))
        self.assertEqual(request.name, "Created by client")

    def test_internal_create_ignores_default_context_for_the_stamps(self):
        defaults = {
            f"default_{name}": value for name, value in self.FORGED_ON_CREATE.items()
        }
        env = self.env(
            user=self.internal_user, context=dict(self.env.context, **defaults)
        )

        request = create_maintenance_request(env, maintenance_team_id=self.team.id)

        self.assertEqual(self._stamps(request), (False, False, False))

    def _assert_cannot_acknowledge(self, user, request):
        with self.assertRaises(AccessError):
            request.with_user(user).action_acknowledge_dialog()
        request.invalidate_recordset()
        self.assertFalse(request.supplier_dialog_ack_at)
        self.assertFalse(request.internal_dialog_ack_at)

    def test_user_without_write_access_cannot_acknowledge_for_mimer(self):
        outsider = create_test_user(self.env)
        self._post_note(self.external_user)
        self.assertFalse(self.request.with_user(outsider).has_access("write"))

        self._assert_cannot_acknowledge(outsider, self.request)
        self.assertTrue(self.request.supplier_message_unread)


@tagged("onecore")
class TestSupplierMessageOrdering(SupplierMessageCase):
    """Mimer's list puts an unread supplier message right after customer
    messages; a contractor's list does not move for their own notes."""

    def setUp(self):
        super().setUp()
        self.other = create_maintenance_request(
            self.env, maintenance_team_id=self.team.id
        )
        self.customer = create_maintenance_request(
            self.env, maintenance_team_id=self.team.id
        )
        # Plain date order: other (today), request, customer (oldest).
        today = fields.Date.context_today(self.request)
        self.other.request_date = today
        self.request.request_date = today - timedelta(days=1)
        self.customer.request_date = today - timedelta(days=2)
        self.customer.sudo().write({"last_customer_message_at": "2026-09-30 08:00:00"})
        self.request_ids = [self.customer.id, self.request.id, self.other.id]
        self.promoted = [self.customer.id, self.request.id, self.other.id]
        self.date_order = [self.customer.id, self.other.id, self.request.id]

    def _searched(self, user, order=None):
        return (
            self.env["maintenance.request"]
            .with_user(user)
            .search([("id", "in", self.request_ids)], order=order)
            .ids
        )

    def _web_searched(self, user):
        result = (
            self.env["maintenance.request"]
            .with_user(user)
            .web_search_read([("id", "in", self.request_ids)], {"id": {}})
        )
        return [row["id"] for row in result["records"]]

    def _grouped(self, user):
        """The kanban's grouped load: groups by stage, unfolded, records read
        in the order web_read_group rebuilds from _order."""
        result = (
            self.env["maintenance.request"]
            .with_user(user)
            .web_read_group(
                [("id", "in", self.request_ids)],
                ["stage_id"],
                auto_unfold=True,
                unfold_read_specification={"id": {}},
            )
        )
        for group in result["groups"]:
            ids = [row["id"] for row in group.get("__records", [])]
            if self.request.id in ids:
                return ids
        self.fail("the request's stage group was not unfolded")

    def test_internal_user_sees_it_after_customer_messages(self):
        self._post_note(self.external_user)
        self.assertEqual(self._searched(self.internal_user), self.promoted)

    def test_ack_drops_it_back_to_date_order(self):
        self._post_note(self.external_user)
        self.assertEqual(self._searched(self.internal_user), self.promoted)

        self.request.with_user(self.internal_user).action_acknowledge_dialog()

        self.assertEqual(self._searched(self.internal_user), self.date_order)

    def test_note_backdated_before_the_ack_is_promoted_again(self):
        self._post_note(self.external_user)
        self.request.with_user(self.internal_user).action_acknowledge_dialog()
        self.assertEqual(self._searched(self.internal_user), self.date_order)
        backdated = self.request.supplier_dialog_ack_at - timedelta(days=1)

        self._post_note(self.external_user, date=backdated)

        self.assertEqual(self._searched(self.internal_user), self.promoted)

    def test_internal_grouped_view_promotes_it(self):
        self._post_note(self.external_user)
        self.assertEqual(self._grouped(self.internal_user), self.promoted)

    def test_contractor_web_search_read_is_not_promoted(self):
        self._post_note(self.external_user)
        self.assertEqual(self._web_searched(self.internal_user), self.promoted)
        self.assertEqual(self._web_searched(self.external_user), self.date_order)

    def test_contractor_grouped_view_is_not_promoted(self):
        self._post_note(self.external_user)
        self.assertEqual(self._grouped(self.internal_user), self.promoted)
        self.assertEqual(self._grouped(self.external_user), self.date_order)

    def test_contractor_sorting_by_the_field_alone_falls_back_to_default(self):
        self._post_note(self.external_user)
        self.assertEqual(
            self._searched(self.external_user, order="supplier_message_unread desc"),
            self.date_order,
        )

    def test_customer_messages_still_sort_first_for_contractors(self):
        self._post_note(self.external_user)
        self.request.invalidate_recordset()
        self.assertTrue(self.request.supplier_message_unread)
        self.assertEqual(self._searched(self.external_user), self.date_order)
