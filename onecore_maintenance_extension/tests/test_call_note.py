"""The note "Ringde hyresgästen på …" that the phone button posts is an
ordinary internal note: a comment with mail.mt_note, like Logga notering."""

from odoo.tests import tagged
from odoo.tests.common import TransactionCase
from odoo.tools import html2plaintext

from .utils.test_utils import (
    create_internal_user,
    create_maintenance_request,
    create_tenant,
)

PHONE = "070-123 45 67"


@tagged("onecore")
class TestCallNote(TransactionCase):
    def setUp(self):
        super().setUp()
        self.user = create_internal_user(self.env)
        tenant = create_tenant(self.env, phone_number=PHONE)
        self.request = create_maintenance_request(self.env, tenant_id=tenant.id)

    def _messages(self):
        return self.env["mail.message"].search(
            [
                ("model", "=", "maintenance.request"),
                ("res_id", "=", self.request.id),
            ]
        )

    def test_call_posts_an_internal_note(self):
        before = self._messages()
        action = self.request.with_user(self.user).call_phone_number()
        self.assertEqual(action["url"], "tel:0701234567")

        new = self._messages() - before
        self.assertEqual(len(new), 1, new.mapped("body"))
        self.assertEqual(new.message_type, "comment")
        self.assertEqual(new.subtype_id, self.env.ref("mail.mt_note"))
        self.assertTrue(
            html2plaintext(new.body).startswith(f"Ringde hyresgästen på {PHONE}"),
            new.body,
        )
        self.assertFalse(new.informs_opposite_party)

    def test_call_is_not_a_dialog_message(self):
        """Guard: the note is not flagged for the opposite party, so the
        supplier dialog signal does not move."""
        before = self.request.last_supplier_message_at
        self.request.with_user(self.user).call_phone_number()
        self.request.invalidate_recordset(["last_supplier_message_at"])
        self.assertEqual(self.request.last_supplier_message_at, before)
