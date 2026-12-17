"""The loan product question at Utförd and the stop at Avslutad.

An ärende with a loan product out (has_loan_product) asks about it when it is
marked Utförd: "Återlämnad" ticks it off, "Inte ännu" leaves it out and logs
that. It can't be closed (Avslutad) until the loan product is marked returned,
whoever closes it, OneCore included; only the superuser skips the stop.
"""

import re

from lxml import etree

from odoo.exceptions import UserError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase

from ..utils.test_utils import (
    create_external_contractor_user,
    create_internal_user,
    create_maintenance_request,
)
from ...models.services import MaintenanceStageManager
from .test_close_request import CloseRequestCase
from .test_customer_message_indicator import _get_or_create_mimer_user

DETAILS = "Elelement"


def _one_refused(request_id):
    return (
        f"od-{request_id} har en låneprodukt som inte är återlämnad. Markera "
        "låneprodukten som återlämnad i ärendet innan det avslutas."
    )


def _several_refused(request_ids):
    codes = ", ".join(f"od-{request_id}" for request_id in sorted(request_ids))
    return (
        f"{codes} har låneprodukter som inte är återlämnade. Markera "
        "låneprodukten som återlämnad i varje ärende innan de avslutas."
    )


class LoanProductCase(TransactionCase):
    """An ärende on a contractor's team, assigned to an internal user, with a
    loan product out. Created without a loan note: the notes the tests count
    are only the ones the write under test logs.

    Requests are browsed again after create(): create() leaves
    ``creating_records`` in their context, which makes write() skip the loan
    notes."""

    def setUp(self):
        super().setUp()
        self.internal_user = create_internal_user(self.env)
        self.contractor = create_external_contractor_user(self.env)
        self.team = self.env["maintenance.team"].create({"name": "Lånetest"})
        self.team.write({"member_ids": [(4, self.contractor.id)]})
        self.stage_performed = self.env.ref("maintenance.stage_5")
        self.stage_closed = self.env.ref("maintenance.stage_6")
        self.request = self._new_request(loan=True)

    def _new_request(self, loan, details=DETAILS):
        request = create_maintenance_request(
            self.env,
            maintenance_team_id=self.team.id,
            user_id=self.internal_user.id,
        )
        if loan:
            request.sudo().with_context(skip_change_tracking=True).write(
                {"has_loan_product": True, "loan_product_details": details}
            )
        return self.env["maintenance.request"].browse(request.id)

    def _as(self, user, request=None):
        return (request or self.request).with_user(user)

    def _fresh(self, request=None):
        request = request or self.request
        request.invalidate_recordset()
        return request

    def _loan_notes(self, request=None):
        request = request or self.request
        return self.env["mail.message"].search(
            [
                ("model", "=", "maintenance.request"),
                ("res_id", "=", request.id),
                ("body", "ilike", "Låneprodukt"),
            ],
            order="id",
        )

    def _not_returned_notes(self, request=None):
        return self._loan_notes(request).filtered(
            lambda m: "Låneprodukt inte återlämnad vid Utförd" in m.body
        )


@tagged("onecore")
class TestLoanProductStageFields(LoanProductCase):
    def _arch(self, view_type):
        view = (
            self.env["maintenance.request"]
            .with_user(self.internal_user)
            .get_view(view_type=view_type)
        )
        return etree.fromstring(view["arch"])

    def test_stage_fields_point_at_utford_and_avslutad(self):
        request = self._as(self.internal_user)
        self.assertEqual(request.performed_stage_id, self.stage_performed)
        self.assertEqual(request.closed_stage_id, self.stage_closed)

    def test_performed_stage_is_empty_when_its_xml_id_is_missing(self):
        self.env["ir.model.data"].search(
            [("module", "=", "maintenance"), ("name", "=", "stage_5")]
        ).unlink()
        stage = MaintenanceStageManager(self.env).get_performed_stage()
        self.assertEqual(stage, self.env["maintenance.stage"])

    def test_form_and_kanban_load_both_stage_fields(self):
        for view_type in ("form", "kanban"):
            names = {node.get("name") for node in self._arch(view_type).iter("field")}
            for field in ("performed_stage_id", "closed_stage_id"):
                with self.subTest(view_type=view_type, field=field):
                    self.assertIn(field, names)

    def test_form_saves_has_loan_product_when_readonly(self):
        # Readonly for a contractor; without force_save their "Återlämnad"
        # at Utförd is never sent to the server.
        nodes = self._arch("form").xpath("//field[@name='has_loan_product']")
        self.assertTrue(nodes)
        for node in nodes:
            self.assertEqual(node.get("force_save"), "1")


@tagged("onecore")
class TestLoanProductClose(LoanProductCase):
    def test_close_with_loan_out_is_refused(self):
        with self.assertRaises(UserError) as cm:
            self._as(self.internal_user).write({"stage_id": self.stage_closed.id})
        self.assertEqual(str(cm.exception), _one_refused(self.request.id))
        request = self._fresh()
        self.assertNotEqual(request.stage_id, self.stage_closed)
        self.assertTrue(request.has_loan_product)

    def test_close_returning_the_loan_in_the_same_write_closes(self):
        with self.assertRaises(UserError):
            self._as(self.internal_user).write({"stage_id": self.stage_closed.id})
        self._as(self.internal_user).write(
            {"stage_id": self.stage_closed.id, "has_loan_product": False}
        )
        request = self._fresh()
        self.assertEqual(request.stage_id, self.stage_closed)
        self.assertFalse(request.has_loan_product)
        self.assertIn(
            f"Låneprodukt återlämnad: {DETAILS}",
            " ".join(self._loan_notes().mapped("body")),
        )

    def test_close_after_the_loan_was_returned_earlier_closes(self):
        with self.assertRaises(UserError):
            self._as(self.internal_user).write({"stage_id": self.stage_closed.id})
        self._as(self.internal_user).write({"has_loan_product": False})
        self._as(self.internal_user).write({"stage_id": self.stage_closed.id})
        self.assertEqual(self._fresh().stage_id, self.stage_closed)

    def test_close_without_loan_closes(self):
        request = self._new_request(loan=False)
        self._as(self.internal_user, request).write({"stage_id": self.stage_closed.id})
        self.assertEqual(self._fresh(request).stage_id, self.stage_closed)

    def test_batch_close_names_only_the_loan_request_and_closes_neither(self):
        without_loan = self._new_request(loan=False)
        both = (self.request | without_loan).with_user(self.internal_user)
        with self.assertRaises(UserError) as cm:
            both.write({"stage_id": self.stage_closed.id})
        self.assertEqual(str(cm.exception), _one_refused(self.request.id))
        self.assertNotRegex(str(cm.exception), rf"od-{without_loan.id}\b")
        self.assertNotEqual(self._fresh().stage_id, self.stage_closed)
        self.assertNotEqual(self._fresh(without_loan).stage_id, self.stage_closed)

    def test_batch_close_of_two_loan_requests_names_both(self):
        second = self._new_request(loan=True)
        without_loan = self._new_request(loan=False)
        batch = (self.request | second | without_loan).with_user(self.internal_user)
        with self.assertRaises(UserError) as cm:
            batch.write({"stage_id": self.stage_closed.id})
        self.assertEqual(
            str(cm.exception), _several_refused([self.request.id, second.id])
        )
        for request in (self.request, second, without_loan):
            self.assertNotEqual(self._fresh(request).stage_id, self.stage_closed)

    def test_close_setting_a_loan_in_the_same_write_is_refused(self):
        request = self._new_request(loan=False)
        with self.assertRaises(UserError) as cm:
            self._as(self.internal_user, request).write(
                {"stage_id": self.stage_closed.id, "has_loan_product": True}
            )
        self.assertEqual(str(cm.exception), _one_refused(request.id))
        request = self._fresh(request)
        self.assertNotEqual(request.stage_id, self.stage_closed)
        self.assertFalse(request.has_loan_product)

    def test_rewriting_avslutad_on_a_closed_request_is_not_refused(self):
        # sudo() on a real user: the test env's own user (root) is a
        # contractor, refused any move to Avslutad.
        self._as(self.internal_user).sudo().write({"stage_id": self.stage_closed.id})
        self.assertTrue(self._fresh().has_loan_product)
        self._as(self.internal_user).write({"stage_id": self.stage_closed.id})
        self.assertEqual(self._fresh().stage_id, self.stage_closed)

    def test_onecore_close_payload_is_refused(self):
        # Exactly what onecore's work-order service sends over XML-RPC as the
        # integration account: the stage id only, no lang in the context.
        mimer = _get_or_create_mimer_user(self.env)
        with self.assertRaises(UserError) as cm:
            self.request.with_user(mimer).with_context({}).write(
                {"stage_id": self.stage_closed.id}
            )
        self.assertEqual(str(cm.exception), _one_refused(self.request.id))
        self.assertNotEqual(self._fresh().stage_id, self.stage_closed)

    def test_superuser_close_is_not_refused(self):
        with self.assertRaises(UserError):
            self._as(self.internal_user).write({"stage_id": self.stage_closed.id})
        # Core's payload again, as the superuser.
        mimer = _get_or_create_mimer_user(self.env)
        self.request.with_user(mimer).with_context({}).sudo().write(
            {"stage_id": self.stage_closed.id}
        )
        request = self._fresh()
        self.assertEqual(request.stage_id, self.stage_closed)
        self.assertTrue(request.has_loan_product)


@tagged("onecore")
class TestLoanProductPerformed(LoanProductCase):
    def test_performed_with_loan_out_logs_not_returned(self):
        self._as(self.internal_user).write({"stage_id": self.stage_performed.id})
        request = self._fresh()
        self.assertEqual(request.stage_id, self.stage_performed)
        self.assertTrue(request.has_loan_product)
        notes = self._loan_notes()
        self.assertEqual(len(notes), 1)
        self.assertIn(f"Låneprodukt inte återlämnad vid Utförd: {DETAILS}", notes.body)

    def test_performed_returning_the_loan_logs_returned(self):
        self._as(self.internal_user).write(
            {"stage_id": self.stage_performed.id, "has_loan_product": False}
        )
        request = self._fresh()
        self.assertEqual(request.stage_id, self.stage_performed)
        self.assertFalse(request.has_loan_product)
        notes = self._loan_notes()
        self.assertEqual(len(notes), 1)
        self.assertIn(f"Låneprodukt återlämnad: {DETAILS}", notes.body)
        self.assertFalse(self._not_returned_notes())

    def test_performed_without_loan_logs_nothing(self):
        request = self._new_request(loan=False)
        self._as(self.internal_user, request).write({"stage_id": self.stage_performed.id})
        self.assertEqual(self._fresh(request).stage_id, self.stage_performed)
        self.assertFalse(self._loan_notes(request))

    def test_rewriting_utford_logs_no_second_note(self):
        self._as(self.internal_user).write({"stage_id": self.stage_performed.id})
        self._as(self.internal_user).write({"stage_id": self.stage_performed.id})
        self.assertEqual(len(self._not_returned_notes()), 1)

    def test_loan_details_are_escaped_in_the_note(self):
        request = self._new_request(loan=True, details="<b>x</b>")
        self._as(self.internal_user, request).write({"stage_id": self.stage_performed.id})
        body = self._not_returned_notes(request).body or ""
        self.assertIn("&lt;b&gt;x&lt;/b&gt;", body)
        self.assertNotIn("<b>x</b>", body)

    def test_list_edit_to_utford_logs_one_note_each(self):
        second = self._new_request(loan=True, details="Avfuktare")
        batch = (self.request | second).with_user(self.internal_user)
        batch.write({"stage_id": self.stage_performed.id})
        for request, details in ((self.request, DETAILS), (second, "Avfuktare")):
            request = self._fresh(request)
            self.assertEqual(request.stage_id, self.stage_performed)
            self.assertTrue(request.has_loan_product)
            notes = self._not_returned_notes(request)
            self.assertEqual(len(notes), 1)
            self.assertIn(f"Låneprodukt inte återlämnad vid Utförd: {details}", notes.body)


@tagged("onecore")
class TestLoanProductAcceptClose(CloseRequestCase):
    def setUp(self):
        super().setUp()
        # Browsed again: create() leaves creating_records in the context,
        # which makes write() skip the loan notes.
        self.request = self.env["maintenance.request"].browse(self.request.id)
        self.request.sudo().with_context(skip_change_tracking=True).write(
            {"has_loan_product": True, "loan_product_details": DETAILS}
        )
        self._as(self.mimer_user).request_close_from_tenant()

    def _loan_note_bodies(self):
        return " ".join(
            self.env["mail.message"]
            .search(
                [
                    ("model", "=", "maintenance.request"),
                    ("res_id", "=", self.request.id),
                    ("body", "ilike", "Låneprodukt"),
                ]
            )
            .mapped("body")
        )

    def test_accept_with_loan_out_is_refused(self):
        with self.assertRaises(UserError) as cm:
            self._as(self.internal_user).action_accept_close_request()
        self.assertIn(
            f"od-{self.request.id} har en låneprodukt", str(cm.exception)
        )
        request = self._fresh()
        self.assertNotEqual(request.stage_id, self.stage_avslutad)
        self.assertTrue(request.has_loan_product)
        self.assertTrue(request.close_request_pending)

    def test_accept_with_loan_returned_closes(self):
        result = self._as(self.internal_user).action_accept_close_request(
            loan_product_returned=True
        )
        self.assertIs(result, True)
        request = self._fresh()
        self.assertEqual(request.stage_id, self.stage_avslutad)
        self.assertFalse(request.has_loan_product)
        self.assertFalse(request.close_request_pending)
        self.assertIn(f"Låneprodukt återlämnad: {DETAILS}", self._loan_note_bodies())

    def test_accept_with_a_non_bool_answer_is_refused(self):
        with self.assertRaisesRegex(
            UserError, f"^{re.escape('Ogiltigt svar om låneprodukten.')}$"
        ):
            self._as(self.internal_user).action_accept_close_request(
                loan_product_returned="yes"
            )
        request = self._fresh()
        self.assertNotEqual(request.stage_id, self.stage_avslutad)
        self.assertTrue(request.close_request_pending)
