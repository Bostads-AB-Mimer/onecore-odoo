"""maintenance.request.locate_unread_signal_message finds the log message behind
an unread Huvudnyckeländring or Ny kund signal, for the chatter's Visa button.

A message's create_date is the start of the transaction that made it. A test
runs in one transaction, so create_date and date are set with SQL to stand in
for separate requests.
"""

from datetime import datetime, timedelta

from odoo.exceptions import AccessError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase

from .utils.test_utils import (
    create_external_contractor_user,
    create_internal_user,
    create_maintenance_request,
    create_maintenance_team,
    create_tenant,
)

T0 = datetime(2026, 1, 1, 10, 0, 0)
T1 = datetime(2026, 1, 1, 10, 5, 0)
T2 = datetime(2026, 1, 1, 10, 10, 0)
T3 = datetime(2026, 1, 1, 10, 15, 0)
SECOND = timedelta(seconds=1)


@tagged("onecore")
class TestSignalMessage(TransactionCase):
    def setUp(self):
        super().setUp()
        self.user = create_internal_user(self.env)
        self.contractor = create_external_contractor_user(self.env)
        self.team = create_maintenance_team(
            self.env, member_ids=[(4, self.contractor.id)]
        )
        # create() hands back records in its creating_records context, which
        # turns off change notes; a user's later write runs without it.
        self.request = create_maintenance_request(
            self.env, maintenance_team_id=self.team.id, master_key=False
        ).with_context({})

    # Fixtures

    def _sql(self, table, record_id, **values):
        self.env.flush_all()
        columns = ", ".join(f"{column} = %s" for column in values)
        self.env.cr.execute(
            f"UPDATE {table} SET {columns} WHERE id = %s",
            (*values.values(), record_id),
        )
        self.env.invalidate_all()

    def _notifications(self):
        return self.env["mail.message"].search(
            [
                ("model", "=", "maintenance.request"),
                ("res_id", "=", self.request.id),
                ("message_type", "=", "notification"),
            ],
            order="id",
        )

    def _backdate_all(self, when=T0):
        """Everything logged so far belongs to an earlier request."""
        for message in self._notifications():
            self._sql("mail_message", message.id, create_date=when, date=when)

    def _note(self, body, create_date, date=None):
        message = self.request.message_post(
            body=body, message_type="notification", subtype_xmlid="mail.mt_note"
        )
        self._sql(
            "mail_message",
            message.id,
            create_date=create_date,
            date=date or create_date,
        )
        return message

    def _change_master_key(
        self, create_date=T1, date=T1 + SECOND, changed_at=T1 + SECOND
    ):
        """Huvudnyckel changed by a user at T1; by default the change note is
        dated a second later, after the stamp. Returns the change note."""
        self._backdate_all()
        before = self._notifications()
        self.request.with_user(self.user).write({"master_key": True})
        change_notes = self._notifications() - before
        self.assertTrue(change_notes, "writing master_key posted no change note")
        for message in change_notes:
            self._sql(
                "mail_message", message.id, create_date=create_date, date=date
            )
        self._sql(
            "maintenance_request",
            self.request.id,
            master_key_changed_at=changed_at,
            master_key_ack_at=None,
        )
        return change_notes[0]

    def _attach_tenant(self, when):
        """A tenant attached at ``when`` with its attach note. Returns the
        note. A change note the write itself posts keeps today's create_date,
        so it matches neither signal."""
        tenant = create_tenant(self.env, maintenance_request_id=self.request.id)
        self.request.write({"tenant_id": tenant.id, "recently_added_tenant": True})
        self._sql("maintenance_tenant", tenant.id, create_date=when)
        return self._note(f"Hyresgäst: – → {tenant.name}", when)

    def _locate(self, user=None):
        return self.request.with_user(user or self.user).locate_unread_signal_message()

    # Cases

    def test_master_key_change_note(self):
        change_note = self._change_master_key()
        self._note("Senare", T2)
        self.assertTrue(self.request.has_unread_master_key_change)
        self.assertEqual(self._locate(), change_note.id)

    def test_master_key_change_note_within_the_stamped_second(self):
        """The save starts and stamps within one second: create_date keeps
        microseconds (10:05:00.4) while date and master_key_changed_at are
        cut to the second (10:05:00), so create_date is later than the
        stamp."""
        change_note = self._change_master_key(
            create_date=T1 + timedelta(microseconds=400000),
            date=T1,
            changed_at=T1,
        )
        self._note("Senare", T2)
        self.assertTrue(self.request.has_unread_master_key_change)
        self.assertEqual(self._locate(), change_note.id)

    def test_master_key_stamp_without_a_note(self):
        self._backdate_all()
        self._note("Tidigare", T0)
        self._sql(
            "maintenance_request",
            self.request.id,
            master_key_changed_at=T1,
            master_key_ack_at=None,
        )
        self._note("Senare", T2)
        self.assertTrue(self.request.has_unread_master_key_change)
        self.assertIs(self._locate(), False)

    def test_new_customer_attach_note(self):
        self._backdate_all()
        attach_note = self._attach_tenant(T1)
        self._note("Senare", T2)
        self.assertTrue(self.request.has_unread_new_customer_info)
        self.assertEqual(self._locate(), attach_note.id)

    def test_both_signals_give_the_newer_message(self):
        change_note = self._change_master_key()
        attach_note = self._attach_tenant(T3)
        self.assertGreater(attach_note.id, change_note.id)
        self.assertEqual(self._locate(), attach_note.id)

    def test_no_unread_signal(self):
        """Messages that would match are not picked once both signals are
        read."""
        self._change_master_key()
        attach_note = self._attach_tenant(T3)
        self.request.write({"recently_added_tenant": False})
        self._sql(
            "maintenance_request",
            self.request.id,
            master_key_ack_at=T1 + 2 * SECOND,
        )
        self.assertFalse(self.request.has_unread_master_key_change)
        self.assertFalse(self.request.has_unread_new_customer_info)
        self.assertIs(self._locate(), False)

    def test_contractor_gets_the_same_message(self):
        change_note = self._change_master_key()
        self.assertEqual(self._locate(self.contractor), change_note.id)

    def test_user_without_read_access_is_refused(self):
        self._change_master_key()
        outsider = create_external_contractor_user(self.env)
        with self.assertRaises(AccessError):
            self._locate(outsider)

