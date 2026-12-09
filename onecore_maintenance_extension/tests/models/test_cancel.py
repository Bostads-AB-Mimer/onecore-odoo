"""Makulera / Återöppna an ärende, and the "Makulerade" kanban column.

Cancelled means archive = True; there is no stage for it. A handläggare
cancels with a required reason (CancellationService.cancel, the cancel
wizard), which hides the ärende from Mina sidor and logs the reason without
notifying anyone. Återöppna (CancellationService.reopen) keeps the stage and
unhides the ärende only when the cancel hid it. Contractors can neither
cancel nor reopen, a cancelled ärende cannot change stage, and an Avslutad
ärende cannot be cancelled.

The desktop kanban sends CANCELLED_COLUMN_CONTEXT_KEY; web_read_group then
returns the stage groups without cancelled ärenden and one virtual group
(CANCELLED_COLUMN_VALUE) with every cancelled ärende the domain matches once
its archive conditions are removed (_strip_archive_leaves, a copy of the web
client's Domain.removeDomainLeaves).
"""

import re

from lxml import etree

from odoo.exceptions import UserError
from odoo.fields import Domain
from odoo.tests import tagged
from odoo.tests.common import TransactionCase
from odoo.tools.safe_eval import safe_eval

from ..utils.test_utils import (
    create_external_contractor_user,
    create_internal_user,
    create_legacy_request_without_place,
    create_maintenance_request,
    create_maintenance_team,
)
from .test_customer_message_indicator import _get_or_create_mimer_user

WIZARD = "maintenance.request.cancel.wizard"
EMPTY_REASON_MESSAGE = "Ange ett skäl till makuleringen."
CONTRACTOR_MESSAGE = "Du har inte behörighet att makulera eller återöppna ärenden."


def _service(env):
    # Imported here, not at module level, so each test fails on its own while
    # the service does not exist instead of the whole module failing to load.
    from ...models.services.cancellation_service import CancellationService

    return CancellationService(env)


def _clean(request):
    """The same records without the creating_records context that
    create_maintenance_request() leaves on them (it skips change tracking)."""
    return request.env["maintenance.request"].browse(request.ids)


class CancelCase(TransactionCase):
    def setUp(self):
        super().setUp()
        self.internal_user = create_internal_user(self.env)
        self.external_user = create_external_contractor_user(self.env)
        self.team = create_maintenance_team(
            self.env, member_ids=[(4, self.external_user.id)]
        )
        self.request = _clean(
            create_maintenance_request(self.env, maintenance_team_id=self.team.id)
        )
        self.stage_paborjad = self.env.ref("maintenance.stage_3")
        self.stage_avslutad = self.env.ref("maintenance.stage_6")

    def _as(self, user, request=None):
        return (request or self.request).with_user(user)

    def _move(self, stage, request=None):
        """Move to stage as a handläggare: root is a contractor, and every
        stage after Väntar på handläggning needs an assigned resource."""
        request = self._as(self.internal_user, request)
        request.write({"user_id": self.internal_user.id})
        request.write({"stage_id": stage.id})

    def _cancel(self, request=None, reason="Hyresgäst avbokade", user=None):
        user = user or self.internal_user
        return _service(self.env(user=user)).cancel(self._as(user, request), reason)

    def _reopen(self, request=None, user=None):
        user = user or self.internal_user
        return _service(self.env(user=user)).reopen(self._as(user, request))

    def _fresh(self, request=None):
        request = request or self.request
        request.invalidate_recordset()
        return request

    def _messages(self, request=None):
        return self.env["mail.message"].search(
            [
                ("model", "=", "maintenance.request"),
                ("res_id", "=", (request or self.request).id),
            ]
        )


@tagged("onecore")
class TestCancel(CancelCase):
    # ------------------------------------------------------------------
    # Cancel
    # ------------------------------------------------------------------
    def test_cancel_archives_hides_and_keeps_the_stage(self):
        self._move(self.stage_paborjad)
        self._cancel()
        request = self._fresh()
        self.assertIs(request.archive, True)
        self.assertIs(request.hidden_from_my_pages, True)
        self.assertIs(request.cancel_hid_from_my_pages, True)
        self.assertEqual(request.stage_id, self.stage_paborjad)

    def test_empty_reason_is_refused(self):
        for reason in ("", "   "):
            with self.subTest(reason=reason):
                with self.assertRaisesRegex(UserError, re.escape(EMPTY_REASON_MESSAGE)):
                    self._cancel(reason=reason)
                self.assertIs(self._fresh().archive, False)

    def test_cancel_logs_one_silent_note_with_the_reason(self):
        follower = create_internal_user(self.env)
        self.request.message_subscribe(partner_ids=follower.partner_id.ids)
        before = self._messages()

        self._cancel(reason="Hyresgäst avbokade")

        new = self._messages() - before
        self.assertEqual(len(new), 1)
        self.assertEqual(new.message_type, "notification")
        self.assertIn("Hyresgäst avbokade", new.body)
        self.assertNotIn("Makulerad: Nej", new.body)
        self.assertFalse(
            self.env["mail.notification"].search([("mail_message_id", "in", new.ids)])
        )

    def test_open_cancel_wizard_opens_the_wizard(self):
        action = self._as(self.internal_user).action_open_cancel_wizard()
        self.assertEqual(action["res_model"], WIZARD)
        self.assertEqual(action["target"], "new")

    def test_contractor_cannot_cancel_or_reopen(self):
        contractor_request = self._as(self.external_user)
        with self.assertRaisesRegex(UserError, CONTRACTOR_MESSAGE):
            contractor_request.action_open_cancel_wizard()
        with self.assertRaisesRegex(UserError, CONTRACTOR_MESSAGE):
            self._cancel(user=self.external_user)
        self.assertIs(self._fresh().archive, False)

        self.request.sudo().write({"archive": True})
        with self.assertRaisesRegex(UserError, CONTRACTOR_MESSAGE):
            self._as(self.external_user).action_reopen()
        self.assertIs(self._fresh().archive, True)

    def test_rpc_write_of_archive_is_refused(self):
        # Resending the unchanged value is not a change.
        self._as(self.internal_user).write({"archive": False})
        with self.assertRaisesRegex(UserError, rf"od-{self.request.id}\b"):
            self._as(self.internal_user).write({"archive": True})
        self.assertIs(self._fresh().archive, False)

    def test_stock_cancel_and_reopen_methods_are_refused(self):
        with self.assertRaisesRegex(UserError, rf"od-{self.request.id}\b"):
            self._as(self.internal_user).archive_equipment_request()
        self.assertIs(self._fresh().archive, False)

        self.request.sudo().write({"archive": True})
        with self.assertRaisesRegex(UserError, rf"od-{self.request.id}\b"):
            self._as(self.internal_user).reset_equipment_request()
        self.assertIs(self._fresh().archive, True)

    def test_avslutad_cannot_be_cancelled(self):
        self._move(self.stage_avslutad)
        with self.assertRaisesRegex(UserError, "kan inte makuleras"):
            self._cancel()
        self.assertIs(self._fresh().archive, False)

    def test_create_as_cancelled_is_refused(self):
        for vals, context in (({"archive": True}, {}), ({}, {"default_archive": True})):
            with self.subTest(vals=vals, context=context):
                env = self.env(
                    user=self.internal_user.id,
                    context=dict(self.env.context, **context),
                )
                with self.assertRaisesRegex(UserError, "inte skapas som makulerat"):
                    create_maintenance_request(
                        env, maintenance_team_id=self.team.id, **vals
                    )

    def test_cancel_button_follows_check_can_change(self):
        request = self._as(self.internal_user)
        self.assertTrue(request.can_cancel)
        self.assertFalse(self._as(self.external_user).can_cancel)
        self._move(self.stage_avslutad)
        request.invalidate_recordset()
        self.assertFalse(self._as(self.internal_user).can_cancel)

    def test_cancel_button_is_off_when_avslutad_is_missing(self):
        self.env["ir.model.data"].search(
            [("module", "=", "maintenance"), ("name", "=", "stage_6")]
        ).unlink()
        self.assertFalse(self._as(self.internal_user).can_cancel)

    # ------------------------------------------------------------------
    # Reopen and Mina sidor visibility
    # ------------------------------------------------------------------
    def test_reopen_restores_visibility_and_keeps_the_stage(self):
        self._move(self.stage_paborjad)
        self._cancel()
        self._as(self.internal_user).action_reopen()
        request = self._fresh()
        self.assertIs(request.archive, False)
        self.assertIs(request.hidden_from_my_pages, False)
        self.assertEqual(request.stage_id, self.stage_paborjad)

    def test_reopen_keeps_an_ärende_hidden_before_the_cancel(self):
        self.request.write({"hidden_from_my_pages": True})
        self._cancel()
        self.assertIs(self._fresh().cancel_hid_from_my_pages, False)
        self._reopen()
        request = self._fresh()
        self.assertIs(request.archive, False)
        self.assertIs(request.hidden_from_my_pages, True)

    def test_hiding_again_after_the_cancel_survives_the_reopen(self):
        self._cancel()
        self._as(self.internal_user).write({"hidden_from_my_pages": False})
        self._as(self.internal_user).write({"hidden_from_my_pages": True})
        self._reopen()
        request = self._fresh()
        self.assertIs(request.archive, False)
        self.assertIs(request.hidden_from_my_pages, True)

    # ------------------------------------------------------------------
    # A cancelled ärende is locked
    # ------------------------------------------------------------------
    def test_cancelled_ärende_cannot_change_stage(self):
        self.request.sudo().write({"archive": True})
        stage_before = self.request.stage_id
        with self.assertRaisesRegex(UserError, rf"od-{self.request.id}\b"):
            self._as(self.internal_user).write({"stage_id": self.stage_avslutad.id})
        self.assertEqual(self._fresh().stage_id, stage_before)

    def test_onecore_close_route_cannot_close_a_cancelled_ärende(self):
        # Exactly what work-order's closeWorkOrder sends, as its account.
        mimer_user = _get_or_create_mimer_user(self.env)
        self.request.sudo().write({"archive": True})
        stage_before = self.request.stage_id
        with self.assertRaisesRegex(UserError, rf"od-{self.request.id}\b"):
            self._as(mimer_user).write({"stage_id": self.stage_avslutad.id})
        self.assertEqual(self._fresh().stage_id, stage_before)

    def test_tenant_close_request_on_a_cancelled_ärende_is_refused_as_hidden(self):
        self._cancel()
        mimer_user = _get_or_create_mimer_user(self.env)
        with self.assertRaisesRegex(UserError, r"^close_request_conflict:hidden$"):
            self._as(mimer_user).request_close_from_tenant()

    # ------------------------------------------------------------------
    # Several ärenden, copies and contract kinds
    # ------------------------------------------------------------------
    def test_cancel_several_ärenden_keeps_flags_per_record(self):
        hidden = _clean(
            create_maintenance_request(self.env, maintenance_team_id=self.team.id)
        )
        hidden.write({"hidden_from_my_pages": True})
        both = self.request | hidden

        self._cancel(request=both)

        both.invalidate_recordset()
        self.assertEqual(both.mapped("archive"), [True, True])
        self.assertEqual(both.mapped("hidden_from_my_pages"), [True, True])
        self.assertIs(self.request.cancel_hid_from_my_pages, True)
        self.assertIs(hidden.cancel_hid_from_my_pages, False)

    def test_copy_of_a_cancelled_ärende_is_not_cancelled(self):
        self.request.sudo().write({"archive": True})
        duplicate = self._as(self.internal_user).copy()
        self.assertIs(duplicate.archive, False)

    def test_cancel_works_on_each_contract_kind(self):
        for space in ("Lägenhet", "Bilplats", "Lokal"):
            with self.subTest(space=space):
                request = _clean(
                    create_legacy_request_without_place(
                        self.env, space, maintenance_team_id=self.team.id
                    )
                )
                self._cancel(request=request)
                self.assertIs(self._fresh(request).archive, True)

    # ------------------------------------------------------------------
    # Views and wording
    # ------------------------------------------------------------------
    def _arch(self, view_type):
        result = (
            self.env["maintenance.request"]
            .with_user(self.internal_user)
            .with_context(lang="en_US")
            .get_views([(False, view_type)])
        )
        return result["views"][view_type]["arch"]

    def test_form_has_makulera_and_aterappna_and_no_stock_reopen(self):
        arch = self._arch("form")
        root = etree.fromstring(arch)
        self.assertTrue(root.xpath("//button[@name='action_open_cancel_wizard']"))
        self.assertTrue(root.xpath("//button[@name='action_reopen']"))
        self.assertFalse(root.xpath("//button[@name='reset_equipment_request']"))
        for text in ("Canceled", "Cancelled", "Reopen"):
            with self.subTest(text=text):
                self.assertNotIn(text, arch)

    def test_search_filter_says_makulerade(self):
        arch = self._arch("search")
        root = etree.fromstring(arch)
        inactive = root.xpath("//filter[@name='inactive']")
        self.assertEqual(len(inactive), 1)
        self.assertEqual(inactive[0].get("string"), "Makulerade ärenden")
        self.assertNotIn("Arkiverade", arch)

    def test_archive_field_label_is_makulerad(self):
        fields = (
            self.env["maintenance.request"]
            .with_context(lang="en_US")
            .fields_get(["archive"])
        )
        self.assertEqual(fields["archive"]["string"], "Makulerad")


@tagged("onecore")
class TestCancelWizard(CancelCase):
    def _wizard(self, user, reason="Dubblett av annat ärende"):
        return (
            self.env[WIZARD]
            .with_user(user)
            .create({"request_id": self.request.id, "reason": reason})
        )

    def test_confirm_cancels_and_logs_the_reason(self):
        before = self._messages()
        self._wizard(self.internal_user).action_confirm()
        self.assertIs(self._fresh().archive, True)
        new = self._messages() - before
        self.assertEqual(len(new), 1)
        self.assertIn("Dubblett av annat ärende", new.body)

    def test_contractor_is_refused(self):
        wizard = self._wizard(self.external_user)
        with self.assertRaises(UserError):
            wizard.action_confirm()
        self.assertIs(self._fresh().archive, False)

    def test_whitespace_reason_is_refused(self):
        wizard = self._wizard(self.internal_user, reason="  \n\t ")
        with self.assertRaisesRegex(UserError, re.escape(EMPTY_REASON_MESSAGE)):
            wizard.action_confirm()
        self.assertIs(self._fresh().archive, False)


@tagged("onecore")
class TestStripArchiveLeaves(CancelCase):
    def setUp(self):
        super().setUp()
        self.Request = self.env["maintenance.request"]
        self.cancelled = self.request
        self._move(self.stage_paborjad, self.cancelled)
        self.cancelled.sudo().write({"archive": True})
        self.active = _clean(
            create_maintenance_request(self.env, maintenance_team_id=self.team.id)
        )
        self._move(self.stage_paborjad, self.active)
        self.fixture_ids = [self.cancelled.id, self.active.id]

    def _strip(self, domain):
        return self.Request._strip_archive_leaves(domain)

    def _search(self, domain):
        # Scoped to the two fixtures so other ärenden in the database don't count.
        return self.Request.search(
            Domain.AND([self._strip(domain), [("id", "in", self.fixture_ids)]])
        )

    def test_returns_a_domain(self):
        self.assertIsInstance(self._strip([("archive", "=", False)]), Domain)

    def test_archive_leaf_at_the_top_becomes_true(self):
        self.assertEqual(self._strip([("archive", "=", False)]), Domain.TRUE)
        self.assertEqual(
            self._search([("archive", "=", False), ("id", "in", self.fixture_ids)]),
            self.cancelled | self.active,
        )

    def test_archive_leaf_under_and_becomes_true(self):
        domain = ["&", ("archive", "=", False), ("id", "=", self.active.id)]
        self.assertEqual(self._strip(domain), Domain("id", "=", self.active.id))
        self.assertEqual(self._search(domain), self.active)

    def test_archive_leaf_under_or_becomes_false(self):
        domain = ["|", ("archive", "=", False), ("id", "=", self.cancelled.id)]
        self.assertEqual(self._strip(domain), Domain("id", "=", self.cancelled.id))
        self.assertEqual(self._search(domain), self.cancelled)

    def test_or_of_two_archive_leaves_becomes_true(self):
        domain = ["|", ("archive", "=", False), ("archive", "=", True)]
        self.assertEqual(self._strip(domain), Domain.TRUE)
        self.assertEqual(self._search(domain), self.cancelled | self.active)

    def test_not_over_an_archive_leaf_becomes_false(self):
        domain = ["!", ("archive", "=", True)]
        self.assertEqual(self._strip(domain), Domain.FALSE)
        self.assertFalse(self._search(domain))

    def test_and_nested_under_or_keeps_its_own_context(self):
        # The client hands "&" its own context: the archive leaf under it is
        # TRUE, not the FALSE of the surrounding "|".
        domain = [
            "|",
            "&",
            ("archive", "=", False),
            ("id", "=", self.cancelled.id),
            ("id", "=", self.active.id),
        ]
        self.assertEqual(self._search(domain), self.cancelled | self.active)

    def test_domain_without_archive_is_unchanged(self):
        domain = ["|", ("owner_user_id", "=", 2), ("id", "in", self.fixture_ids)]
        self.assertEqual(self._strip(domain), Domain(domain))

    def test_my_orders_favorite_keeps_its_owner_condition(self):
        favorite = self.env.ref("onecore_maintenance_extension.filter_my_orders")
        uid = self.internal_user.id
        domain = safe_eval(favorite.domain, {"uid": uid})
        self.assertEqual(
            self._strip(domain),
            Domain([("owner_user_id", "=", uid), ("at_my_teams", "=", False)]),
        )


@tagged("onecore")
class TestCancelledKanbanColumn(CancelCase):
    def setUp(self):
        super().setUp()
        from ...models.constants import (
            CANCELLED_COLUMN_CONTEXT_KEY,
            CANCELLED_COLUMN_LABEL,
            CANCELLED_COLUMN_VALUE,
        )

        self.KEY = CANCELLED_COLUMN_CONTEXT_KEY
        self.VALUE = CANCELLED_COLUMN_VALUE
        self.LABEL = CANCELLED_COLUMN_LABEL
        self.cancelled = self.request
        self._move(self.stage_paborjad, self.cancelled)
        self.cancelled.sudo().write({"archive": True})
        self.active = _clean(
            create_maintenance_request(self.env, maintenance_team_id=self.team.id)
        )
        self._move(self.stage_paborjad, self.active)
        self.fixture_ids = [self.cancelled.id, self.active.id]
        self.domain = [("archive", "=", False), ("id", "in", self.fixture_ids)]

    def test_cancelled_filter_alone_keeps_the_stage_columns_empty(self):
        # The "Makulerade ärenden" filter on its own must not fill the stage
        # columns with active ärenden; only the Makulerade column shows.
        groups = self._groups(
            domain=[("archive", "=", True), ("id", "in", self.fixture_ids)]
        )
        for group in groups:
            if self._value(group) == self.VALUE:
                self.assertEqual(group["__count"], 1)
            else:
                self.assertEqual(group["__count"], 0, group)

    def test_no_virtual_group_without_the_fold_key(self):
        # The phone view and grouped lists share the action's context but not
        # the kanban's fold key, and get no Makulerade group.
        groups = self._groups(with_fold_key=False)
        self.assertEqual(self._virtual(groups), [])

    def test_constants(self):
        self.assertEqual(self.KEY, "onecore_cancelled_column")
        self.assertEqual(self.VALUE, -1)
        self.assertEqual(self.LABEL, "Makulerade")

    def _groups(self, user=None, groupby=("stage_id",), domain=None,
                with_key=True, fold=None, with_fold_key=True, **kwargs):
        context = {"read_group_expand": True}
        if with_fold_key:
            context["onecore_kanban_fold"] = fold or {}
        if with_key:
            context[self.KEY] = True
        model = self.env["maintenance.request"]
        if user:
            model = model.with_user(user)
        return model.with_context(**context).web_read_group(
            domain if domain is not None else self.domain,
            list(groupby),
            auto_unfold=True,
            **kwargs,
        )["groups"]

    @staticmethod
    def _value(group, groupby="stage_id"):
        value = group[groupby]
        if isinstance(value, (tuple, list)):
            return value[0]
        return value

    def _virtual(self, groups, groupby="stage_id"):
        return [g for g in groups if self._value(g, groupby) == self.VALUE]

    def _stage_group(self, groups, stage):
        for group in groups:
            if self._value(group) == stage.id:
                return group
        self.fail(f"No kanban group for stage {stage.name}")

    def _record_ids(self, group):
        return [record["id"] for record in group["__records"]]

    def test_virtual_group_is_last_folded_and_counts_cancelled(self):
        groups = self._groups()
        self.assertEqual(self._stage_group(groups, self.stage_paborjad)["__count"], 1)
        last = groups[-1]
        self.assertEqual(self._value(last), self.VALUE)
        self.assertEqual(tuple(last["stage_id"]), (self.VALUE, self.LABEL))
        self.assertEqual(last["__count"], 1)
        self.assertNotIn("__records", last)

    def test_unfolded_by_the_browser_holds_the_cancelled_ärende(self):
        virtual = self._virtual(self._groups(fold={str(self.VALUE): False}))
        self.assertEqual(len(virtual), 1)
        self.assertEqual(self._record_ids(virtual[0]), [self.cancelled.id])

    def test_unfolded_through_opening_info_holds_the_cancelled_ärende(self):
        groups = self._groups(
            opening_info=[
                {"value": self.VALUE, "folded": False, "limit": 80, "offset": 0}
            ]
        )
        virtual = self._virtual(groups)
        self.assertEqual(len(virtual), 1)
        self.assertEqual(self._record_ids(virtual[0]), [self.cancelled.id])

    def test_stage_groups_exclude_cancelled_ärenden(self):
        # The client's per-column domain (searches, drag-and-drop counts).
        group = self._stage_group(self._groups(), self.stage_paborjad)
        extra = [
            tuple(leaf) for leaf in group["__extra_domain"]
            if isinstance(leaf, (tuple, list))
        ]
        self.assertIn(("archive", "=", False), extra)

    def test_virtual_group_only_with_the_key(self):
        self.assertEqual(len(self._virtual(self._groups())), 1)
        self.assertEqual(self._virtual(self._groups(with_key=False)), [])

    def test_virtual_group_only_when_grouped_by_stage(self):
        self.assertEqual(len(self._virtual(self._groups())), 1)
        self.assertEqual(
            self._virtual(self._groups(groupby=("user_id",)), groupby="user_id"), []
        )

    def test_contractor_counts_only_cancelled_ärenden_they_may_read(self):
        other_team = create_maintenance_team(self.env)
        elsewhere = _clean(
            create_maintenance_request(self.env, maintenance_team_id=other_team.id)
        )
        elsewhere.sudo().write({"archive": True})
        domain = [
            ("archive", "=", False),
            ("id", "in", self.fixture_ids + [elsewhere.id]),
        ]
        virtual = self._virtual(self._groups(user=self.external_user, domain=domain))
        self.assertEqual(len(virtual), 1)
        self.assertEqual(virtual[0]["__count"], 1)
