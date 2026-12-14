"""Markera som utförd: an outcome for every component, a summary in the
chatter and the move to Utförd in one call."""

import inspect
from datetime import date
from unittest.mock import patch

import requests
from lxml import etree

from odoo import Command
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import new_test_user, tagged
from odoo.tests.common import TransactionCase

from odoo.addons.onecore_api import core_api

from ..utils.test_utils import (
    create_external_contractor_user,
    create_internal_user,
    create_maintenance_request,
    create_maintenance_team,
)
from .test_maintenance_request_component import (
    UNIT_ID,
    _apartment_request,
    _facility_request,
    _link_vals,
    _unit_request,
)


def _surface_vals(component_id="comp-golv", label="Golv", **kwargs):
    return _link_vals(
        component_id,
        label,
        subtype_name="Linoleum",
        category_type="SURFACE",
        **kwargs,
    )


class MarkDoneCase(TransactionCase):
    def setUp(self):
        super().setUp()
        self.internal_user = create_internal_user(self.env)
        self.done_stage = self.env.ref("maintenance.stage_5")

    def _request(self, *link_vals, assign=True, make=_apartment_request, **kwargs):
        """A Lägenhet ärende, or the ärende make creates, with these
        components, with a resource assigned unless assign=False."""
        request = make(self.env, **kwargs)
        if link_vals:
            request.write(
                {"component_ids": [Command.create(vals) for vals in link_vals]}
            )
        if assign:
            request.with_user(self.internal_user).write(
                {"user_id": self.internal_user.id}
            )
        return self.env["maintenance.request"].browse(request.id)

    def _answers(self, request, outcome="REPAIRED", note=""):
        return [
            {"id": component.id, "outcome": outcome, "note": note}
            for component in request.component_ids
        ]

    def _register(self, request, outcomes, user=None):
        return request.with_user(user or self.internal_user).action_register_outcomes(
            outcomes
        )

    def _messages(self, request):
        return self.env["mail.message"].search(
            [("model", "=", "maintenance.request"), ("res_id", "=", request.id)]
        )

    def _move(self, request, xml_id):
        request.with_user(self.internal_user).write(
            {"stage_id": self.env.ref(xml_id).id}
        )


@tagged("onecore")
class TestOutcomeOptions(TransactionCase):
    def _options(self, category_type):
        component = self.env["maintenance.request.component"].new(
            {"category_type": category_type}
        )
        return component._outcome_options()

    def test_equipment_gets_repaired_replaced_no_action(self):
        self.assertEqual(
            self._options("EQUIPMENT"),
            [
                ("REPAIRED", "Reparerad"),
                ("REPLACED", "Utbytt"),
                ("NO_ACTION", "Ingen åtgärd"),
            ],
        )

    def test_surface_gets_remedied_renewed_no_action(self):
        self.assertEqual(
            self._options("SURFACE"),
            [
                ("REMEDIED", "Åtgärdad"),
                ("RENEWED", "Förnyad"),
                ("NO_ACTION", "Ingen åtgärd"),
            ],
        )

    def test_without_category_type_counts_as_equipment(self):
        self.assertEqual(self._options(False), self._options("EQUIPMENT"))


@tagged("onecore")
class TestRegisterOutcomes(MarkDoneCase):
    def test_one_save_stores_outcomes_posts_summary_and_moves_to_done(self):
        request = self._request(_link_vals(), _surface_vals())
        fridge = request.component_ids.filtered(lambda c: c.component_name == "Frys")
        floor = request.component_ids.filtered(lambda c: c.component_name == "Golv")
        messages_before = self._messages(request)

        self._register(
            request,
            [
                {"id": fridge.id, "outcome": "REPAIRED", "note": "  Bytt termostat "},
                {"id": floor.id, "outcome": "RENEWED", "note": ""},
            ],
        )

        self.assertEqual(request.stage_id, self.done_stage)
        self.assertTrue(request.performed_date)
        self.assertEqual(fridge.outcome, "REPAIRED")
        self.assertEqual(fridge.outcome_note, "Bytt termostat")
        self.assertEqual(floor.outcome, "RENEWED")
        self.assertFalse(floor.outcome_note)
        self.assertEqual(
            (fridge | floor).outcome_user_id, self.internal_user
        )

        new_messages = self._messages(request) - messages_before
        summary = new_messages.filtered(lambda m: "Utfall registrerat" in (m.body or ""))
        self.assertEqual(len(summary), 1)
        self.assertIn("Frys (Kök):</strong> Reparerad – Bytt termostat", summary.body)
        self.assertIn("Golv – Linoleum (Kök):</strong> Förnyad", summary.body)
        self.assertEqual(summary.subtype_id, self.env.ref("mail.mt_note"))
        self.assertEqual(summary.author_id, self.internal_user.partner_id)
        # The stage change logs itself as usual ("Status: … → Utförd")
        self.assertTrue(
            (new_messages - summary).filtered(lambda m: "Utförd" in (m.body or ""))
        )

    def test_note_is_escaped_in_the_chatter(self):
        request = self._request(_link_vals())

        self._register(request, self._answers(request, note="<b>Bytt</b>"))

        summary = self._messages(request).filtered(
            lambda m: "Utfall registrerat" in m.body
        )
        self.assertIn("&lt;b&gt;Bytt&lt;/b&gt;", summary.body)

    def _assert_nothing_saved(self, request, messages_before):
        self.env.invalidate_all()
        self.assertNotEqual(request.stage_id, self.done_stage)
        self.assertFalse(request.component_ids.filtered("outcome"))
        self.assertFalse(request.component_ids.outcome_user_id)
        self.assertEqual(self._messages(request), messages_before)

    def test_missing_priority_rolls_everything_back(self):
        request = self._request(_link_vals())
        request.with_user(self.internal_user).write({"priority_expanded": False})
        messages_before = self._messages(request)

        with self.assertRaises(UserError):
            self._register(request, self._answers(request))

        self._assert_nothing_saved(request, messages_before)

    def test_nobody_assigned_rolls_everything_back(self):
        request = self._request(_link_vals(), assign=False)
        messages_before = self._messages(request)

        with self.assertRaises(UserError):
            self._register(request, self._answers(request))

        self._assert_nothing_saved(request, messages_before)

    def test_caller_that_catches_the_refusal_keeps_nothing(self):
        request = self._request(_link_vals())
        request.with_user(self.internal_user).write({"priority_expanded": False})
        messages_before = self._messages(request)

        try:
            self._register(request, self._answers(request))
        except UserError:
            pass

        self._assert_nothing_saved(request, messages_before)

    def test_malformed_payload_is_refused_with_a_message(self):
        request = self._request(_link_vals())
        component = request.component_ids

        for outcomes in (
            [{"id": [component.id], "outcome": "REPAIRED"}],
            [{"id": component.id, "outcome": ["REPAIRED"]}],
            ["REPAIRED"],
            5,
            None,
            "REPAIRED",
            {"id": component.id, "outcome": "REPAIRED"},
        ):
            with self.subTest(outcomes=outcomes):
                with self.assertRaises(UserError):
                    self._register(request, outcomes)

        self.assertFalse(request.component_ids.filtered("outcome"))

    def test_contractor_on_their_teams_request_registers_outcomes(self):
        contractor = create_external_contractor_user(self.env)
        team = create_maintenance_team(self.env, member_ids=[Command.link(contractor.id)])
        request = self._request(_link_vals(), maintenance_team_id=team.id)

        self._register(request, self._answers(request, "NO_ACTION"), user=contractor)

        self.assertEqual(request.stage_id, self.done_stage)
        self.assertEqual(request.component_ids.outcome, "NO_ACTION")
        self.assertEqual(request.component_ids.outcome_user_id, contractor)

    def test_contractor_is_refused_once_done(self):
        contractor = create_external_contractor_user(self.env)
        team = create_maintenance_team(self.env, member_ids=[Command.link(contractor.id)])
        request = self._request(
            _link_vals(outcome="REPAIRED"), maintenance_team_id=team.id
        )
        self._move(request, "maintenance.stage_5")

        with self.assertRaises(UserError):
            self._register(request, self._answers(request, "NO_ACTION"), user=contractor)

        self.assertEqual(request.component_ids.outcome, "REPAIRED")

    def test_internal_user_is_refused_once_done(self):
        request = self._request(_link_vals())
        self._register(request, self._answers(request, "REPAIRED"))

        with self.assertRaises(UserError):
            self._register(request, self._answers(request, "REPLACED"))

        self.assertEqual(request.component_ids.outcome, "REPAIRED")

    def test_request_without_the_room_grid_is_refused(self):
        # Its components stay, hidden
        request = self._request(_link_vals())
        request.write({"space_caption": "Fastighet"})

        with self.assertRaisesRegex(UserError, "bara för ärenden med Rum och komponenter"):
            self._register(request, self._answers(request))

        self.assertFalse(request.component_ids.outcome)

    def test_archived_request_is_refused(self):
        request = self._request(_link_vals())
        request.with_user(self.internal_user).write({"archive": True})

        with self.assertRaises(UserError):
            self._register(request, self._answers(request))

        self.assertNotEqual(request.stage_id, self.done_stage)

    def test_line_breaks_in_a_note_are_kept_in_the_chatter(self):
        request = self._request(_link_vals())

        self._register(
            request, self._answers(request, note="Bytt termostat\nKontrollerat tätning")
        )

        summary = self._messages(request).filtered(
            lambda m: "Utfall registrerat" in m.body
        )
        self.assertRegex(summary.body, r"Bytt termostat<br\s*/?>Kontrollerat tätning")

    def test_every_component_needs_an_outcome(self):
        # A component uninstalled since it was chosen is shown as "(borttagen)"
        # in the grid; it is an ordinary row and needs an outcome too
        request = self._request(
            _link_vals(), _link_vals("comp-borttagen", "Diskmaskin")
        )
        fridge = request.component_ids.filtered(lambda c: c.component_name == "Frys")
        removed = request.component_ids - fridge

        for outcomes in (
            [{"id": fridge.id, "outcome": "REPAIRED"}],
            [
                {"id": fridge.id, "outcome": "REPAIRED"},
                {"id": removed.id, "outcome": ""},
            ],
            [
                {"id": fridge.id, "outcome": "REPAIRED"},
                {"id": removed.id, "outcome": False},
            ],
        ):
            with self.subTest(outcomes=outcomes), self.assertRaises(UserError):
                self._register(request, outcomes)

        self.assertFalse(request.component_ids.filtered("outcome"))

    def test_outcomes_offered_per_category_type_are_accepted(self):
        for vals, outcome in (
            (_link_vals(), "REPAIRED"),
            (_link_vals(), "REPLACED"),
            (_link_vals(), "NO_ACTION"),
            (_link_vals(category_type=False), "REPAIRED"),
            (_surface_vals(), "REMEDIED"),
            (_surface_vals(), "RENEWED"),
            (_surface_vals(), "NO_ACTION"),
        ):
            with self.subTest(category_type=vals["category_type"], outcome=outcome):
                request = self._request(vals)

                self._register(request, self._answers(request, outcome))

                self.assertEqual(request.component_ids.outcome, outcome)

    def test_outcome_of_the_other_category_type_is_refused(self):
        for vals, outcome in (
            (_link_vals(), "REMEDIED"),
            (_link_vals(), "RENEWED"),
            (_surface_vals(), "REPAIRED"),
            (_surface_vals(), "REPLACED"),
            (_link_vals(), "BROKEN"),
        ):
            with self.subTest(category_type=vals["category_type"], outcome=outcome):
                request = self._request(vals)

                with self.assertRaises(UserError):
                    self._register(request, self._answers(request, outcome))

    def test_changed_components_are_refused(self):
        request = self._request(_link_vals(), _link_vals("comp-spis", "Spis"))
        stove = request.component_ids.filtered(lambda c: c.component_name == "Spis")
        answers = self._answers(request)

        with self.subTest("a component added since the flow opened"):
            with self.assertRaisesRegex(UserError, "har ändrats"):
                self._register(request, answers[:1])

        with self.subTest("an answer for a component not on the ärende"):
            with self.assertRaisesRegex(UserError, "har ändrats"):
                self._register(
                    request, answers + [{"id": stove.id + 1000, "outcome": "REPAIRED"}]
                )

        self.assertFalse(request.component_ids.filtered("outcome"))

    def test_request_without_components_is_refused(self):
        # It goes to Utförd from the status bar instead
        request = self._request()

        with self.assertRaises(UserError):
            self._register(request, [])

        self.assertNotEqual(request.stage_id, self.done_stage)

    def test_user_without_access_to_requests_is_refused(self):
        request = self._request(_link_vals())
        portal_user = new_test_user(
            self.env, login="portal_mark_done", groups="base.group_portal"
        )

        with self.assertRaises(AccessError):
            self._register(request, self._answers(request), user=portal_user)

    def test_unit_and_facility_requests_are_marked_done(self):
        for make in (_unit_request, _facility_request):
            with self.subTest(make=make.__name__):
                request = self._request(_link_vals(), make=make)

                self._register(request, self._answers(request, "REPLACED"))

                self.assertEqual(request.stage_id, self.done_stage)
                self.assertEqual(request.component_ids.outcome, "REPLACED")

    def test_skyddsrum_request_is_marked_done(self):
        request = self._request(
            _link_vals(), make=_unit_request, space_caption="Skyddsrum"
        )

        self._register(request, self._answers(request, "REPLACED"))

        self.assertEqual(request.stage_id, self.done_stage)
        self.assertEqual(request.component_ids.outcome, "REPLACED")


@tagged("onecore")
class TestOutcomeFields(MarkDoneCase):
    """The outcome fields hold to their rules however they are written."""

    def test_outcome_that_doesnt_fit_the_category_type_is_refused(self):
        request = self._request(_link_vals(), _surface_vals())
        fridge = request.component_ids.filtered(lambda c: c.component_name == "Frys")
        floor = request.component_ids - fridge

        with self.assertRaises(ValidationError):
            fridge.with_user(self.internal_user).write({"outcome": "RENEWED"})
        with self.assertRaises(ValidationError):
            floor.with_user(self.internal_user).write({"outcome": "REPAIRED"})

    def test_outcome_user_is_whoever_writes_the_outcome(self):
        other = create_internal_user(self.env)
        request = self._request(_link_vals())
        component = request.component_ids.with_user(self.internal_user)

        component.write({"outcome": "REPAIRED", "outcome_user_id": other.id})
        self.assertEqual(component.outcome_user_id, self.internal_user)

        component.write({"outcome_user_id": other.id})
        self.assertEqual(component.outcome_user_id, self.internal_user)

        component.write({"outcome": False})
        self.assertFalse(component.outcome_user_id)

    def _registered_by_internal_user(self):
        request = self._request(_link_vals())
        request.component_ids.with_user(self.internal_user).write(
            {"outcome": "REPAIRED", "outcome_note": "Bytt packning"}
        )
        return request

    def test_unchanged_outcome_and_note_keep_their_author(self):
        other_user = create_internal_user(self.env)
        request = self._registered_by_internal_user()

        request.component_ids.with_user(other_user).write(
            {"outcome": "REPAIRED", "outcome_note": "Bytt packning"}
        )

        self.assertEqual(request.component_ids.outcome_user_id, self.internal_user)

    def test_a_new_note_on_the_same_outcome_moves_the_author(self):
        other_user = create_internal_user(self.env)
        request = self._registered_by_internal_user()

        request.component_ids.with_user(other_user).write(
            {"outcome": "REPAIRED", "outcome_note": "Bytt packning igen"}
        )

        self.assertEqual(request.component_ids.outcome_user_id, other_user)

    def test_a_new_outcome_moves_the_author(self):
        other_user = create_internal_user(self.env)
        request = self._registered_by_internal_user()

        request.component_ids.with_user(other_user).write({"outcome": "REPLACED"})

        self.assertEqual(request.component_ids.outcome_user_id, other_user)

    def test_a_new_serial_number_moves_the_author(self):
        other_user = create_internal_user(self.env)
        request = self._request(_link_vals())
        request.component_ids.with_user(self.internal_user).write(
            {
                "outcome": "REPLACED",
                "replacement_model_id": MODEL_BOSCH,
                "replacement_model_name": "Bosch SMS4",
                "replacement_serial_number": "123",
                "replacement_installation_date": "2026-12-08",
            }
        )
        self.assertEqual(request.component_ids.outcome_user_id, self.internal_user)

        request.component_ids.with_user(other_user).write(
            {"replacement_serial_number": "456"}
        )

        self.assertEqual(request.component_ids.outcome_user_id, other_user)

    def test_outcome_user_on_create_ignores_a_context_default(self):
        other = create_internal_user(self.env)
        request = self._request()
        Component = (
            self.env["maintenance.request.component"]
            .with_user(self.internal_user)
            .with_context(default_outcome_user_id=other.id)
        )

        with_outcome = Component.create(
            {"maintenance_request_id": request.id, "outcome": "REPAIRED", **_link_vals()}
        )
        without_outcome = Component.create(
            {"maintenance_request_id": request.id, **_link_vals("comp-spis", "Spis")}
        )

        self.assertEqual(with_outcome.outcome_user_id, self.internal_user)
        self.assertFalse(without_outcome.outcome_user_id)


@tagged("onecore")
class TestCheckCanMarkDone(MarkDoneCase):
    def _check(self, request, user=None):
        return request.with_user(user or self.internal_user).check_can_mark_done()

    def test_returns_the_components_with_their_outcomes(self):
        request = self._request(
            _surface_vals(note="Bucklar"),
            _link_vals(space_name="Badrum", space_sequence=2),
        )

        result = self._check(request)

        self.assertFalse(result["error"])
        self.assertFalse(result["contractor"])
        floor, fridge = request.component_ids
        self.assertEqual(
            result["components"],
            [
                {
                    "id": floor.id,
                    "name": "Golv",
                    "subtype_name": "Linoleum",
                    "space_name": "Kök",
                    "note": "Bucklar",
                    "outcomes": [
                        ("REMEDIED", "Åtgärdad"),
                        ("RENEWED", "Förnyad"),
                        ("NO_ACTION", "Ingen åtgärd"),
                    ],
                    "outcome": False,
                    "outcome_note": "",
                    "renewal_ncs_code": "",
                    "renewal_subtype_id": "",
                    "renewal_subtype_name": "",
                    "replacement_model_id": "",
                    "replacement_model_name": "",
                    "replacement_manufacturer": "",
                    "replacement_price": 0.0,
                    "replacement_install_price": 0.0,
                    "replacement_warranty_months": 0,
                    "replacement_serial_number": "",
                    "replacement_installation_date": "",
                    "replacement_component_id": "",
                    "actions": [],
                    "action": "",
                },
                {
                    "id": fridge.id,
                    "name": "Frys",
                    "subtype_name": "",
                    "space_name": "Badrum",
                    "note": "",
                    "outcomes": [
                        ("REPAIRED", "Reparerad"),
                        ("REPLACED", "Utbytt"),
                        ("NO_ACTION", "Ingen åtgärd"),
                    ],
                    "outcome": False,
                    "outcome_note": "",
                    "renewal_ncs_code": "",
                    "renewal_subtype_id": "",
                    "renewal_subtype_name": "",
                    "replacement_model_id": "",
                    "replacement_model_name": "",
                    "replacement_manufacturer": "",
                    "replacement_price": 0.0,
                    "replacement_install_price": 0.0,
                    "replacement_warranty_months": 0,
                    "replacement_serial_number": "",
                    "replacement_installation_date": "",
                    "replacement_component_id": "",
                    "actions": [],
                    "action": "",
                },
            ],
        )
        self.assertIs(result["actions_ok"], True)

    def test_tells_a_contractor_they_are_one(self):
        contractor = create_external_contractor_user(self.env)
        team = create_maintenance_team(self.env, member_ids=[Command.link(contractor.id)])
        request = self._request(_link_vals(), maintenance_team_id=team.id)

        result = self._check(request, contractor)

        self.assertFalse(result["error"])
        self.assertTrue(result["contractor"])

    def test_explains_a_missing_priority(self):
        request = self._request(_link_vals())
        request.with_user(self.internal_user).write({"priority_expanded": False})

        result = self._check(request)

        self.assertIn("Prioritet måste anges", result["error"])
        self.assertEqual(result["components"], [])

    def test_explains_that_nobody_is_assigned(self):
        request = self._request(_link_vals(), assign=False)

        result = self._check(request)

        self.assertIn("Ingen resurs är tilldelad", result["error"])

    def test_explains_that_the_request_is_already_done(self):
        request = self._request(_link_vals(outcome="REPAIRED"))
        self._move(request, "maintenance.stage_5")

        result = self._check(request)

        self.assertIn("redan", result["error"])

    def test_explains_that_the_request_is_archived(self):
        request = self._request(_link_vals())
        request.with_user(self.internal_user).write({"archive": True})

        result = self._check(request)

        self.assertIn("inaktivt", result["error"])

    def test_explains_that_the_user_cant_change_the_request(self):
        request = self._request(_link_vals())
        readers = self.env["res.groups"].create({"name": "Läser ärenden"})
        self.env["ir.model.access"].create(
            {
                "name": "Läser ärenden",
                "model_id": self.env.ref("maintenance.model_maintenance_request").id,
                "group_id": readers.id,
                "perm_read": True,
            }
        )
        reader = new_test_user(self.env, login="md_reader", groups="base.group_portal")
        reader.group_ids |= readers

        result = self._check(request, reader)

        self.assertIn("behörighet", result["error"])
        self.assertEqual(result["components"], [])

    def test_reregistering_a_reopened_request_credits_only_changed_work(self):
        other_user = create_internal_user(self.env)
        request = self._request(_link_vals(), _surface_vals())
        fridge = request.component_ids.filtered(lambda c: c.component_name == "Frys")
        floor = request.component_ids - fridge
        self._register(
            request,
            [
                {"id": fridge.id, "outcome": "REPAIRED", "note": "Första besöket"},
                {"id": floor.id, "outcome": "RENEWED", "note": "Första besöket"},
            ],
        )
        self._move(request, "maintenance.stage_3")

        self._register(
            request,
            [
                {"id": fridge.id, "outcome": fridge.outcome, "note": "Första besöket"},
                {"id": floor.id, "outcome": "RENEWED", "note": "Andra besöket"},
            ],
            user=other_user,
        )

        self.assertEqual(fridge.outcome_user_id, self.internal_user)
        self.assertEqual(floor.outcome_user_id, other_user)

    def test_returns_the_stored_outcomes_of_a_reopened_request(self):
        request = self._request(_link_vals())
        self._register(request, self._answers(request, "REPLACED", "Ny frys"))
        self._move(request, "maintenance.stage_3")

        result = self._check(request)

        self.assertFalse(result["error"])
        self.assertEqual(
            (result["components"][0]["outcome"], result["components"][0]["outcome_note"]),
            ("REPLACED", "Ny frys"),
        )

    def test_explains_that_the_request_has_no_components(self):
        request = self._request()

        result = self._check(request)

        self.assertIn("inga valda komponenter", result["error"])

    def test_explains_that_only_requests_with_the_room_grid_have_it(self):
        request = create_maintenance_request(self.env, space_caption="Fastighet")

        result = self._check(request)

        self.assertEqual(
            result["error"],
            "Markera som utförd finns bara för ärenden med Rum och komponenter.",
        )

    def test_unit_and_facility_requests_have_it(self):
        for make in (_unit_request, _facility_request):
            with self.subTest(make=make.__name__):
                request = self._request(
                    _link_vals(rental_id=UNIT_ID, space_id=UNIT_ID), make=make
                )

                result = self._check(request)

                self.assertFalse(result["error"])
                self.assertEqual(len(result["components"]), 1)

    def test_user_without_access_to_requests_is_refused(self):
        request = self._request(_link_vals())
        portal_user = new_test_user(
            self.env, login="portal_check_mark_done", groups="base.group_portal"
        )

        with self.assertRaises(AccessError):
            self._check(request, portal_user)


@tagged("onecore")
class TestCanMarkDone(MarkDoneCase):
    def test_saved_apartment_request_can_be_marked_done(self):
        request = self._request(_link_vals())

        self.assertTrue(request.can_mark_done)

    def test_also_without_a_resource(self):
        # The flow explains what is missing when it opens
        request = self._request(_link_vals(), assign=False)

        self.assertTrue(request.can_mark_done)

    def test_also_while_the_form_is_being_edited(self):
        request = self._request(_link_vals())

        in_form = self.env["maintenance.request"].new({}, origin=request)

        self.assertTrue(in_form.can_mark_done)

    def test_not_without_components(self):
        request = self._request()

        self.assertFalse(request.can_mark_done)

    def test_follows_components_chosen_in_the_form(self):
        request = self._request()
        in_form = self.env["maintenance.request"].new({}, origin=request)

        in_form.component_ids = [Command.create(_link_vals())]

        self.assertTrue(in_form.can_mark_done)

    def test_not_on_an_archived_request(self):
        request = self._request(_link_vals())

        request.with_user(self.internal_user).write({"archive": True})

        self.assertFalse(request.can_mark_done)

    def test_not_on_an_unsaved_request(self):
        record = self.env["maintenance.request"].new({"space_caption": "Lägenhet"})

        self.assertFalse(record.can_mark_done)

    def test_not_on_a_request_without_the_room_grid(self):
        # Its components stay, hidden
        request = self._request(_link_vals())
        request.write({"space_caption": "Fastighet"})

        self.assertTrue(request.component_ids)
        self.assertFalse(request.can_mark_done)

    def test_unit_and_facility_requests_with_components_can_be_marked_done(self):
        for make in (_unit_request, _facility_request):
            with self.subTest(make=make.__name__):
                request = self._request(_link_vals(), make=make)

                self.assertTrue(request.can_mark_done)

    def test_unit_request_without_components_cannot(self):
        self.assertFalse(self._request(make=_unit_request).can_mark_done)

    def test_not_in_done_closed_or_returned(self):
        for xml_id in (
            "maintenance.stage_5",
            "maintenance.stage_6",
            "onecore_maintenance_extension.stage_atersand",
        ):
            with self.subTest(stage=xml_id):
                request = self._request(_link_vals(outcome="REPAIRED"))

                self._move(request, xml_id)

                self.assertFalse(request.can_mark_done)


@tagged("onecore")
class TestDoneStageLookup(MarkDoneCase):
    """The Utförd stage is found by its xml id, or by its seeded name when the
    xml id is missing. Without either, the button is hidden and the flow
    refuses with a message instead of raising."""

    def _drop_done_stage_xml_id(self):
        self.env["ir.model.data"].search(
            [("module", "=", "maintenance"), ("name", "=", "stage_5")]
        ).unlink()
        self.env.registry.clear_cache()
        self.addCleanup(self.env.registry.clear_cache)

    def test_a_missing_xml_id_falls_back_to_the_name(self):
        request = self._request(_link_vals())
        self._drop_done_stage_xml_id()
        request.invalidate_recordset()

        self.assertTrue(request.can_mark_done)
        self._register(request, self._answers(request))
        self.assertEqual(request.stage_id, self.done_stage)

    def test_contractors_stay_locked_by_name_when_the_xml_id_is_missing(self):
        contractor = create_external_contractor_user(self.env)
        team = create_maintenance_team(self.env, member_ids=[Command.link(contractor.id)])
        request = self._request(
            _link_vals(outcome="REPAIRED"), maintenance_team_id=team.id
        )
        self._move(request, "maintenance.stage_5")
        self._drop_done_stage_xml_id()

        with self.assertRaisesRegex(UserError, "från Utförd"):
            request.with_user(contractor).write(
                {"stage_id": self.env.ref("maintenance.stage_3").id}
            )

    def _without_done_stage(self):
        request = self._request(_link_vals())
        self._drop_done_stage_xml_id()
        self.done_stage.name = "Klart"
        request.invalidate_recordset()
        return request

    def test_without_the_stage_the_button_is_hidden(self):
        self.assertFalse(self._without_done_stage().can_mark_done)

    def test_without_the_stage_the_check_explains_it(self):
        request = self._without_done_stage()

        result = request.with_user(self.internal_user).check_can_mark_done()

        self.assertIn("Utförd hittas inte", result["error"])
        self.assertEqual(result["components"], [])

    def test_without_the_stage_register_is_refused_with_a_message(self):
        request = self._without_done_stage()

        with self.assertRaisesRegex(UserError, "Utförd hittas inte"):
            self._register(request, self._answers(request))

        self.assertFalse(request.component_ids.filtered("outcome"))


@tagged("onecore")
class TestMarkDoneFormView(TransactionCase):
    def test_button_in_the_header_follows_can_mark_done(self):
        view = self.env.ref(
            "onecore_maintenance_extension.hr_equipment_request_view_form_extension"
        )
        arch = etree.fromstring(view.arch_db)

        widgets = arch.xpath('//widget[@name="mark_done_button"]')
        self.assertEqual(len(widgets), 1)
        self.assertEqual(widgets[0].get("invisible"), "not can_mark_done")
        self.assertEqual(len(arch.xpath('//field[@name="can_mark_done"]')), 1)

        full_arch = etree.fromstring(
            self.env["maintenance.request"].get_view(view_type="form")["arch"]
        )
        self.assertEqual(len(full_arch.xpath('//header/widget[@name="mark_done_button"]')), 1)


SUBTYPE_PARKETT = "7a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
SUBTYPE_DISKMASKIN = "5d6e7f8a-9b0c-4d1e-8f2a-3b4c5d6e7f8a"
MODEL_BOSCH = "9c8b7a6d-5e4f-4a3b-8c2d-1e0f9a8b7c6d"
MODEL_SIEMENS = "0a1b2c3d-4e5f-4a6b-9c8d-7e6f5a4b3c2d"
MODEL_ELECTROLUX = "6f5e4d3c-2b1a-4f9e-8d7c-6b5a4f3e2d1c"
SUBTYPE_MALAD = "1f2e3d4c-5b6a-4978-8695-a4b3c2d1e0f9"
SUBTYPE_KAKEL = "2a3b4c5d-6e7f-4a8b-9c0d-1e2f3a4b5c6d"
SUBTYPE_VATRUM = "3b4c5d6e-7f8a-4b9c-8d1e-2f3a4b5c6d7e"
TYPE_ID = "4c5d6e7f-8a9b-4c0d-9e2f-3a4b5c6d7e8f"


def _renewal(ncs_code="", subtype_id=False, subtype_name=""):
    return {"ncs_code": ncs_code, "subtype_id": subtype_id, "subtype_name": subtype_name}


@tagged("onecore")
class TestRegisterRenewal(MarkDoneCase):
    """Förnyad may carry a new colour and a new material."""

    def _renewed(self, request, renewal, note=""):
        [answer] = self._answers(request, "RENEWED", note)
        answer["renewal"] = renewal
        return [answer]

    def _summary(self, request, messages_before):
        new_messages = self._messages(request) - messages_before
        return new_messages.filtered(lambda m: "Utfall registrerat" in (m.body or ""))

    def test_renewed_stores_the_new_colour_and_material(self):
        request = self._request(_surface_vals())
        floor = request.component_ids
        messages_before = self._messages(request)

        self._register(
            request,
            self._renewed(
                request, _renewal(" S 1002-Y ", SUBTYPE_PARKETT, "Parkett"), "Slipat"
            ),
        )

        self.assertEqual(request.stage_id, self.done_stage)
        self.assertEqual(floor.renewal_ncs_code, "S 1002-Y")
        self.assertEqual(floor.renewal_subtype_id, SUBTYPE_PARKETT)
        self.assertEqual(floor.renewal_subtype_name, "Parkett")
        self.assertIn(
            "Golv – Linoleum (Kök):</strong> Förnyad, ny färg S 1002-Y, "
            "nytt material Parkett – Slipat",
            self._summary(request, messages_before).body,
        )

    def test_renewed_without_a_renewal_keeps_colour_and_material(self):
        request = self._request(_surface_vals())
        floor = request.component_ids
        messages_before = self._messages(request)

        self._register(request, self._answers(request, "RENEWED"))

        self.assertFalse(floor.renewal_ncs_code)
        self.assertFalse(floor.renewal_subtype_id)
        self.assertFalse(floor.renewal_subtype_name)
        body = self._summary(request, messages_before).body
        self.assertIn("Golv – Linoleum (Kök):</strong> Förnyad</li>", body)

    def test_only_the_colour_is_named_when_only_the_colour_changed(self):
        request = self._request(_surface_vals())
        messages_before = self._messages(request)

        self._register(request, self._renewed(request, _renewal("S 1002-Y")))

        self.assertIn(
            "Förnyad, ny färg S 1002-Y</li>",
            self._summary(request, messages_before).body,
        )
        self.assertFalse(request.component_ids.renewal_subtype_id)

    def test_another_outcome_clears_the_renewal(self):
        request = self._request(_surface_vals())
        floor = request.component_ids
        floor.write(
            {
                "renewal_ncs_code": "S 1002-Y",
                "renewal_subtype_id": SUBTYPE_PARKETT,
                "renewal_subtype_name": "Parkett",
            }
        )
        [answer] = self._answers(request, "REMEDIED")
        answer["renewal"] = _renewal("S 2030-Y", SUBTYPE_KAKEL, "Kakel")

        self._register(request, [answer])

        self.assertEqual(floor.outcome, "REMEDIED")
        self.assertFalse(floor.renewal_ncs_code)
        self.assertFalse(floor.renewal_subtype_id)
        self.assertFalse(floor.renewal_subtype_name)

    def test_each_surface_keeps_its_own_renewal(self):
        request = self._request(_surface_vals(), _surface_vals("comp-vagg", "Vägg"))
        floor = request.component_ids.filtered(lambda c: c.component_name == "Golv")
        wall = request.component_ids - floor

        self._register(
            request,
            [
                {
                    "id": floor.id,
                    "outcome": "RENEWED",
                    "note": "",
                    "renewal": _renewal("S 1002-Y"),
                },
                {
                    "id": wall.id,
                    "outcome": "RENEWED",
                    "note": "",
                    "renewal": _renewal("S 0502-G", SUBTYPE_VATRUM, "Våtrumsfärg"),
                },
            ],
        )

        self.assertEqual(floor.renewal_ncs_code, "S 1002-Y")
        self.assertFalse(floor.renewal_subtype_id)
        self.assertEqual(wall.renewal_ncs_code, "S 0502-G")
        self.assertEqual(wall.renewal_subtype_id, SUBTYPE_VATRUM)
        self.assertEqual(wall.renewal_subtype_name, "Våtrumsfärg")

    def test_a_colour_longer_than_15_characters_is_refused(self):
        request = self._request(_surface_vals())
        stage_before = request.stage_id

        with self.assertRaisesRegex(
            UserError, "Färgkoden för Golv – Linoleum \\(Kök\\) får vara högst 15 tecken."
        ):
            self._register(request, self._renewed(request, _renewal("S 1002-Y" * 2)))

        self.assertEqual(request.stage_id, stage_before)
        self.assertFalse(request.component_ids.outcome)
        self.assertFalse(request.component_ids.renewal_ncs_code)

    def test_a_malformed_renewal_is_read_as_no_change(self):
        for renewal in (
            "S 1002-Y",
            None,
            {"ncs_code": 1002, "subtype_id": 7, "subtype_name": ["Parkett"]},
        ):
            with self.subTest(renewal=renewal):
                request = self._request(_surface_vals())

                self._register(request, self._renewed(request, renewal))

                component = request.component_ids
                self.assertEqual(component.outcome, "RENEWED")
                self.assertFalse(component.renewal_ncs_code)
                self.assertFalse(component.renewal_subtype_id)
                self.assertFalse(component.renewal_subtype_name)

    def test_check_can_mark_done_returns_the_stored_renewal(self):
        request = self._request(_surface_vals())
        self._register(
            request,
            self._renewed(request, _renewal("S 1002-Y", SUBTYPE_PARKETT, "Parkett")),
        )
        self._move(request, "maintenance.stage_3")

        [component] = request.with_user(self.internal_user).check_can_mark_done()[
            "components"
        ]

        self.assertEqual(component["outcome"], "RENEWED")
        self.assertEqual(component["renewal_ncs_code"], "S 1002-Y")
        self.assertEqual(component["renewal_subtype_id"], SUBTYPE_PARKETT)
        self.assertEqual(component["renewal_subtype_name"], "Parkett")


@tagged("onecore")
class TestRenewalOptions(MarkDoneCase):
    """The colours and materials the Nytt ytskikt step offers, read from
    OneCore. Core is faked; nothing is written."""

    def setUp(self):
        super().setUp()
        params = self.env["ir.config_parameter"].sudo()
        params.set_param("onecore_base_url", "https://core.test")
        params.set_param("onecore_api_token", "test-token")
        self.component = {
            "id": "comp-golv",
            "ncsCode": "S 0502-Y",
            "subtype": {
                "id": SUBTYPE_MALAD,
                "subTypeName": "Målad gips",
                "typeId": TYPE_ID,
            },
        }
        self.subtypes = [
            {"id": SUBTYPE_MALAD, "subTypeName": "Målad gips", "typeId": TYPE_ID},
            {"id": SUBTYPE_VATRUM, "subTypeName": "Våtrumsfärg", "typeId": TYPE_ID},
            {"id": SUBTYPE_KAKEL, "subTypeName": "kakel", "typeId": TYPE_ID},
        ]
        self.fetch_component = self.startPatcher(
            patch.object(
                core_api.CoreApi,
                "fetch_component",
                autospec=True,
                side_effect=lambda api, component_id, **kwargs: self.component,
            )
        )
        self.fetch_subtypes = self.startPatcher(
            patch.object(
                core_api.CoreApi,
                "fetch_component_subtypes",
                autospec=True,
                side_effect=lambda api, type_id, **kwargs: self.subtypes,
            )
        )

    def _options(self, request, row, user=None):
        return request.with_user(user or self.internal_user).get_renewal_options(row.id)

    def test_returns_the_colour_and_the_other_materials_of_the_type(self):
        request = self._request(_surface_vals())

        result = self._options(request, request.component_ids)

        self.assertEqual(
            result,
            {
                "ok": True,
                "ncs_code": "S 0502-Y",
                "current_subtype": {"id": SUBTYPE_MALAD, "name": "Målad gips"},
                "subtypes": [
                    {"id": SUBTYPE_KAKEL, "name": "kakel"},
                    {"id": SUBTYPE_VATRUM, "name": "Våtrumsfärg"},
                ],
            },
        )
        [fetch] = self.fetch_component.call_args_list
        self.assertEqual(fetch.args[1], "comp-golv")
        [subtypes] = self.fetch_subtypes.call_args_list
        self.assertEqual(subtypes.args[1], TYPE_ID)

    def test_a_component_without_a_colour_gives_an_empty_one(self):
        self.component["ncsCode"] = None
        request = self._request(_surface_vals())

        result = self._options(request, request.component_ids)

        self.assertTrue(result["ok"])
        self.assertEqual(result["ncs_code"], "")

    def test_core_down_gives_not_ok_without_an_exception(self):
        for error in (
            requests.ConnectionError("down"),
            requests.HTTPError("500 Server Error"),
        ):
            with self.subTest(error=type(error).__name__):
                self.fetch_component.side_effect = error
                request = self._request(_surface_vals())

                self.assertEqual(
                    self._options(request, request.component_ids), {"ok": False}
                )

    def test_subtypes_that_cannot_be_read_give_not_ok(self):
        self.fetch_subtypes.side_effect = requests.ConnectionError("down")
        request = self._request(_surface_vals())

        self.assertEqual(self._options(request, request.component_ids), {"ok": False})

    def test_an_unexpected_answer_gives_not_ok(self):
        for component in (None, [], {"ncsCode": "S 0502-Y"}, {"subtype": "x"}):
            with self.subTest(component=component):
                self.component = component
                request = self._request(_surface_vals())

                self.assertEqual(
                    self._options(request, request.component_ids), {"ok": False}
                )

    def test_without_onecore_configured_nothing_is_called(self):
        self.env["ir.config_parameter"].sudo().set_param("onecore_base_url", False)
        request = self._request(_surface_vals())

        self.assertEqual(self._options(request, request.component_ids), {"ok": False})
        self.assertFalse(self.fetch_component.called)

    def test_a_row_of_another_request_or_equipment_is_refused(self):
        request = self._request(_surface_vals(), _link_vals())
        other = self._request(_surface_vals())
        fridge = request.component_ids.filtered(lambda c: c.category_type == "EQUIPMENT")

        for row in (other.component_ids, fridge):
            with self.subTest(row=row.component_name), self.assertRaises(UserError):
                self._options(request, row)
        self.assertFalse(self.fetch_component.called)


def _kyl_vals(**kwargs):
    return _link_vals("comp-kyl", "Kyl", **kwargs)


@tagged("onecore")
class TestOutcomeAction(MarkDoneCase):
    """The action chosen with the outcome, stored on the component row."""

    def test_outcome_text_names_the_action(self):
        request = self._request(_kyl_vals(outcome="REPLACED", outcome_action="Byte"))

        self.assertEqual(
            request.component_ids._outcome_text(), "Utbytt (Byte), ny komponent saknas"
        )

    def test_action_comes_before_the_renewal(self):
        request = self._request(
            _surface_vals(
                outcome="RENEWED",
                outcome_action="Målning",
                renewal_ncs_code="S 1002-Y",
            )
        )

        self.assertEqual(
            request.component_ids._outcome_text(), "Förnyad (Målning), ny färg S 1002-Y"
        )

    def test_outcome_text_names_the_new_component(self):
        request = self._request(
            _kyl_vals(
                outcome="REPLACED",
                outcome_action="Byte",
                replacement_model_id=MODEL_BOSCH,
                replacement_model_name="Bosch SMS4",
                replacement_serial_number="123",
                replacement_installation_date="2026-12-08",
            )
        )
        component = request.component_ids

        self.assertEqual(
            component._outcome_text(),
            "Utbytt (Byte), ny modell Bosch SMS4, serienummer 123, installerad 2026-12-08",
        )

        # As the sync cron stores core's answer
        component.write({"replacement_component_id": "c-new"})

        self.assertEqual(
            component._outcome_text(),
            "Utbytt (Byte), ny modell Bosch SMS4, serienummer 123, installerad "
            "2026-12-08, ny komponent c-new",
        )
        self.assertEqual(
            component.outcome_line,
            "Utbytt (Byte), ny modell Bosch SMS4, serienummer 123, installerad "
            "2026-12-08, ny komponent c-new",
        )

    def test_outcome_text_without_an_action_is_the_label(self):
        request = self._request(_kyl_vals(outcome="REPAIRED"))

        self.assertEqual(request.component_ids._outcome_text(), "Reparerad")

    def test_outcome_from_core_follows_the_category_type(self):
        Component = self.env["maintenance.request.component"]
        for category_type, core_outcome, expected in (
            ("EQUIPMENT", "REPAIRED", "REPAIRED"),
            ("EQUIPMENT", "REPLACED", "REPLACED"),
            ("SURFACE", "REPAIRED", "REMEDIED"),
            ("SURFACE", "REPLACED", "RENEWED"),
            ("EQUIPMENT", "NO_ACTION", False),
            ("SURFACE", "NO_ACTION", False),
            ("EQUIPMENT", "X", False),
            ("SURFACE", "X", False),
        ):
            with self.subTest(category_type=category_type, core_outcome=core_outcome):
                component = Component.new({"category_type": category_type})

                self.assertEqual(component._outcome_from_core(core_outcome), expected)

    def _registered_by_internal_user(self):
        request = self._request(_kyl_vals())
        request.component_ids.with_user(self.internal_user).write(
            {"outcome": "REPAIRED", "outcome_note": "Bytt packning"}
        )
        return request

    def test_a_new_action_moves_the_author(self):
        other_user = create_internal_user(self.env)
        request = self._registered_by_internal_user()

        request.component_ids.with_user(other_user).write({"outcome_action": "Reparation"})

        self.assertEqual(request.component_ids.outcome_action, "Reparation")
        self.assertEqual(request.component_ids.outcome_user_id, other_user)

    def test_a_new_action_leaves_the_sync_state(self):
        request = self._registered_by_internal_user()
        component = request.component_ids
        component.sudo().write({"sync_state": "synced"})

        component.with_user(self.internal_user).write({"outcome_action": "Reparation"})

        self.assertEqual(component.sync_state, "synced")

    def test_a_new_outcome_without_an_action_clears_the_action(self):
        request = self._request(_kyl_vals(outcome="REPLACED", outcome_action="Byte"))
        component = request.component_ids

        component.with_user(self.internal_user).write({"outcome": "NO_ACTION"})

        self.assertFalse(component.outcome_action)
        self.assertEqual(component._outcome_text(), "Ingen åtgärd")

    def test_a_new_outcome_with_an_action_keeps_that_action(self):
        request = self._request(_kyl_vals(outcome="REPLACED", outcome_action="Byte"))
        component = request.component_ids

        component.with_user(self.internal_user).write(
            {"outcome": "REPAIRED", "outcome_action": "Reparation"}
        )

        self.assertEqual(component.outcome_action, "Reparation")
        self.assertEqual(component._outcome_text(), "Reparerad (Reparation)")

    def test_the_same_outcome_again_keeps_the_action(self):
        request = self._request(_kyl_vals(outcome="REPLACED", outcome_action="Byte"))
        component = request.component_ids

        component.with_user(self.internal_user).write({"outcome": "REPLACED"})

        self.assertEqual(component.outcome_action, "Byte")
        self.assertEqual(component._outcome_text(), "Utbytt (Byte), ny komponent saknas")


@tagged("onecore")
class TestOutcomeLine(MarkDoneCase):
    """The line under the component in Ärendebeskrivning."""

    def test_outcome_with_action_and_note(self):
        request = self._request(
            _kyl_vals(outcome="REPLACED", outcome_action="Byte", outcome_note="Bytte kyl")
        )

        self.assertEqual(
            request.component_ids.outcome_line,
            "Utbytt (Byte), ny komponent saknas · Bytte kyl",
        )

    def test_outcome_without_an_action(self):
        request = self._request(_kyl_vals(outcome="REPLACED", outcome_note="Bytte kyl"))

        self.assertEqual(
            request.component_ids.outcome_line, "Utbytt, ny komponent saknas · Bytte kyl"
        )

    def test_no_outcome_gives_no_line(self):
        request = self._request(_kyl_vals())

        self.assertIs(request.component_ids.outcome_line, False)


def _actions(component_id, *action_outcomes, with_outcomes=True):
    entry = {
        "componentId": component_id,
        "actions": [name for name, _outcome in action_outcomes],
    }
    if with_outcomes:
        entry["actionOutcomes"] = [
            {"name": name, "outcome": outcome} for name, outcome in action_outcomes
        ]
    return entry


def _http_error(status_code):
    response = requests.Response()
    response.status_code = status_code
    return requests.HTTPError(f"{status_code} Client Error", response=response)


KYL_ACTIONS = _actions(
    "comp-kyl",
    ("Byte", "REPLACED"),
    ("Installation", "REPAIRED"),
    ("Reparation", "REPAIRED"),
)


class ComponentActionsCase(MarkDoneCase):
    """OneCore configured, its action lists faked."""

    def setUp(self):
        super().setUp()
        params = self.env["ir.config_parameter"].sudo()
        params.set_param("onecore_base_url", "https://core.test")
        params.set_param("onecore_api_token", "test-token")
        self.actions = [KYL_ACTIONS]
        self.fetch_actions = self.startPatcher(
            patch.object(
                core_api.CoreApi,
                "fetch_component_actions",
                autospec=True,
                side_effect=lambda api, component_ids, **kwargs: self.actions,
            )
        )


@tagged("onecore")
class TestCheckCanMarkDoneActions(ComponentActionsCase):
    """check_can_mark_done reads the actions once when the dialog opens."""

    def _check(self, request):
        return request.with_user(self.internal_user).check_can_mark_done()

    @staticmethod
    def _offered(component):
        return [list(action) for action in component["actions"]]

    def test_offers_core_actions_with_their_outcome(self):
        request = self._request(_kyl_vals())

        result = self._check(request)

        [component] = result["components"]
        self.assertEqual(
            self._offered(component),
            [
                ["Byte", "REPLACED", "Utbytt"],
                ["Installation", "REPAIRED", "Reparerad"],
                ["Reparation", "REPAIRED", "Reparerad"],
            ],
        )
        self.assertEqual(component["action"], "")
        self.assertIs(result["actions_ok"], True)
        [fetch] = self.fetch_actions.call_args_list
        self.assertEqual(list(fetch.args[1]), ["comp-kyl"])
        self.assertEqual(fetch.kwargs["timeout"], (2, 3))

    def test_core_down_gives_no_actions_and_today_outcomes(self):
        for error in (
            requests.ConnectionError("down"),
            requests.HTTPError("500 Server Error"),
            requests.Timeout("slow"),
            _http_error(404),
        ):
            with self.subTest(error=type(error).__name__):
                self.fetch_actions.side_effect = error
                request = self._request(_kyl_vals())

                result = self._check(request)

                [component] = result["components"]
                self.assertEqual(component["actions"], [])
                self.assertIs(result["actions_ok"], False)
                self.assertFalse(result["error"])
                self.assertEqual(
                    component["outcomes"],
                    [
                        ("REPAIRED", "Reparerad"),
                        ("REPLACED", "Utbytt"),
                        ("NO_ACTION", "Ingen åtgärd"),
                    ],
                )

    def test_actions_without_outcomes_are_not_offered(self):
        self.actions = [
            _actions(
                "comp-kyl",
                ("Byte", "REPLACED"),
                ("Reparation", "REPAIRED"),
                with_outcomes=False,
            )
        ]
        request = self._request(_kyl_vals())

        result = self._check(request)

        self.assertEqual(result["components"][0]["actions"], [])
        self.assertIs(result["actions_ok"], True)

    def test_without_onecore_configured_nothing_is_called(self):
        self.env["ir.config_parameter"].sudo().set_param("onecore_base_url", False)
        request = self._request(_kyl_vals())

        result = self._check(request)

        self.assertFalse(self.fetch_actions.called)
        self.assertEqual(result["components"][0]["actions"], [])
        self.assertIs(result["actions_ok"], True)

    def test_surface_actions_get_surface_outcomes(self):
        self.actions = [
            _actions("comp-golv", ("Läggning", "REPLACED"), ("Reparation", "REPAIRED"))
        ]
        request = self._request(_surface_vals())

        result = self._check(request)

        self.assertEqual(
            self._offered(result["components"][0]),
            [["Läggning", "RENEWED", "Förnyad"], ["Reparation", "REMEDIED", "Åtgärdad"]],
        )

    def test_no_action_entries_are_dropped(self):
        self.actions = [
            _actions("comp-kyl", ("Byte", "REPLACED"), ("Besiktning", "NO_ACTION"))
        ]
        request = self._request(_kyl_vals())

        result = self._check(request)

        self.assertEqual(
            self._offered(result["components"][0]), [["Byte", "REPLACED", "Utbytt"]]
        )


@tagged("onecore")
class TestRegisterAction(ComponentActionsCase):
    """At Spara the chosen action is checked against core; the outcome
    saves whatever core answers."""

    def _with_action(self, request, outcome, action, note=""):
        [answer] = self._answers(request, outcome, note)
        answer["action"] = action
        return [answer]

    def _summary(self, request, messages_before):
        new_messages = self._messages(request) - messages_before
        return new_messages.filtered(lambda m: "Utfall registrerat" in (m.body or ""))

    def test_offered_action_is_stored_and_named_in_the_chatter(self):
        request = self._request(_kyl_vals())
        messages_before = self._messages(request)

        self._register(request, self._with_action(request, "REPLACED", "Byte"))

        component = request.component_ids
        self.assertEqual(request.stage_id, self.done_stage)
        self.assertEqual(component.outcome, "REPLACED")
        self.assertEqual(component.outcome_action, "Byte")
        self.assertIn(
            "Kyl (Kök):</strong> Utbytt (Byte), ny komponent saknas</li>",
            self._summary(request, messages_before).body,
        )
        self.assertEqual(self.fetch_actions.call_count, 1)

    def test_core_outcome_of_the_action_wins(self):
        request = self._request(_kyl_vals())

        self._register(request, self._with_action(request, "REPAIRED", "Byte"))

        self.assertEqual(request.component_ids.outcome, "REPLACED")
        self.assertEqual(request.component_ids.outcome_action, "Byte")

    def test_action_not_offered_is_dropped(self):
        request = self._request(_kyl_vals())

        self._register(request, self._with_action(request, "REPAIRED", "Slipning"))

        self.assertEqual(request.stage_id, self.done_stage)
        self.assertEqual(request.component_ids.outcome, "REPAIRED")
        self.assertFalse(request.component_ids.outcome_action)

    def test_core_down_at_save_keeps_the_outcome_and_the_action(self):
        for error in (requests.ConnectionError("down"), _http_error(404)):
            with self.subTest(error=str(error)):
                self.fetch_actions.side_effect = error
                request = self._request(_kyl_vals())
                messages_before = self._messages(request)

                self._register(request, self._with_action(request, "REPLACED", "Byte"))

                self.assertEqual(request.stage_id, self.done_stage)
                self.assertEqual(request.component_ids.outcome, "REPLACED")
                self.assertEqual(request.component_ids.outcome_action, "Byte")
                self.assertIn(
                    "Kyl (Kök):</strong> Utbytt (Byte), ny komponent saknas</li>",
                    self._summary(request, messages_before).body,
                )

    def test_two_components_each_keep_their_own_action(self):
        self.actions = [
            KYL_ACTIONS,
            _actions("comp-frys", ("Byte", "REPLACED"), ("Reparation", "REPAIRED")),
        ]
        request = self._request(_kyl_vals(), _link_vals())
        kyl = request.component_ids.filtered(lambda c: c.component_name == "Kyl")
        frys = request.component_ids - kyl
        messages_before = self._messages(request)

        self._register(
            request,
            [
                {"id": kyl.id, "outcome": "REPLACED", "note": "", "action": "Byte"},
                {"id": frys.id, "outcome": "REPAIRED", "note": "", "action": "Reparation"},
            ],
        )

        self.assertEqual((kyl.outcome, kyl.outcome_action), ("REPLACED", "Byte"))
        self.assertEqual((frys.outcome, frys.outcome_action), ("REPAIRED", "Reparation"))
        body = self._summary(request, messages_before).body
        self.assertIn("Kyl (Kök):</strong> Utbytt (Byte), ny komponent saknas</li>", body)
        self.assertIn("Frys (Kök):</strong> Reparerad (Reparation)</li>", body)
        self.assertEqual(self.fetch_actions.call_count, 1)

    def test_surface_action_renews_with_the_new_colour_and_material(self):
        self.actions = [
            _actions("comp-golv", ("Läggning", "REPLACED"), ("Reparation", "REPAIRED"))
        ]
        request = self._request(_surface_vals())
        floor = request.component_ids
        messages_before = self._messages(request)
        [answer] = self._with_action(request, "RENEWED", "Läggning")
        answer["renewal"] = _renewal("S 1002-Y", SUBTYPE_PARKETT, "Parkett")

        self._register(request, [answer])

        self.assertEqual(floor.outcome, "RENEWED")
        self.assertEqual(floor.outcome_action, "Läggning")
        self.assertEqual(floor.renewal_ncs_code, "S 1002-Y")
        self.assertEqual(floor.renewal_subtype_id, SUBTYPE_PARKETT)
        self.assertEqual(floor.renewal_subtype_name, "Parkett")
        self.assertIn(
            "Golv – Linoleum (Kök):</strong> Förnyad (Läggning), ny färg S 1002-Y, "
            "nytt material Parkett</li>",
            self._summary(request, messages_before).body,
        )

    def _contractor_request(self, *link_vals):
        contractor = create_external_contractor_user(self.env)
        team = create_maintenance_team(self.env, member_ids=[Command.link(contractor.id)])
        return contractor, self._request(*link_vals, maintenance_team_id=team.id)

    def test_contractor_registers_an_action(self):
        contractor, request = self._contractor_request(_kyl_vals())
        messages_before = self._messages(request)

        self._register(
            request, self._with_action(request, "REPAIRED", "Byte"), user=contractor
        )

        component = request.component_ids
        self.assertEqual(request.stage_id, self.done_stage)
        self.assertEqual(component.outcome, "REPLACED")
        self.assertEqual(component.outcome_action, "Byte")
        self.assertEqual(component.outcome_user_id, contractor)
        self.assertIn(
            "Kyl (Kök):</strong> Utbytt (Byte), ny komponent saknas</li>",
            self._summary(request, messages_before).body,
        )

    def test_without_an_action_core_is_not_called(self):
        request = self._request(_kyl_vals())

        self._register(request, self._answers(request, "REPAIRED"))

        self.assertEqual(request.stage_id, self.done_stage)
        self.assertFalse(self.fetch_actions.called)

    def test_reopened_request_saved_without_an_action_clears_it(self):
        request = self._request(_kyl_vals())
        self._register(request, self._with_action(request, "REPLACED", "Byte"))
        self.assertEqual(request.component_ids.outcome_action, "Byte")
        self._move(request, "maintenance.stage_3")

        self._register(request, self._answers(request, "REPLACED"))

        self.assertEqual(request.component_ids.outcome, "REPLACED")
        self.assertFalse(request.component_ids.outcome_action)

    def test_an_action_of_the_wrong_type_is_ignored(self):
        request = self._request(_kyl_vals())

        self._register(request, self._with_action(request, "REPAIRED", 5))

        self.assertEqual(request.stage_id, self.done_stage)
        self.assertEqual(request.component_ids.outcome, "REPAIRED")
        self.assertFalse(request.component_ids.outcome_action)


@tagged("onecore")
class TestMalformedComponentActions(MarkDoneCase):
    """Core answers, but not with a list of action lists. The real
    fetch_component_actions runs; only its HTTP read is faked."""

    def setUp(self):
        super().setUp()
        params = self.env["ir.config_parameter"].sudo()
        params.set_param("onecore_base_url", "https://core.test")
        params.set_param("onecore_api_token", "test-token")
        self.content = None
        self.get_json = self.startPatcher(
            patch.object(
                core_api.CoreApi,
                "_get_json",
                autospec=True,
                side_effect=lambda api, url, **kwargs: self.content,
            )
        )

    def _check(self, request):
        return request.with_user(self.internal_user).check_can_mark_done()

    def test_content_that_is_not_a_list_gives_not_ok(self):
        for content in ({"componentId": "comp-kyl"}, "Byte", 5):
            with self.subTest(content=content):
                self.content = content
                request = self._request(_kyl_vals())

                result = self._check(request)

                self.assertFalse(result["error"])
                self.assertEqual(result["components"][0]["actions"], [])
                self.assertIs(result["actions_ok"], False)

    def test_entries_without_a_component_id_offer_nothing(self):
        entry = dict(KYL_ACTIONS)
        del entry["componentId"]
        self.content = [entry, {**KYL_ACTIONS, "componentId": 5}]
        request = self._request(_kyl_vals())

        result = self._check(request)

        self.assertEqual(result["components"][0]["actions"], [])
        self.assertIs(result["actions_ok"], True)

    def test_content_that_is_not_a_list_at_save_keeps_the_action(self):
        self.content = {"componentId": "comp-kyl"}
        request = self._request(_kyl_vals())
        [answer] = self._answers(request, "REPLACED")
        answer["action"] = "Byte"

        self._register(request, [answer])

        self.assertEqual(request.stage_id, self.done_stage)
        self.assertEqual(request.component_ids.outcome, "REPLACED")
        self.assertEqual(request.component_ids.outcome_action, "Byte")


def _replacement(
    model_id=MODEL_BOSCH,
    model_name="Bosch SMS4",
    serial_number="123",
    installation_date="2026-12-08",
):
    return {
        "model_id": model_id,
        "model_name": model_name,
        "serial_number": serial_number,
        "installation_date": installation_date,
    }


@tagged("onecore")
class TestRegisterReplacement(ComponentActionsCase):
    """Utbytt carries the new component's model, serial number and
    installation date."""

    def _replaced(self, request, replacement, outcome="REPLACED", action=None):
        [answer] = self._answers(request, outcome)
        answer["replacement"] = replacement
        if action:
            answer["action"] = action
        return [answer]

    def _summary(self, request, messages_before):
        new_messages = self._messages(request) - messages_before
        return new_messages.filtered(lambda m: "Utfall registrerat" in (m.body or ""))

    def _assert_no_replacement(self, component):
        self.assertFalse(component.replacement_model_id)
        self.assertFalse(component.replacement_model_name)
        self.assertFalse(component.replacement_serial_number)
        self.assertFalse(component.replacement_installation_date)

    def test_replaced_stores_the_new_component(self):
        request = self._request(_kyl_vals())
        component = request.component_ids
        messages_before = self._messages(request)

        self._register(
            request,
            self._replaced(
                request,
                _replacement(
                    model_name=" Bosch SMS4 ",
                    serial_number=" 123 ",
                    installation_date="2026-12-08",
                ),
            ),
        )

        self.assertEqual(request.stage_id, self.done_stage)
        self.assertEqual(component.outcome, "REPLACED")
        self.assertEqual(component.replacement_model_id, MODEL_BOSCH)
        self.assertEqual(component.replacement_model_name, "Bosch SMS4")
        self.assertEqual(component.replacement_serial_number, "123")
        self.assertEqual(component.replacement_installation_date, date(2026, 12, 8))
        self.assertFalse(component.replacement_component_id)
        self.assertEqual(component.sync_state, "pending")
        self.assertIn(
            "Kyl (Kök):</strong> Utbytt, ny modell Bosch SMS4, serienummer 123, "
            "installerad 2026-12-08</li>",
            self._summary(request, messages_before).body,
        )

    def test_the_action_byte_gets_the_new_component_too(self):
        request = self._request(_kyl_vals())
        component = request.component_ids

        self._register(
            request, self._replaced(request, _replacement(), "REPAIRED", action="Byte")
        )

        self.assertEqual(component.outcome, "REPLACED")
        self.assertEqual(component.outcome_action, "Byte")
        self.assertEqual(component.replacement_model_id, MODEL_BOSCH)
        self.assertEqual(component.sync_state, "pending")

    def test_replaced_without_a_new_component_is_saved_and_not_sent(self):
        request = self._request(_kyl_vals())
        component = request.component_ids
        messages_before = self._messages(request)

        self._register(request, self._answers(request, "REPLACED"))

        self.assertEqual(request.stage_id, self.done_stage)
        self.assertEqual(component.outcome, "REPLACED")
        self._assert_no_replacement(component)
        self.assertFalse(component.sync_state)
        self.assertIn(
            "Kyl (Kök):</strong> Utbytt, ny komponent saknas</li>",
            self._summary(request, messages_before).body,
        )

    def test_another_outcome_clears_the_new_component(self):
        request = self._request(_kyl_vals())
        component = request.component_ids
        self._register(request, self._replaced(request, _replacement()))
        self.assertEqual(component.replacement_model_id, MODEL_BOSCH)
        self._move(request, "maintenance.stage_3")

        self._register(request, self._replaced(request, _replacement(), "REPAIRED"))

        self.assertEqual(component.outcome, "REPAIRED")
        self._assert_no_replacement(component)

    def test_a_model_id_that_is_not_a_uuid_is_refused(self):
        request = self._request(_kyl_vals())
        stage_before = request.stage_id

        with self.assertRaises(UserError) as refused:
            self._register(
                request, self._replaced(request, _replacement(model_id="abc"))
            )

        self.assertEqual(
            refused.exception.args[0],
            "Modellen för Kyl (Kök) kunde inte läsas. Välj modellen igen.",
        )
        self.env.invalidate_all()
        self.assertEqual(request.stage_id, stage_before)
        self.assertFalse(request.component_ids.outcome)
        self._assert_no_replacement(request.component_ids)

    def test_a_model_without_a_name_or_a_valid_date_is_refused(self):
        for replacement in (
            _replacement(model_name=""),
            _replacement(installation_date=""),
            _replacement(installation_date="2099-01-01"),
            _replacement(installation_date="8/12"),
        ):
            with self.subTest(replacement=replacement):
                request = self._request(_kyl_vals())
                stage_before = request.stage_id

                with self.assertRaises(UserError) as refused:
                    self._register(request, self._replaced(request, replacement))

                self.assertIn("Kyl (Kök)", refused.exception.args[0])
                self.env.invalidate_all()
                self.assertEqual(request.stage_id, stage_before)
                self.assertFalse(request.component_ids.outcome)

    def test_a_malformed_replacement_is_read_as_none(self):
        for replacement in ("x", None, ["abc"]):
            with self.subTest(replacement=replacement):
                request = self._request(_kyl_vals())

                self._register(request, self._replaced(request, replacement))

                component = request.component_ids
                self.assertEqual(request.stage_id, self.done_stage)
                self.assertEqual(component.outcome, "REPLACED")
                self._assert_no_replacement(component)
                self.assertFalse(component.sync_state)

    def test_a_replacement_already_in_onecore_keeps_its_model(self):
        request = self._request(_kyl_vals())
        component = request.component_ids
        self._register(request, self._replaced(request, _replacement()))
        # As the sync cron stores core's answer
        component.write({"sync_state": "synced", "replacement_component_id": "c-new"})
        self._move(request, "maintenance.stage_3")

        self._register(
            request,
            self._replaced(
                request,
                _replacement(MODEL_SIEMENS, "Siemens SN23", "999", "2026-12-01"),
            ),
        )

        self.assertEqual(component.outcome, "REPLACED")
        self.assertEqual(component.replacement_model_id, MODEL_BOSCH)
        self.assertEqual(component.replacement_model_name, "Bosch SMS4")
        self.assertEqual(component.replacement_serial_number, "123")
        self.assertEqual(component.replacement_installation_date, date(2026, 12, 8))
        self.assertEqual(component.replacement_component_id, "c-new")
        self.assertEqual(component.sync_state, "synced")

    def test_a_replacement_already_in_onecore_cannot_get_another_outcome(self):
        request = self._request(_kyl_vals())
        component = request.component_ids
        self._register(request, self._replaced(request, _replacement()))
        # As the sync cron stores core's answer
        component.write({"sync_state": "synced", "replacement_component_id": "c-new"})
        self._move(request, "maintenance.stage_3")
        stage_before = request.stage_id

        with self.assertRaises(UserError) as refused:
            self._register(request, self._replaced(request, None, "REPAIRED"))

        self.assertIn(f"od-{request.id}", refused.exception.args[0])
        self.assertIn("Kyl (Kök)", refused.exception.args[0])
        self.assertIn("OneCore", refused.exception.args[0])
        self.env.invalidate_all()
        self.assertEqual(request.stage_id, stage_before)
        self.assertEqual(component.outcome, "REPLACED")
        self.assertEqual(component.replacement_model_id, MODEL_BOSCH)
        self.assertEqual(component.replacement_component_id, "c-new")
        self.assertEqual(component.sync_state, "synced")

    def test_contractor_registers_a_replacement(self):
        contractor = create_external_contractor_user(self.env)
        team = create_maintenance_team(self.env, member_ids=[Command.link(contractor.id)])
        request = self._request(_kyl_vals(), maintenance_team_id=team.id)

        self._register(
            request, self._replaced(request, _replacement()), user=contractor
        )

        component = request.component_ids
        self.assertEqual(request.stage_id, self.done_stage)
        self.assertEqual(component.replacement_model_id, MODEL_BOSCH)
        self.assertEqual(component.outcome_user_id, contractor)
        self.assertEqual(component.sync_state, "pending")

    def test_each_component_keeps_its_own_new_model(self):
        request = self._request(_kyl_vals(), _link_vals())
        kyl = request.component_ids.filtered(lambda c: c.component_name == "Kyl")
        frys = request.component_ids - kyl

        self._register(
            request,
            [
                {
                    "id": kyl.id,
                    "outcome": "REPLACED",
                    "note": "",
                    "replacement": _replacement(),
                },
                {
                    "id": frys.id,
                    "outcome": "REPLACED",
                    "note": "",
                    "replacement": _replacement(
                        MODEL_ELECTROLUX, "Electrolux LRT", "", "2026-12-07"
                    ),
                },
            ],
        )

        self.assertEqual(
            (
                kyl.replacement_model_id,
                kyl.replacement_model_name,
                kyl.replacement_serial_number,
                kyl.replacement_installation_date,
            ),
            (MODEL_BOSCH, "Bosch SMS4", "123", date(2026, 12, 8)),
        )
        self.assertEqual(
            (
                frys.replacement_model_id,
                frys.replacement_model_name,
                frys.replacement_serial_number,
                frys.replacement_installation_date,
            ),
            (MODEL_ELECTROLUX, "Electrolux LRT", False, date(2026, 12, 7)),
        )

    def test_check_can_mark_done_returns_the_stored_replacement(self):
        request = self._request(_kyl_vals())
        self._register(request, self._replaced(request, _replacement()))
        request.component_ids.write({"replacement_component_id": "c-new"})
        self._move(request, "maintenance.stage_3")

        [component] = request.with_user(self.internal_user).check_can_mark_done()[
            "components"
        ]

        self.assertEqual(component["outcome"], "REPLACED")
        self.assertEqual(component["replacement_model_id"], MODEL_BOSCH)
        self.assertEqual(component["replacement_model_name"], "Bosch SMS4")
        self.assertEqual(component["replacement_serial_number"], "123")
        self.assertEqual(component["replacement_installation_date"], "2026-12-08")
        self.assertEqual(component["replacement_component_id"], "c-new")


def _new_model(**overrides):
    """A replacement with a model written in the step: no model id."""
    replacement = {
        "model_id": False,
        "model_name": " Bosch SMS6 ",
        "manufacturer": " Bosch ",
        "price": 8990,
        "install_price": 1200,
        "warranty_months": 24,
        "serial_number": "123",
        "installation_date": "2026-12-08",
    }
    replacement.update(overrides)
    return replacement


# The labels the missing-fields message uses, keyed by the RPC key
NEW_MODEL_LABELS = {
    "manufacturer": "tillverkare",
    "price": "pris",
    "install_price": "installationspris",
    "warranty_months": "garantitid",
}


@tagged("onecore")
class TestRegisterNewModel(ComponentActionsCase):
    """Utbytt with a new model written in the step: its name, manufacturer,
    prices and warranty, sent without a model id."""

    def _replaced(self, request, replacement):
        [answer] = self._answers(request, "REPLACED")
        answer["replacement"] = replacement
        return [answer]

    def _summary(self, request, messages_before):
        new_messages = self._messages(request) - messages_before
        return new_messages.filtered(lambda m: "Utfall registrerat" in (m.body or ""))

    def _new_model_of(self, component):
        return (
            component.replacement_model_id,
            component.replacement_model_name,
            component.replacement_manufacturer,
            component.replacement_price,
            component.replacement_install_price,
            component.replacement_warranty_months,
            component.replacement_serial_number,
            component.replacement_installation_date,
        )

    def _assert_refused(self, request, replacement):
        """The UserError's message; nothing was saved."""
        stage_before = request.stage_id
        with self.assertRaises(UserError) as refused:
            self._register(request, self._replaced(request, replacement))
        self.env.invalidate_all()
        self.assertEqual(request.stage_id, stage_before)
        self.assertFalse(request.component_ids.outcome)
        self.assertFalse(request.component_ids.replacement_model_name)
        return refused.exception.args[0]

    def test_a_written_model_is_stored_and_queued(self):
        request = self._request(_kyl_vals())
        component = request.component_ids
        messages_before = self._messages(request)

        self._register(request, self._replaced(request, _new_model()))

        self.assertEqual(request.stage_id, self.done_stage)
        self.assertEqual(component.outcome, "REPLACED")
        self.assertEqual(
            self._new_model_of(component),
            (False, "Bosch SMS6", "Bosch", 8990.0, 1200.0, 24, "123", date(2026, 12, 8)),
        )
        self.assertEqual(component.sync_state, "pending")
        self.assertIn(
            "Kyl (Kök):</strong> Utbytt, ny modell Bosch SMS6 (ny), tillverkare Bosch, "
            "pris 8 990 kr, installationspris 1 200 kr, garanti 24 mån, serienummer "
            "123, installerad 2026-12-08</li>",
            self._summary(request, messages_before).body,
        )

    def test_a_written_model_without_a_value_is_refused(self):
        bad_values = {
            "manufacturer": (None, "", "   ", True, 5),
            "price": (None, "", "abc", True),
            "install_price": (None, "", "abc", True),
            "warranty_months": (None, "", "abc", True),
        }
        absent = object()
        for key, values in bad_values.items():
            for value in (absent, *values):
                with self.subTest(key=key, value=value):
                    request = self._request(_kyl_vals())
                    replacement = _new_model()
                    if value is absent:
                        del replacement[key]
                    else:
                        replacement[key] = value

                    message = self._assert_refused(request, replacement)

                    self.assertIn(
                        "Uppgifter saknas för den nya modellen till Kyl (Kök): "
                        f"{NEW_MODEL_LABELS[key]}.",
                        message,
                    )
                    self.assertIn(f"od-{request.id}", message)

    def test_every_missing_value_is_named(self):
        request = self._request(_kyl_vals())
        replacement = {
            "model_id": False,
            "model_name": "Bosch SMS6",
            "installation_date": "2026-12-08",
        }

        message = self._assert_refused(request, replacement)

        self.assertIn(
            "Uppgifter saknas för den nya modellen till Kyl (Kök): tillverkare, pris, "
            "installationspris, garantitid.",
            message,
        )
        self.assertIn(f"od-{request.id}", message)

    def test_a_negative_price_is_refused_with_its_own_message(self):
        for key, label in (("price", "pris"), ("install_price", "installationspris")):
            with self.subTest(key=key):
                request = self._request(_kyl_vals())

                message = self._assert_refused(request, _new_model(**{key: -1}))

                self.assertIn("Kyl (Kök)", message)
                self.assertIn(label, message.lower())
                self.assertIn("0 eller högre", message)
                self.assertNotIn("Uppgifter saknas", message)

    def test_a_warranty_that_is_not_whole_months_is_refused(self):
        for months in (1.5, -1):
            with self.subTest(months=months):
                request = self._request(_kyl_vals())

                message = self._assert_refused(
                    request, _new_model(warranty_months=months)
                )

                self.assertIn(
                    "Garantitiden för Kyl (Kök) anges i hela månader, 0 eller fler.",
                    message,
                )

    def test_numbers_too_large_to_store_are_refused(self):
        for key, label in (("warranty_months", "Garantitiden"), ("price", "Priset")):
            with self.subTest(key=key):
                request = self._request(_kyl_vals())

                message = self._assert_refused(request, _new_model(**{key: 10**400}))

                self.assertIn(f"{label} för Kyl (Kök)", message)
                self.assertIn("får vara högst 2 147 483 647", message)

    def test_a_price_that_is_not_finite_is_refused(self):
        for value in (float("inf"), float("nan")):
            with self.subTest(value=value):
                request = self._request(_kyl_vals())

                message = self._assert_refused(request, _new_model(price=value))

                self.assertIn("Kyl (Kök)", message)
                self.assertIn("pris", message.lower())

    def test_zero_prices_and_warranty_and_whole_float_months_are_saved(self):
        for price, install_price, months, stored_months in (
            (0, 0, 0, 0),
            (0.0, 499.5, 24.0, 24),
        ):
            with self.subTest(months=months):
                request = self._request(_kyl_vals())
                component = request.component_ids

                self._register(
                    request,
                    self._replaced(
                        request,
                        _new_model(
                            price=price, install_price=install_price, warranty_months=months
                        ),
                    ),
                )

                self.assertEqual(request.stage_id, self.done_stage)
                self.assertEqual(component.replacement_price, price)
                self.assertEqual(component.replacement_install_price, install_price)
                self.assertEqual(component.replacement_warranty_months, stored_months)
                self.assertEqual(component.sync_state, "pending")

    def test_an_existing_model_stores_no_new_model_details(self):
        request = self._request(_kyl_vals())
        component = request.component_ids

        self._register(
            request,
            self._replaced(
                request,
                _new_model(model_id=MODEL_BOSCH, model_name="Bosch SMS4"),
            ),
        )

        self.assertEqual(
            self._new_model_of(component),
            (MODEL_BOSCH, "Bosch SMS4", False, 0.0, 0.0, 0, "123", date(2026, 12, 8)),
        )
        self.assertEqual(component.sync_state, "pending")

    def test_a_replacement_already_in_onecore_keeps_its_written_model(self):
        request = self._request(_kyl_vals())
        component = request.component_ids
        self._register(request, self._replaced(request, _new_model()))
        # As the sync cron stores core's answer
        component.write({"sync_state": "synced", "replacement_component_id": "c-new"})
        self._move(request, "maintenance.stage_3")

        self._register(
            request,
            self._replaced(
                request,
                _new_model(
                    model_name="Siemens SN23",
                    manufacturer="Siemens",
                    price=100,
                    install_price=50,
                    warranty_months=12,
                    serial_number="999",
                    installation_date="2026-12-01",
                ),
            ),
        )

        self.assertEqual(request.stage_id, self.done_stage)
        self.assertEqual(
            self._new_model_of(component),
            (False, "Bosch SMS6", "Bosch", 8990.0, 1200.0, 24, "123", date(2026, 12, 8)),
        )
        self.assertEqual(component.replacement_component_id, "c-new")
        self.assertEqual(component.sync_state, "synced")

    def test_contractor_registers_a_written_model(self):
        contractor = create_external_contractor_user(self.env)
        team = create_maintenance_team(self.env, member_ids=[Command.link(contractor.id)])
        request = self._request(_kyl_vals(), maintenance_team_id=team.id)

        self._register(request, self._replaced(request, _new_model()), user=contractor)

        component = request.component_ids
        self.assertEqual(request.stage_id, self.done_stage)
        self.assertEqual(
            self._new_model_of(component),
            (False, "Bosch SMS6", "Bosch", 8990.0, 1200.0, 24, "123", date(2026, 12, 8)),
        )
        self.assertEqual(component.outcome_user_id, contractor)
        self.assertEqual(component.sync_state, "pending")

    def test_check_can_mark_done_returns_the_written_model(self):
        request = self._request(_kyl_vals())
        self._register(request, self._replaced(request, _new_model()))
        self._move(request, "maintenance.stage_3")

        [component] = request.with_user(self.internal_user).check_can_mark_done()[
            "components"
        ]

        self.assertEqual(component["replacement_model_id"], "")
        self.assertEqual(component["replacement_model_name"], "Bosch SMS6")
        self.assertEqual(component["replacement_manufacturer"], "Bosch")
        self.assertEqual(component["replacement_price"], 8990.0)
        self.assertEqual(component["replacement_install_price"], 1200.0)
        self.assertEqual(component["replacement_warranty_months"], 24)
        self.assertIs(type(component["replacement_warranty_months"]), int)


@tagged("onecore")
class TestReplacementOptions(MarkDoneCase):
    """The models the Ny komponent step offers: models of the old
    component's subtype, searched in OneCore. Core is faked; nothing is
    written."""

    def setUp(self):
        super().setUp()
        params = self.env["ir.config_parameter"].sudo()
        params.set_param("onecore_base_url", "https://core.test")
        params.set_param("onecore_api_token", "test-token")
        self.component = {
            "id": "comp-kyl",
            "subtype": {
                "id": SUBTYPE_DISKMASKIN,
                "subTypeName": "Diskmaskin",
                "typeId": TYPE_ID,
            },
        }
        self.models = [
            {"id": MODEL_SIEMENS, "modelName": "SMS2", "manufacturer": "Siemens"},
            {"id": MODEL_BOSCH, "modelName": "SMS4", "manufacturer": "Bosch"},
        ]
        self.fetch_component = self.startPatcher(
            patch.object(
                core_api.CoreApi,
                "fetch_component",
                autospec=True,
                side_effect=lambda api, component_id, **kwargs: self.component,
            )
        )
        self.fetch_models = self.startPatcher(
            patch.object(
                core_api.CoreApi,
                "fetch_component_models",
                autospec=True,
                side_effect=lambda api, *args, **kwargs: self.models,
            )
        )

    def _options(self, request, row_id, search_text=None, user=None):
        records = request.with_user(user or self.internal_user)
        if search_text is None:
            return records.get_replacement_options(row_id)
        return records.get_replacement_options(row_id, search_text)

    def _models_call(self):
        """The arguments of the one models search, by parameter name."""
        [models_call] = self.fetch_models.call_args_list
        bound = inspect.signature(core_api.CoreApi.fetch_component_models).bind(
            *models_call.args, **models_call.kwargs
        )
        bound.apply_defaults()
        return bound.arguments

    def test_without_search_text_no_models_are_searched(self):
        request = self._request(_kyl_vals())

        result = self._options(request, request.component_ids.id)

        self.assertEqual(result, {"ok": True, "models": []})
        [fetch] = self.fetch_component.call_args_list
        self.assertEqual(fetch.args[1], "comp-kyl")
        self.assertFalse(self.fetch_models.called)

    def test_a_search_returns_the_models_of_the_subtype_in_cores_order(self):
        request = self._request(_kyl_vals())

        result = self._options(request, request.component_ids.id, "SMS")

        self.assertEqual(
            result,
            {
                "ok": True,
                "models": [
                    {"id": MODEL_SIEMENS, "name": "SMS2", "manufacturer": "Siemens"},
                    {"id": MODEL_BOSCH, "name": "SMS4", "manufacturer": "Bosch"},
                ],
            },
        )
        arguments = self._models_call()
        self.assertEqual(arguments["model_name"], "SMS")
        self.assertEqual(arguments["subtype_id"], SUBTYPE_DISKMASKIN)
        self.assertEqual(arguments["limit"], 10)
        self.assertEqual(arguments["page"], 1)
        self.assertEqual(arguments["kwargs"], {"timeout": (2, 5)})

    def test_models_without_an_id_are_dropped_and_missing_text_is_empty(self):
        self.models = [
            {"modelName": "Utan id", "manufacturer": "Bosch"},
            {"id": MODEL_BOSCH, "modelName": "SMS4", "manufacturer": None},
            "SMS6",
        ]
        request = self._request(_kyl_vals())

        result = self._options(request, request.component_ids.id, "SMS")

        self.assertEqual(
            result,
            {"ok": True, "models": [{"id": MODEL_BOSCH, "name": "SMS4", "manufacturer": ""}]},
        )

    def test_a_search_shorter_than_two_characters_searches_nothing(self):
        request = self._request(_kyl_vals())

        result = self._options(request, request.component_ids.id, " S ")

        self.assertEqual(result, {"ok": True, "models": []})
        self.assertFalse(self.fetch_models.called)

    def test_core_down_or_an_unexpected_answer_gives_not_ok(self):
        cases = (
            ("component down", "fetch_component", requests.ConnectionError("down")),
            ("models 500", "fetch_models", requests.HTTPError("500 Server Error")),
            ("no subtype", "component", {"id": "comp-kyl", "subtype": None}),
            ("models not a list", "models", {"items": []}),
        )
        component, models = self.component, self.models
        for name, target, value in cases:
            with self.subTest(name):
                self.component, self.models = component, models
                self.fetch_component.side_effect = (
                    lambda api, component_id, **kwargs: self.component
                )
                self.fetch_models.side_effect = lambda api, *args, **kwargs: self.models
                if target in ("fetch_component", "fetch_models"):
                    getattr(self, target).side_effect = value
                else:
                    setattr(self, target, value)
                request = self._request(_kyl_vals())

                self.assertEqual(
                    self._options(request, request.component_ids.id, "SMS"), {"ok": False}
                )

    def test_without_onecore_configured_nothing_is_called(self):
        self.env["ir.config_parameter"].sudo().set_param("onecore_base_url", False)
        request = self._request(_kyl_vals())

        self.assertEqual(
            self._options(request, request.component_ids.id, "SMS"), {"ok": False}
        )
        self.assertFalse(self.fetch_component.called)
        self.assertFalse(self.fetch_models.called)

    def test_a_surface_or_a_row_of_another_request_is_refused(self):
        request = self._request(_kyl_vals(), _surface_vals())
        other = self._request(_kyl_vals())
        floor = request.component_ids.filtered(lambda c: c.category_type == "SURFACE")

        for row in (floor, other.component_ids):
            with self.subTest(row=row.component_name):
                with self.assertRaises(UserError) as refused:
                    self._options(request, row.id)

                self.assertEqual(
                    refused.exception.args[0],
                    "Komponenten är inte utrustning på ärendet.",
                )
        self.assertFalse(self.fetch_component.called)

    def test_arguments_of_the_wrong_type_are_refused(self):
        request = self._request(_kyl_vals())
        row_id = request.component_ids.id

        for args in ((str(row_id), ""), (row_id, 5)):
            with self.subTest(args=args), self.assertRaises(UserError):
                request.with_user(self.internal_user).get_replacement_options(*args)
        self.assertFalse(self.fetch_component.called)

    def test_contractor_on_their_teams_request_gets_the_models(self):
        contractor = create_external_contractor_user(self.env)
        team = create_maintenance_team(self.env, member_ids=[Command.link(contractor.id)])
        request = self._request(_kyl_vals(), maintenance_team_id=team.id)

        result = self._options(request, request.component_ids.id, "SMS", user=contractor)

        self.assertTrue(result["ok"])
        self.assertEqual(len(result["models"]), 2)

    def test_user_who_cannot_read_the_request_is_refused(self):
        request = self._request(_kyl_vals())
        portal_user = new_test_user(
            self.env, login="portal_replacement_options", groups="base.group_portal"
        )

        with self.assertRaises(AccessError):
            self._options(request, request.component_ids.id, "SMS", user=portal_user)
        self.assertFalse(self.fetch_component.called)
