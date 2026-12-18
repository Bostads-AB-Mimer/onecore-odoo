from odoo.exceptions import AccessError, ValidationError
from odoo.service.model import get_public_method
from odoo.tests import TransactionCase, tagged

from odoo.addons.onecore_helpdesk.models.helpdesk_ticket import form_rules_skipped

from .test_access import EMPLOYEE, TEAM_HANDLER, create_ticket, create_user
from .test_mail_gateway import EMAIL_TEMPLATE, reply_headers


@tagged("onecore", "post_install", "-at_install")
class TestTicketForms(TransactionCase):
    """A form carries questions as an Odoo Properties definition. A form of
    kind "form" belongs to a category and is picked by the requester; a form
    of kind "addon" is pointed at by categories and asked on every ticket in
    them. A ticket's two question blocks read those definitions."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        ref = cls.env.ref
        cls.Ticket = cls.env["helpdesk.ticket"]
        cls.Form = cls.env["helpdesk.ticket.form"]
        cls.team = ref("onecore_helpdesk.team_it")
        cls.category_fault = ref("onecore_helpdesk.category_it_fault")
        cls.category_other = ref("onecore_helpdesk.category_it_other")
        cls.category_equipment = cls.env["helpdesk.ticket.category"].create(
            {"name": "Testbeställning"}
        )
        cls.form_fault = ref("onecore_helpdesk.form_it_fault")
        cls.addon_impact = ref("onecore_helpdesk.form_impact_addon")

    # answers to the required questions of the Påverkan add-on
    ANSWERS = {"affected_scope": "me", "impact": "can_work"}

    def _ticket(self, user=None, **vals):
        base = {
            "name": "Skrivaren på plan 3",
            "description": "<p>Skrivaren fungerar inte.</p>",
            "team_id": self.team.id,
        }
        base.update(vals)
        model = self.Ticket.with_user(user) if user else self.Ticket
        return model.create(base)

    def _fault_ticket(self, **vals):
        """A ticket in the IT fault category with the add-on answered."""
        return self._ticket(
            category_id=self.category_fault.id, addon_properties=self.ANSWERS, **vals
        )

    def _optional_form(self, category):
        """A form whose only question is optional."""
        return self.Form.create(
            {
                "name": "Skrivare",
                "category_id": category.id,
                "ticket_properties": [
                    {"name": "printer_model", "string": "Skrivarmodell", "type": "char"}
                ],
            }
        )

    def _read(self, ticket, field_name="properties"):
        """Read format: list of definition dicts with the ticket's values."""
        return ticket.read([field_name])[0][field_name]

    def _names(self, ticket, field_name="properties"):
        return [p["name"] for p in self._read(ticket, field_name)]

    # Seed data -----------------------------------------------------------

    def test_seeded_form_belongs_to_felanmalan_it(self):
        self.assertEqual(self.form_fault.name, "Felanmälan IT")
        self.assertEqual(self.form_fault.kind, "form")
        self.assertEqual(self.form_fault.category_id, self.category_fault)
        self.assertIn(self.form_fault, self.category_fault.form_ids)

    def test_seeded_form_has_the_errand_specific_questions(self):
        by_name = {p["name"]: p for p in self.form_fault.ticket_properties}
        self.assertEqual(list(by_name), ["port_replicator", "program"])
        self.assertEqual(by_name["port_replicator"]["type"], "char")
        self.assertEqual(by_name["program"]["type"], "selection")
        self.assertFalse(by_name["port_replicator"].get("required"))
        self.assertFalse(self.form_fault.description)

    def test_seeded_addon_carries_the_impact_questions(self):
        self.assertEqual(self.addon_impact.name, "Påverkan")
        self.assertEqual(self.addon_impact.kind, "addon")
        self.assertFalse(self.addon_impact.category_id)
        self.assertEqual(self.category_fault.addon_form_id, self.addon_impact)
        self.assertIn(self.category_fault, self.addon_impact.addon_category_ids)
        self.assertNotIn(self.addon_impact, self.category_fault.form_ids)
        self.assertIn("Här nedan väljer du", self.addon_impact.description)
        by_name = {p["name"]: p for p in self.addon_impact.ticket_properties}
        self.assertEqual(list(by_name), ["affected_scope", "impact"])
        self.assertTrue(by_name["affected_scope"]["required"])
        self.assertTrue(by_name["impact"]["required"])

    def test_it_other_has_no_seeded_form_or_addon(self):
        self.assertFalse(self.category_other.form_ids)
        self.assertFalse(self.category_other.addon_form_id)

    # Form kinds ------------------------------------------------------------

    def test_a_form_needs_a_category_and_an_addon_must_not_have_one(self):
        with self.assertRaises(ValidationError):
            self.Form.create({"name": "Lös", "kind": "form"})
        with self.assertRaises(ValidationError):
            self.Form.create(
                {"name": "Lös", "kind": "addon", "category_id": self.category_other.id}
            )

    def test_an_addon_can_be_shared_by_several_categories(self):
        self.category_other.addon_form_id = self.addon_impact

        ticket = self._ticket(
            category_id=self.category_other.id, addon_properties=self.ANSWERS
        )

        self.assertEqual(ticket.addon_form_id, self.addon_impact)
        self.assertEqual(ticket.addon_properties["affected_scope"], "Bara jag")
        self.assertEqual(
            self.addon_impact.addon_category_ids, self.category_fault | self.category_other
        )

    def test_ticket_counts_follow_the_kind(self):
        for _ in range(2):
            self._fault_ticket(form_id=self.form_fault.id)
        self._ticket(category_id=self.category_other.id)

        self.assertEqual(self.form_fault.ticket_count, 2)
        self.assertEqual(self.addon_impact.ticket_count, 2)
        self.assertEqual(
            self.addon_impact.action_view_tickets()["domain"],
            [("addon_form_id", "=", self.addon_impact.id)],
        )
        action = self.form_fault.action_view_tickets()
        self.assertEqual(action["domain"], [("form_id", "=", self.form_fault.id)])
        self.assertEqual(action["context"]["default_form_id"], self.form_fault.id)

    # The two blocks follow the form and the add-on -------------------------

    def test_ticket_blocks_read_the_form_and_addon_definitions(self):
        ticket = self._fault_ticket(form_id=self.form_fault.id)

        self.assertEqual(ticket.addon_form_id, self.addon_impact)
        self.assertEqual(self._names(ticket), ["port_replicator", "program"])
        self.assertEqual(self._names(ticket, "addon_properties"), ["affected_scope", "impact"])

    def test_answers_written_as_dict_round_trip(self):
        ticket = self._fault_ticket(
            form_id=self.form_fault.id,
            properties={"port_replicator": "4137-12", "program": "teams"},
        )

        # record format: a mapping, selections resolve to their label
        self.assertEqual(ticket.properties["port_replicator"], "4137-12")
        self.assertEqual(ticket.properties["program"], "Teams")
        self.assertEqual(ticket.addon_properties["affected_scope"], "Bara jag")
        keyed = ticket.with_context(property_selection_get_key=True)
        self.assertEqual(keyed.addon_properties["affected_scope"], "me")
        # read format keeps the raw key
        values = {p["name"]: p.get("value") for p in self._read(ticket, "addon_properties")}
        self.assertEqual(values["affected_scope"], "me")

    def test_answers_given_at_create_survive_without_the_containers_in_the_payload(self):
        """Odoo drops a properties value at create unless its container is in
        the values; the ticket fills form and add-on in from the category."""
        ticket = self._ticket(
            category_id=self.category_fault.id,
            properties={"program": "teams"},
            addon_properties=self.ANSWERS,
        )

        self.assertEqual(ticket.form_id, self.form_fault)
        self.assertEqual(ticket.addon_form_id, self.addon_impact)
        self.assertEqual(ticket.properties["program"], "Teams")
        self.assertEqual(ticket.addon_properties["impact"], "Kan arbeta som vanligt")

    def test_ticket_in_a_category_without_forms_or_addon_has_empty_blocks(self):
        ticket = self._ticket(category_id=self.category_other.id)

        self.assertFalse(ticket.form_id)
        self.assertFalse(ticket.addon_form_id)
        self.assertEqual(self._read(ticket), [])
        self.assertEqual(self._read(ticket, "addon_properties"), [])

    # The questions reach the browser before the ticket is saved -----------

    ONCHANGE_SPEC = {
        "team_id": {},
        "category_id": {},
        "form_id": {"fields": {"display_name": {}}},
        "addon_form_id": {"fields": {"display_name": {}}},
        "properties": {},
        "addon_properties": {},
    }

    def test_onchange_on_category_returns_both_blocks(self):
        result = self.Ticket.onchange(
            {
                "team_id": self.team.id,
                "category_id": self.category_fault.id,
                "form_id": False,
                "addon_form_id": False,
                "properties": [],
                "addon_properties": [],
            },
            ["category_id"],
            self.ONCHANGE_SPEC,
        )

        value = result["value"]
        self.assertEqual(value["form_id"]["id"], self.form_fault.id)
        self.assertEqual(value["addon_form_id"]["id"], self.addon_impact.id)
        self.assertEqual(
            [p["name"] for p in value["properties"]], ["port_replicator", "program"]
        )
        self.assertEqual(
            [p["name"] for p in value["addon_properties"]], ["affected_scope", "impact"]
        )

    def test_onchange_clearing_the_category_empties_both_blocks(self):
        ticket = self._fault_ticket(
            form_id=self.form_fault.id, properties={"port_replicator": "4137-12"}
        )

        result = ticket.onchange(
            {
                "team_id": self.team.id,
                "category_id": self.category_other.id,
                "form_id": self.form_fault.id,
                "addon_form_id": self.addon_impact.id,
                "properties": self._read(ticket),
                "addon_properties": self._read(ticket, "addon_properties"),
            },
            ["category_id"],
            self.ONCHANGE_SPEC,
        )

        self.assertFalse(result["value"]["form_id"])
        self.assertFalse(result["value"]["addon_form_id"])
        self.assertEqual(result["value"]["properties"], [])
        self.assertEqual(result["value"]["addon_properties"], [])

    # Category and form stay consistent -----------------------------------

    def test_category_with_a_single_form_preselects_it_on_create(self):
        ticket = self._fault_ticket()

        self.assertEqual(ticket.form_id, self.form_fault)

    def test_recategorising_into_a_category_with_one_form_preselects_it(self):
        ticket = self._ticket(category_id=self.category_other.id)

        # the agent answers the add-on in the same save, as in the UI
        ticket.write({"category_id": self.category_fault.id, "addon_properties": self.ANSWERS})

        self.assertEqual(ticket.form_id, self.form_fault)
        self.assertEqual(ticket.addon_form_id, self.addon_impact)
        self.assertEqual(ticket.addon_properties["impact"], "Kan arbeta som vanligt")

    def test_category_with_several_forms_does_not_preselect(self):
        self.Form.create({"name": "Skrivare", "category_id": self.category_fault.id})

        ticket = self.Ticket.new({"category_id": self.category_fault.id})

        self.assertFalse(ticket.form_id)

    def test_form_from_another_category_is_rejected(self):
        with self.assertRaises(ValidationError):
            self._ticket(category_id=self.category_other.id, form_id=self.form_fault.id)

    def test_writing_a_form_from_another_category_keeps_the_category_and_fails(self):
        ticket = self._ticket(category_id=self.category_other.id)

        with self.assertRaises(ValidationError):
            ticket.write({"form_id": self.form_fault.id})

    def test_form_implies_its_category_on_create(self):
        ticket = self._ticket(form_id=self.form_fault.id, addon_properties=self.ANSWERS)

        self.assertEqual(ticket.category_id, self.category_fault)
        self.assertEqual(ticket.form_id, self.form_fault)

    def test_form_implies_its_category_on_write(self):
        # an old ticket without category, e.g. mail to a team without default
        with form_rules_skipped():
            ticket = self.Ticket.create(
                {
                    "name": "Skrivaren på plan 3",
                    "description": "<p>Skrivaren fungerar inte.</p>",
                    "team_id": self.team.id,
                    "category_id": False,
                }
            )
        self.assertFalse(ticket.category_id)

        ticket.write({"form_id": self.form_fault.id, "addon_properties": self.ANSWERS})

        self.assertEqual(ticket.category_id, self.category_fault)
        self.assertEqual(ticket.form_id, self.form_fault)

    # Category, form and required answers for everyone ----------------------

    def _employee(self):
        return self.env["res.users"].create(
            {
                "name": "Eva Employee",
                "login": "eva.employee@test.mimer.nu",
                "email": "eva.employee@test.mimer.nu",
                "group_ids": [
                    (6, 0, [self.env.ref("helpdesk_mgmt.group_helpdesk_user_own").id])
                ],
            }
        )

    def test_user_must_choose_a_form_when_the_category_has_several(self):
        self.Form.create({"name": "Skrivare", "category_id": self.category_fault.id})

        with self.assertRaises(ValidationError):
            self._ticket(
                user=self._employee(),
                category_id=self.category_fault.id,
                addon_properties=self.ANSWERS,
            )

    def test_a_single_form_is_preselected_for_the_user(self):
        ticket = self._ticket(
            user=self._employee(),
            category_id=self.category_fault.id,
            addon_properties=self.ANSWERS,
        )

        self.assertEqual(ticket.form_id, self.form_fault)

    def test_user_must_answer_the_required_addon_questions(self):
        with self.assertRaises(ValidationError) as error:
            self._ticket(
                user=self._employee(),
                category_id=self.category_fault.id,
                addon_properties={"affected_scope": "me"},
            )

        self.assertIn("Hur drabbas du/ni?", str(error.exception))

    def test_optional_questions_may_stay_blank(self):
        ticket = self._ticket(
            user=self._employee(),
            category_id=self.category_fault.id,
            addon_properties=self.ANSWERS,
        )

        self.assertFalse(ticket.properties["port_replicator"])

    def test_blanking_a_required_answer_later_is_rejected(self):
        employee = self._employee()
        ticket = self._ticket(
            user=employee,
            category_id=self.category_fault.id,
            addon_properties=self.ANSWERS,
        )

        with self.assertRaises(ValidationError):
            ticket.with_user(employee).write(
                {"addon_properties": {"affected_scope": "me", "impact": False}}
            )

    def test_zero_counts_as_a_required_answer(self):
        counted_form = self.Form.create(
            {
                "name": "Skrivare",
                "category_id": self.category_equipment.id,
                "ticket_properties": [
                    {"name": "pages", "string": "Antal sidor", "type": "integer", "required": True}
                ],
            }
        )

        ticket = self._ticket(
            user=self._employee(),
            category_id=self.category_equipment.id,
            form_id=counted_form.id,
            properties={"pages": 0},
        )

        self.assertEqual(ticket.properties["pages"], 0)

    def test_rules_apply_to_automated_callers_too(self):
        # the test environment runs as superuser
        with self.assertRaises(ValidationError):
            self._ticket(category_id=self.category_fault.id)

    def test_skip_context_key_does_not_bypass_the_rules(self):
        employee = self._employee()

        with self.assertRaisesRegex(ValidationError, r"Hur drabbas du/ni\?"):
            self.Ticket.with_user(employee).with_context(
                skip_ticket_form_rules=True
            ).create(
                {
                    "name": "Skrivaren på plan 3",
                    "description": "<p>Skrivaren fungerar inte.</p>",
                    "team_id": self.team.id,
                    "category_id": self.category_fault.id,
                }
            )

    def test_skip_context_key_does_not_bypass_the_rules_on_write(self):
        employee = self._employee()
        ticket = self._fault_ticket(user=employee)

        with self.assertRaisesRegex(ValidationError, "Besvara de obligatoriska frågorna"):
            ticket.with_user(employee).with_context(skip_ticket_form_rules=True).write(
                {"addon_properties": {"affected_scope": "me", "impact": False}}
            )

    def test_message_new_cannot_be_called_over_rpc(self):
        with self.assertRaisesRegex(AccessError, "message_new"):
            get_public_method(self.Ticket, "message_new")

    # The add-on follows the category -------------------------------------

    ADDON_MESSAGE = "Tilläggsformuläret"

    def _employee_fault_ticket(self):
        employee = self._employee()
        ticket = self._fault_ticket(user=employee)
        return employee, ticket.with_user(employee)

    def test_clearing_the_addon_on_a_ticket_is_refused(self):
        _employee, ticket = self._employee_fault_ticket()

        with self.assertRaisesRegex(ValidationError, self.ADDON_MESSAGE) as error:
            ticket.write({"addon_form_id": False})

        self.assertIn(ticket.sudo().number, str(error.exception))

    def test_writing_another_addon_on_a_ticket_is_refused(self):
        _employee, ticket = self._employee_fault_ticket()
        other_addon = self.Form.create(
            {
                "name": "Plats",
                "kind": "addon",
                "ticket_properties": [
                    {"name": "building", "string": "Byggnad", "type": "char"}
                ],
            }
        )

        with self.assertRaisesRegex(ValidationError, self.ADDON_MESSAGE):
            ticket.write({"addon_form_id": other_addon.id})

    def test_an_addon_sent_with_a_new_category_follows_that_category(self):
        # the category change recomputes the add-on over the sent value
        _employee, ticket = self._employee_fault_ticket()

        ticket.write(
            {"category_id": self.category_other.id, "addon_form_id": self.addon_impact.id}
        )

        self.assertEqual(ticket.category_id, self.category_other)
        self.assertFalse(ticket.addon_form_id)

    def _required_form(self, category, *labels):
        """A form whose questions are all required, with the given labels."""
        return self.Form.create(
            {
                "name": "Krav",
                "category_id": category.id,
                "ticket_properties": [
                    {"name": f"q{i}", "string": label, "type": "char", "required": True}
                    for i, label in enumerate(labels)
                ],
            }
        )

    def _missing_message(self, *labels):
        form = self._required_form(self.category_equipment, *labels)
        with self.assertRaises(ValidationError) as caught:
            self._ticket(
                user=self._employee(),
                category_id=self.category_equipment.id,
                form_id=form.id,
            )
        return str(caught.exception.args[0])

    def test_missing_answer_message_ends_in_a_single_period(self):
        message = self._missing_message("Ange här vilken väska du vill ha till din bärbara dator.")
        self.assertEqual(
            message,
            "Besvara de obligatoriska frågorna: "
            "Ange här vilken väska du vill ha till din bärbara dator.",
        )

    def test_missing_answer_message_drops_trailing_colon_and_adds_the_period(self):
        message = self._missing_message("Beskrivning av Teamet:")
        self.assertEqual(message, "Besvara de obligatoriska frågorna: Beskrivning av Teamet.")

    def test_missing_answer_message_joins_labels_and_closes_once(self):
        message = self._missing_message("Ange väska.", "Övrigt:")
        self.assertEqual(
            message, "Besvara de obligatoriska frågorna: Ange väska, Övrigt."
        )

    def test_missing_answer_message_adds_no_period_after_a_question_mark(self):
        message = self._missing_message("Vad behöver du?")
        self.assertEqual(message, "Besvara de obligatoriska frågorna: Vad behöver du?")

    def test_missing_answer_message_adds_no_period_after_an_exclamation_mark(self):
        message = self._missing_message("Fyll i numret!")
        self.assertEqual(message, "Besvara de obligatoriska frågorna: Fyll i numret!")

    def test_creating_without_the_category_addon_still_asks_its_questions(self):
        # create stores the category's add-on whatever the client sends
        with self.assertRaisesRegex(
            ValidationError, r"Besvara de obligatoriska frågorna: Vilka påverkas\?, Hur drabbas du/ni\?$"
        ):
            self._ticket(
                user=self._employee(),
                category_id=self.category_fault.id,
                addon_form_id=False,
            )

    def test_creating_with_the_category_addon_is_allowed(self):
        ticket = self._ticket(
            user=self._employee(),
            category_id=self.category_fault.id,
            addon_form_id=self.addon_impact.id,
            addon_properties=self.ANSWERS,
        )

        self.assertEqual(ticket.addon_form_id, self.addon_impact)
        self.assertEqual(ticket.addon_properties["affected_scope"], "Bara jag")

    def test_resending_the_category_addon_on_write_is_allowed(self):
        _employee, ticket = self._employee_fault_ticket()

        ticket.write({"addon_form_id": self.addon_impact.id})

        self.assertEqual(ticket.addon_form_id, self.addon_impact)

    def test_employee_recategorising_into_a_category_with_addon_gets_it(self):
        employee = self._employee()
        ticket = self._ticket(user=employee, category_id=self.category_other.id)

        ticket.with_user(employee).write(
            {"category_id": self.category_fault.id, "addon_properties": self.ANSWERS}
        )

        self.assertEqual(ticket.category_id, self.category_fault)
        self.assertEqual(ticket.addon_form_id, self.addon_impact)

    def _drifted_ticket(self):
        """A fault ticket whose stored add-on no longer follows its category,
        as left by a direct write before the add-on was enforced."""
        employee, ticket = self._employee_fault_ticket()
        self.env.cr.execute(
            "UPDATE helpdesk_ticket SET addon_form_id = NULL WHERE id = %s", [ticket.id]
        )
        ticket.invalidate_recordset()
        self.assertFalse(ticket.addon_form_id)
        return employee, ticket

    def test_editing_a_drifted_ticket_leaves_its_addon_alone(self):
        _employee, ticket = self._drifted_ticket()

        ticket.write({"name": "Skrivaren på plan 4"})

        self.assertEqual(ticket.name, "Skrivaren på plan 4")
        self.assertFalse(ticket.addon_form_id)

    def test_repointing_the_category_addon_repairs_a_drifted_ticket(self):
        _employee, ticket = self._drifted_ticket()
        other_addon = self.Form.create(
            {
                "name": "Plats",
                "kind": "addon",
                "ticket_properties": [
                    {"name": "building", "string": "Byggnad", "type": "char"}
                ],
            }
        )
        manager = self.env["res.users"].create(
            {
                "name": "Maja Manager",
                "login": "maja.manager@test.mimer.nu",
                "email": "maja.manager@test.mimer.nu",
                "group_ids": [
                    (6, 0, [self.env.ref("helpdesk_mgmt.group_helpdesk_manager").id])
                ],
            }
        )

        self.category_fault.with_user(manager).write({"addon_form_id": other_addon.id})

        self.assertEqual(ticket.sudo().addon_form_id, other_addon)

    def test_adding_a_required_question_from_a_ticket_is_allowed(self):
        """The gear editor writes the new definition through the host ticket;
        that is configuration, not answering."""
        ticket = self._fault_ticket(form_id=self.form_fault.id)
        definition = self._read(ticket)
        definition.append(
            {
                "name": "building",
                "string": "Byggnad",
                "type": "char",
                "required": True,
                "definition_changed": True,
            }
        )

        ticket.write({"properties": definition})

        self.assertIn("building", [p["name"] for p in self.form_fault.ticket_properties])
        with self.assertRaises(ValidationError):
            ticket.write({"properties": {"building": ""}})

    def test_adding_an_addon_question_from_a_ticket_updates_the_addon(self):
        ticket = self._fault_ticket()
        definition = self._read(ticket, "addon_properties")
        definition.append(
            {
                "name": "since_when",
                "string": "Sedan när?",
                "type": "char",
                "required": True,
                "definition_changed": True,
            }
        )

        ticket.write({"addon_properties": definition})

        names = [p["name"] for p in self.addon_impact.ticket_properties]
        self.assertEqual(names, ["affected_scope", "impact", "since_when"])

    # the way the gear editor sends a new required question
    NEW_REQUIRED_QUESTION = {
        "name": "building",
        "string": "Byggnad",
        "type": "char",
        "required": True,
        "definition_changed": True,
    }

    def _handler_ticket_with_a_required_question(self, answer="3", user=None):
        """A ticket whose form has a required question and an optional one,
        in a category without add-on, as a handler who may not write forms,
        or as ``user`` when given. Without ``answer`` the required question is
        left unanswered, as on a ticket older than the question."""
        form = self.Form.create(
            {
                "name": "Skrivare",
                "category_id": self.category_equipment.id,
                "ticket_properties": [
                    {
                        "name": "pages",
                        "string": "Antal sidor",
                        "type": "char",
                        "required": True,
                    },
                    {"name": "toner", "string": "Toner", "type": "char"},
                ],
            }
        )
        if not user:
            user = self.env["res.users"].create(
                {
                    "name": "Hanna Handläggare",
                    "login": "hanna.handlaggare@test.mimer.nu",
                    "email": "hanna.handlaggare@test.mimer.nu",
                    "group_ids": [
                        (6, 0, [self.env.ref("helpdesk_mgmt.group_helpdesk_user").id])
                    ],
                }
            )
        vals = {"category_id": self.category_equipment.id, "form_id": form.id}
        if answer:
            ticket = self._ticket(properties={"pages": answer}, **vals)
        else:
            with form_rules_skipped():
                ticket = self.Ticket.create(
                    {
                        "name": "Skrivaren på plan 3",
                        "description": "<p>Skrivaren fungerar inte.</p>",
                        "team_id": self.team.id,
                        **vals,
                    }
                )
        self.assertFalse(ticket.addon_form_id)
        return ticket.with_user(user)

    def _form_manager(self):
        return self.env["res.users"].create(
            {
                "name": "Fia Formuläradmin",
                "login": "fia.formularadmin@test.mimer.nu",
                "email": "fia.formularadmin@test.mimer.nu",
                "group_ids": [
                    (6, 0, [self.env.ref("helpdesk_mgmt.group_helpdesk_manager").id])
                ],
            }
        )

    def _delete_question(self, definition, name):
        """Flag a question the way the gear editor's delete does: only
        ``definition_deleted``."""
        for prop in definition:
            if prop["name"] == name:
                prop["definition_deleted"] = True
        return definition

    def test_deleting_a_question_on_a_ticket_missing_a_required_answer_is_allowed(self):
        ticket = self._handler_ticket_with_a_required_question(
            answer=None, user=self._form_manager()
        )
        definition = self._delete_question(self._read(ticket), "toner")

        ticket.write({"properties": definition})

        self.assertEqual([p["name"] for p in ticket.form_id.ticket_properties], ["pages"])
        self.assertEqual(self._names(ticket), ["pages"])

    def test_deleting_a_question_needs_write_access_to_the_form(self):
        ticket = self._handler_ticket_with_a_required_question(answer=None)
        definition = self._delete_question(self._read(ticket), "toner")

        with self.assertRaisesRegex(AccessError, r"helpdesk\.ticket\.form"):
            ticket.write({"properties": definition})

    def test_delete_flag_on_a_block_without_form_is_not_a_question_change(self):
        ticket = self._handler_ticket_with_a_required_question(answer=None)
        flagged = [
            {"name": "extra", "string": "Extra", "type": "char", "definition_deleted": True}
        ]

        with self.assertRaisesRegex(ValidationError, "Antal sidor"):
            ticket.write({"addon_properties": flagged})

    def test_adding_and_requiring_questions_on_a_ticket_missing_a_required_answer(self):
        ticket = self._handler_ticket_with_a_required_question(
            answer=None, user=self._form_manager()
        )
        definition = self._read(ticket)
        for prop in definition:
            if prop["name"] == "toner":
                prop.update(required=True, definition_changed=True)
        definition.append(dict(self.NEW_REQUIRED_QUESTION))

        ticket.write({"properties": definition})

        self.assertEqual(
            [(p["name"], p.get("required")) for p in ticket.form_id.ticket_properties],
            [("pages", True), ("toner", True), ("building", True)],
        )

    def test_question_flag_on_a_block_without_form_is_not_a_question_change(self):
        ticket = self._handler_ticket_with_a_required_question(answer=None)
        flagged = [
            {"name": "extra", "string": "Extra", "type": "char", "definition_changed": True}
        ]

        with self.assertRaisesRegex(ValidationError, "Antal sidor"):
            ticket.write({"addon_properties": flagged})

    def test_changing_the_questions_needs_write_access_to_the_form(self):
        ticket = self._handler_ticket_with_a_required_question()
        definition = self._read(ticket)
        definition[0].update(value="", definition_changed=True)

        with self.assertRaisesRegex(AccessError, r"helpdesk\.ticket\.form"):
            ticket.write({"properties": definition})

    def test_answers_in_the_other_block_are_checked_when_questions_change(self):
        ticket = self._fault_ticket(form_id=self.form_fault.id)
        definition = self._read(ticket) + [dict(self.NEW_REQUIRED_QUESTION)]

        with self.assertRaisesRegex(ValidationError, "Hur drabbas"):
            ticket.write({"properties": definition, "addon_properties": {"impact": False}})

    def test_question_change_with_answers_to_the_other_block_is_allowed(self):
        ticket = self._fault_ticket(form_id=self.form_fault.id)
        definition = self._read(ticket) + [dict(self.NEW_REQUIRED_QUESTION)]

        ticket.write({"properties": definition, "addon_properties": self.ANSWERS})

        self.assertIn("building", [p["name"] for p in self.form_fault.ticket_properties])

    def test_question_change_through_several_tickets_is_allowed(self):
        tickets = self._fault_ticket(form_id=self.form_fault.id) | self._fault_ticket(
            form_id=self.form_fault.id
        )
        definition = self._read(tickets[0]) + [dict(self.NEW_REQUIRED_QUESTION)]

        tickets.write({"properties": definition})

        self.assertIn("building", [p["name"] for p in self.form_fault.ticket_properties])

    def test_question_change_in_a_write_that_carries_the_form_checks_the_answers(self):
        ticket = self._fault_ticket(form_id=self.form_fault.id)
        definition = self._read(ticket) + [dict(self.NEW_REQUIRED_QUESTION)]

        with self.assertRaisesRegex(ValidationError, "Byggnad"):
            ticket.write({"form_id": self.form_fault.id, "properties": definition})

    def test_a_category_without_forms_needs_no_form(self):
        ticket = self._ticket(user=self._employee(), category_id=self.category_other.id)

        self.assertFalse(ticket.form_id)

    def test_recategorising_to_a_category_with_several_forms_requires_a_form(self):
        self.Form.create({"name": "Skrivare", "category_id": self.category_fault.id})
        employee = self._employee()
        ticket = self._ticket(user=employee, category_id=self.category_other.id)

        with self.assertRaises(ValidationError):
            ticket.with_user(employee).write(
                {"category_id": self.category_fault.id, "addon_properties": self.ANSWERS}
            )

    def test_ticket_without_category_gets_the_team_default(self):
        # automations, scripts and the mail gateway leave the category out
        ticket = self._ticket()

        self.assertEqual(ticket.category_id, self.category_other)
        self.assertFalse(ticket.form_id)

    def test_explicit_empty_category_is_rejected(self):
        with self.assertRaises(ValidationError) as error:
            self._ticket(category_id=False)

        self.assertIn("Välj en kategori", str(error.exception))

    def test_team_without_default_category_gives_no_default(self):
        team = self.env["helpdesk.ticket.team"].create({"name": "Ekonomi"})

        with self.assertRaises(ValidationError):
            self._ticket(team_id=team.id)

    def test_required_must_be_a_boolean_in_the_definition(self):
        with self.assertRaises(ValueError):
            self.Form.create(
                {
                    "name": "Trasig",
                    "category_id": self.category_equipment.id,
                    "ticket_properties": [
                        {"name": "x", "string": "X", "type": "char", "required": "yes"}
                    ],
                }
            )

    # Old answers survive in the chatter ----------------------------------

    def _notes(self, ticket, needle="Svar från formuläret"):
        return self.env["mail.message"].search(
            [
                ("model", "=", "helpdesk.ticket"),
                ("res_id", "=", ticket.id),
                ("body", "ilike", needle),
            ]
        )

    def test_changing_category_clears_both_blocks_and_logs_the_answers(self):
        ticket = self._fault_ticket(
            form_id=self.form_fault.id, properties={"port_replicator": "4137-12"}
        )

        ticket.category_id = self.category_other

        self.assertFalse(ticket.form_id)
        self.assertFalse(ticket.addon_form_id)
        self.assertEqual(self._read(ticket), [])
        self.assertEqual(self._read(ticket, "addon_properties"), [])
        notes = self._notes(ticket)
        self.assertEqual(len(notes), 2)
        form_note = notes.filtered(lambda n: "Felanmälan IT" in n.body)
        self.assertIn("4137-12", form_note.body)
        addon_note = notes.filtered(lambda n: "Påverkan" in n.body)
        self.assertIn("Bara jag", addon_note.body)

    def test_switching_form_in_the_same_category_keeps_the_addon_answers(self):
        printer_form = self._optional_form(self.category_fault)
        ticket = self._fault_ticket(
            form_id=self.form_fault.id, properties={"port_replicator": "4137-12"}
        )

        ticket.form_id = printer_form

        self.assertEqual(self._names(ticket), ["printer_model"])
        notes = self._notes(ticket)
        self.assertEqual(len(notes), 1)
        self.assertIn("4137-12", notes.body)
        self.assertEqual(ticket.addon_properties["affected_scope"], "Bara jag")

    def test_logged_answers_are_appended_to_the_description(self):
        ticket = self._fault_ticket(
            form_id=self.form_fault.id, properties={"port_replicator": "4137-12"}
        )

        ticket.category_id = self.category_other

        self.assertIn("Skrivaren fungerar inte.", ticket.description)
        self.assertIn("Numret på portreplikatorn (ex 4137-12): 4137-12", ticket.description)
        self.assertIn("Hur drabbas du/ni?: Kan arbeta som vanligt", ticket.description)

    def test_repointing_the_category_addon_logs_the_answers_on_every_ticket(self):
        ticket = self._fault_ticket(form_id=self.form_fault.id)
        other_addon = self.Form.create(
            {
                "name": "Plats",
                "kind": "addon",
                "ticket_properties": [
                    {"name": "building", "string": "Byggnad", "type": "char"}
                ],
            }
        )

        self.category_fault.addon_form_id = other_addon

        self.assertEqual(ticket.addon_form_id, other_addon)
        self.assertEqual(self._names(ticket, "addon_properties"), ["building"])
        note = self._notes(ticket)
        self.assertEqual(len(note), 1)
        self.assertIn("Påverkan", note.body)
        self.assertIn("Vilka påverkas?: Bara jag", note.body)
        self.assertIn("Vilka påverkas?: Bara jag", ticket.description)

    def test_deleting_a_question_logs_its_answers_on_every_ticket_using_the_form(self):
        first = self._fault_ticket(
            form_id=self.form_fault.id, properties={"port_replicator": "1111-11"}
        )
        second = self._fault_ticket(
            form_id=self.form_fault.id, properties={"port_replicator": "2222-22"}
        )
        definition = self._read(first)
        for prop in definition:
            if prop["name"] == "port_replicator":
                prop["definition_deleted"] = True

        first.write({"properties": definition})

        self.assertEqual([p["name"] for p in self.form_fault.ticket_properties], ["program"])
        for ticket, number in ((first, "1111-11"), (second, "2222-22")):
            note = self._notes(ticket, "togs bort ur formuläret")
            self.assertEqual(len(note), 1)
            self.assertIn(f"Numret på portreplikatorn (ex 4137-12): {number}", note.body)
            self.assertIn(number, ticket.description)

    def test_changing_category_without_answers_logs_nothing(self):
        ticket = self._ticket(
            category_id=self.category_equipment.id,
            form_id=self._optional_form(self.category_equipment).id,
        )

        ticket.category_id = self.category_other

        self.assertFalse(self._notes(ticket, "Svar"))

    def test_zero_is_an_answer_in_the_snapshot(self):
        counted_form = self.Form.create(
            {
                "name": "Räknare",
                "category_id": self.category_equipment.id,
                "ticket_properties": [
                    {"name": "pages", "string": "Antal sidor", "type": "integer"}
                ],
            }
        )
        ticket = self._ticket(
            category_id=self.category_equipment.id,
            form_id=counted_form.id,
            properties={"pages": 0},
        )

        ticket.form_id = self._optional_form(self.category_equipment)

        self.assertIn("Antal sidor: 0", self._notes(ticket).body)

    def test_batch_recategorisation_logs_one_form_note_per_ticket(self):
        first = self._fault_ticket(
            form_id=self.form_fault.id, properties={"port_replicator": "1111-11"}
        )
        second = self._fault_ticket(
            form_id=self.form_fault.id, properties={"port_replicator": "2222-22"}
        )

        (first | second).write({"category_id": self.category_other.id})

        first_notes = self._notes(first, "Felanmälan IT")
        self.assertEqual(len(first_notes), 1)
        self.assertIn("1111-11", first_notes.body)
        self.assertIn("2222-22", self._notes(second, "Felanmälan IT").body)

    def test_form_with_empty_definition_is_just_title_and_description(self):
        plain_form = self.Form.create(
            {"name": "Övrigt", "category_id": self.category_equipment.id}
        )

        ticket = self._ticket(category_id=self.category_equipment.id)

        self.assertEqual(ticket.form_id, plain_form)
        self.assertEqual(self._read(ticket), [])

    def test_displayed_answers_list_the_form_block_then_the_addon_block(self):
        ticket = self._fault_ticket(
            form_id=self.form_fault.id, properties={"program": "teams"}
        )

        self.assertEqual(
            ticket._displayed_answers(),
            [
                ("Om program, vilket?", "Teams"),
                ("Vilka påverkas?", "Bara jag"),
                ("Hur drabbas du/ni?", "Kan arbeta som vanligt"),
            ],
        )

    def test_datetime_answers_are_displayed_in_the_readers_time_zone(self):
        timed_form = self.Form.create(
            {
                "name": "Installation",
                "category_id": self.category_equipment.id,
                "ticket_properties": [
                    {"name": "install_at", "string": "Installation", "type": "datetime"}
                ],
            }
        )
        ticket = self._ticket(
            category_id=self.category_equipment.id,
            form_id=timed_form.id,
            properties={"install_at": "2026-11-02 08:30:00"},
        )

        # Europe/Stockholm is UTC+1 in November
        answers = ticket.with_context(tz="Europe/Stockholm")._displayed_answers()

        self.assertEqual(answers, [("Installation", "2026-11-02 09:30")])

    # Form record helpers ---------------------------------------------------

    def test_question_summary_lists_the_labels_without_separators(self):
        self.assertEqual(
            self.form_fault.question_summary,
            "Numret på portreplikatorn (ex 4137-12) · Om program, vilket?",
        )
        self.assertEqual(
            self.addon_impact.question_summary, "Vilka påverkas? * · Hur drabbas du/ni? *"
        )
        self.assertEqual(self.form_fault.category_addon_form_id, self.addon_impact)

    def test_portal_users_only_see_portal_forms(self):
        hidden = self.Form.create(
            {
                "name": "Internt",
                "category_id": self.category_fault.id,
                "show_in_portal": False,
            }
        )
        portal_user = self.env["res.users"].create(
            {
                "name": "Portal Persson",
                "login": "portal.persson@test.mimer.nu",
                "group_ids": [(6, 0, [self.env.ref("base.group_portal").id])],
            }
        )

        visible = self.Form.with_user(portal_user).search([])

        self.assertIn(self.form_fault, visible)
        self.assertNotIn(hidden, visible)

    # Email tickets -------------------------------------------------------

    def _process_mail(
        self,
        to,
        msg_id,
        subject="Skrivaren på plan 3",
        env=None,
        model=None,
        custom_values=None,
        sender="Anna Andersson <anna.andersson@mimer.nu>",
        thread_id=None,
        extra_headers="",
    ):
        """Hand one mail to the mail intake. ``env`` decides who calls it: the
        superuser (the fetchmail cron) by default."""
        message = EMAIL_TEMPLATE.format(
            sender=sender,
            to=to,
            msg_id=msg_id,
            extra_headers=extra_headers,
            subject=subject,
            body="Skrivaren fungerar inte.",
        )
        env = env if env is not None else self.env
        thread_id = env["mail.thread"].message_process(
            model, message, custom_values=custom_values, thread_id=thread_id
        )
        return self.Ticket.browse(thread_id)

    def _it_forms_alias(self):
        alias_domain = self.env["mail.alias.domain"].create({"name": "test.mimer.nu"})
        self.env.company.alias_domain_id = alias_domain
        self.team.alias_name = "it-forms-test"

    def test_ticket_from_mail_gets_the_default_category_and_no_form(self):
        alias_domain = self.env["mail.alias.domain"].create({"name": "test.mimer.nu"})
        self.env.company.alias_domain_id = alias_domain
        self.team.alias_name = "it-forms-test"

        ticket = self._process_mail("it-forms-test@test.mimer.nu", "<forms@test.mimer.nu>")

        self.assertEqual(ticket.team_id, self.team)
        self.assertEqual(ticket.category_id, self.category_other)
        self.assertFalse(ticket.form_id)
        self.assertFalse(ticket.properties)

    def test_mail_to_a_category_with_form_and_required_addon_creates_a_ticket(self):
        alias_domain = self.env["mail.alias.domain"].create({"name": "test.mimer.nu"})
        self.env.company.alias_domain_id = alias_domain
        self.env["mail.alias"].create(
            {
                "alias_name": "it-fault-test",
                "alias_domain_id": alias_domain.id,
                "alias_model_id": self.env["ir.model"]._get_id("helpdesk.ticket"),
                "alias_defaults": str(
                    {"team_id": self.team.id, "category_id": self.category_fault.id}
                ),
            }
        )

        ticket = self._process_mail("it-fault-test@test.mimer.nu", "<fault@test.mimer.nu>")

        self.assertEqual(ticket.category_id, self.category_fault)
        self.assertEqual(ticket.form_id, self.form_fault)
        self.assertEqual(ticket.addon_form_id, self.addon_impact)
        self.assertFalse(ticket.addon_properties["impact"])
        # the exemption ends with the mail
        with self.assertRaisesRegex(ValidationError, r"Hur drabbas du/ni\?"):
            self._ticket(category_id=self.category_fault.id)

    def test_mail_to_a_team_without_default_category_is_not_rejected(self):
        alias_domain = self.env["mail.alias.domain"].create({"name": "test.mimer.nu"})
        self.env.company.alias_domain_id = alias_domain
        team = self.env["helpdesk.ticket.team"].create(
            {"name": "Ekonomi", "alias_name": "ekonomi-test"}
        )

        ticket = self._process_mail(
            "ekonomi-test@test.mimer.nu", "<ekonomi@test.mimer.nu>", "Fakturafråga"
        )

        self.assertEqual(ticket.team_id, team)
        self.assertFalse(ticket.category_id)

    # Mail made up by a logged-in user ------------------------------------

    MADE_UP_TO = "ingen-adress@test.mimer.nu"

    def _made_up_mail_is_refused(self, msg_id, custom_values):
        employee = self._employee()
        # the sender already has a contact, so only the mail intake can refuse
        self.env["res.partner"].create(
            {"name": "Anna Andersson", "email": "anna.andersson@mimer.nu"}
        )
        tickets_before = self.Ticket.search_count([])

        with self.assertRaisesRegex(AccessError, "skapas från e-post"):
            self._process_mail(
                self.MADE_UP_TO,
                msg_id,
                env=self.env(user=employee),
                model="helpdesk.ticket",
                custom_values=custom_values,
            )

        self.assertEqual(self.Ticket.search_count([]), tickets_before)

    def test_made_up_mail_with_own_category_and_no_answers_is_refused(self):
        self._made_up_mail_is_refused(
            "<made-up-empty@test.mimer.nu>",
            {"team_id": self.team.id, "category_id": self.category_fault.id},
        )

    def test_made_up_mail_with_own_category_and_answers_is_refused(self):
        self._made_up_mail_is_refused(
            "<made-up-answered@test.mimer.nu>",
            {
                "team_id": self.team.id,
                "category_id": self.category_fault.id,
                "addon_properties": self.ANSWERS,
            },
        )

    def test_made_up_mail_without_values_is_refused(self):
        self._made_up_mail_is_refused("<made-up-bare@test.mimer.nu>", None)

    def test_made_up_mail_to_an_it_address_gets_the_address_category(self):
        self._it_forms_alias()
        # as in production, where the address has received mail before: a
        # first mail marks the alias valid, which an employee may not write
        self.team.alias_id.alias_status = "valid"
        employee = self._employee()

        ticket = self._process_mail(
            "it-forms-test@test.mimer.nu",
            "<made-up-alias@test.mimer.nu>",
            env=self.env(user=employee),
            model="helpdesk.ticket",
            custom_values={
                "team_id": self.team.id,
                "category_id": self.category_fault.id,
            },
            sender=employee.email_formatted,
        )

        self.assertEqual(ticket.team_id, self.team)
        self.assertEqual(ticket.category_id, self.category_other)
        self.assertFalse(ticket.form_id)
        self.assertEqual(ticket.partner_id, employee.partner_id)

    def test_fetched_mail_to_no_it_address_creates_a_ticket_without_category(self):
        fetchers = {
            "cron": self.env,
            # "Fetch now" on the incoming mail server: the clicking user, in sudo
            "fetch now": self.env(user=self.env.ref("base.user_admin"), su=True),
        }
        for fetcher, gateway_env in fetchers.items():
            with self.subTest(fetcher=fetcher):
                env = gateway_env(
                    context=dict(gateway_env.context, fetchmail_cron_running=True)
                )

                ticket = self._process_mail(
                    self.MADE_UP_TO,
                    f"<fetched-{fetcher.replace(' ', '-')}@test.mimer.nu>",
                    env=env,
                    model="helpdesk.ticket",
                )

                self.assertEqual(len(ticket), 1)
                self.assertFalse(ticket.category_id)
                self.assertEqual(
                    ticket.channel_id,
                    self.env.ref("helpdesk_mgmt.helpdesk_ticket_channel_email"),
                )

    def test_mail_script_mail_to_an_it_address_creates_a_ticket(self):
        self._it_forms_alias()
        # the mailgate script logs in and calls message_process, without sudo
        admin = self.env.ref("base.user_admin")

        ticket = self._process_mail(
            "it-forms-test@test.mimer.nu",
            "<mailgate@test.mimer.nu>",
            env=self.env(user=admin),
            model=False,
        )

        self.assertEqual(ticket.team_id, self.team)
        self.assertEqual(ticket.category_id, self.category_other)

    # Made-up replies to a ticket ------------------------------------------

    REPLY_REFUSED = "ärende du har tillgång till"

    def _ticket_awaiting_reply(self):
        """An IT ticket waiting for its requester, a contact without a user,
        the sender of the mails ``_process_mail`` makes up by default."""
        requester = self.env["res.partner"].create(
            {"name": "Anna Andersson", "email": "anna.andersson@mimer.nu"}
        )
        ticket = create_ticket(self.env, "Skrivaren på plan 3", requester, self.team)
        ticket.stage_id = self.env.ref("onecore_helpdesk.stage_awaiting_user")
        return ticket

    def _first_message_headers(self, ticket):
        return reply_headers(ticket.message_ids.sorted("id")[:1].message_id)

    def _outsider(self, ticket):
        """An employee who is neither the ticket's requester nor a follower."""
        employee = create_user(
            self.env, "Erik Utomstående", "erik.utomstaende@test.mimer.nu", EMPLOYEE
        )
        self.assertFalse(ticket.with_user(employee).has_access("read"))
        return employee

    def _assert_made_up_reply_is_refused(self, ticket, msg_id, **mail):
        employee = self._outsider(ticket)
        messages_before = len(ticket.message_ids)

        # a subtest, so that a missing refusal also shows what got through
        with self.subTest("refused"):
            with self.assertRaisesRegex(AccessError, self.REPLY_REFUSED):
                self._process_mail(
                    self.MADE_UP_TO,
                    msg_id,
                    subject="Re: Skrivaren på plan 3",
                    env=self.env(user=employee),
                    **mail,
                )

        ticket.invalidate_recordset()
        self.assertEqual(
            ticket.stage_id,
            self.env.ref("onecore_helpdesk.stage_awaiting_user"),
            ticket.stage_id.name,
        )
        self.assertFalse(
            self.env["mail.message"].search_count([("message_id", "=", msg_id)])
        )
        self.assertEqual(len(ticket.message_ids), messages_before)

    def test_made_up_reply_with_thread_id_to_an_unreadable_ticket_is_refused(self):
        ticket = self._ticket_awaiting_reply()

        self._assert_made_up_reply_is_refused(
            ticket,
            "<made-up-thread-id@test.mimer.nu>",
            model="helpdesk.ticket",
            thread_id=ticket.id,
        )

    def test_made_up_reply_with_reply_headers_to_an_unreadable_ticket_is_refused(self):
        ticket = self._ticket_awaiting_reply()

        self._assert_made_up_reply_is_refused(
            ticket,
            "<made-up-in-reply-to@test.mimer.nu>",
            extra_headers=self._first_message_headers(ticket),
        )

    def test_reply_by_a_follower_who_can_read_the_ticket_is_posted(self):
        ticket = self._ticket_awaiting_reply()
        employee = create_user(
            self.env, "Frida Följare", "frida.foljare@test.mimer.nu", EMPLOYEE
        )
        ticket.message_subscribe(partner_ids=employee.partner_id.ids)
        self.assertTrue(ticket.with_user(employee).has_access("read"))
        msg_id = "<follower-reply@test.mimer.nu>"

        posted = self._process_mail(
            self.MADE_UP_TO,
            msg_id,
            subject="Re: Skrivaren på plan 3",
            env=self.env(user=employee),
            model="helpdesk.ticket",
            sender="Frida Följare <frida.foljare@test.mimer.nu>",
            thread_id=ticket.id,
        )

        self.assertEqual(posted, ticket)
        message = self.env["mail.message"].search([("message_id", "=", msg_id)])
        self.assertEqual((message.model, message.res_id), ("helpdesk.ticket", ticket.id))
        self.assertEqual(message.author_id, employee.partner_id)

    # Mail from another address than the caller's ---------------------------

    AUTHOR_REFUSED = "din egen adress"

    def _follower(self, ticket):
        """An employee who follows the ticket and so may read it."""
        employee = create_user(
            self.env, "Frida Följare", "frida.foljare@test.mimer.nu", EMPLOYEE
        )
        ticket.message_subscribe(partner_ids=employee.partner_id.ids)
        self.assertTrue(ticket.with_user(employee).has_access("read"))
        return employee

    def _assert_reply_from_another_address_is_refused(
        self, ticket, user, msg_id, **mail
    ):
        messages_before = len(ticket.message_ids)

        # a subtest, so that a missing refusal also shows what got through
        with self.subTest("refused"):
            with self.assertRaisesRegex(AccessError, self.AUTHOR_REFUSED):
                self._process_mail(
                    self.MADE_UP_TO,
                    msg_id,
                    subject="Re: Skrivaren på plan 3",
                    env=self.env(user=user),
                    **mail,
                )

        ticket.invalidate_recordset()
        self.assertEqual(
            ticket.stage_id,
            self.env.ref("onecore_helpdesk.stage_awaiting_user"),
            ticket.stage_id.name,
        )
        self.assertFalse(
            self.env["mail.message"].search_count([("message_id", "=", msg_id)])
        )
        self.assertEqual(len(ticket.message_ids), messages_before)

    def test_follower_reply_with_thread_id_from_the_requester_address_is_refused(self):
        ticket = self._ticket_awaiting_reply()
        follower = self._follower(ticket)

        # From is the requester's contact, as _process_mail sends by default
        self._assert_reply_from_another_address_is_refused(
            ticket,
            follower,
            "<follower-as-requester@test.mimer.nu>",
            model="helpdesk.ticket",
            thread_id=ticket.id,
        )

    def test_follower_reply_with_reply_headers_from_a_handler_address_is_refused(self):
        ticket = self._ticket_awaiting_reply()
        follower = self._follower(ticket)
        handler = create_user(
            self.env, "IT-handläggare", "it.handlaggare@test.mimer.nu", TEAM_HANDLER
        )

        self._assert_reply_from_another_address_is_refused(
            ticket,
            follower,
            "<follower-as-handler@test.mimer.nu>",
            sender=handler.email_formatted,
            extra_headers=self._first_message_headers(ticket),
        )

        self.assertFalse(
            ticket.message_ids.filtered(lambda m: m.author_id == handler.partner_id)
        )

    def test_follower_reply_from_an_address_with_no_contact_is_refused(self):
        ticket = self._ticket_awaiting_reply()
        follower = self._follower(ticket)

        self._assert_reply_from_another_address_is_refused(
            ticket,
            follower,
            "<follower-as-nobody@test.mimer.nu>",
            model="helpdesk.ticket",
            sender="Okänd Avsändare <okand.avsandare@example.com>",
            thread_id=ticket.id,
        )

    def test_requester_reply_from_own_address_is_posted_and_marks_the_reply(self):
        requester = create_user(
            self.env, "Anna Andersson", "anna.andersson@mimer.nu", EMPLOYEE
        )
        ticket = create_ticket(
            self.env, "Skrivaren på plan 3", requester.partner_id, self.team
        )
        ticket.stage_id = self.env.ref("onecore_helpdesk.stage_awaiting_user")
        self.assertTrue(ticket.with_user(requester).has_access("read"))
        msg_id = "<requester-own-reply@test.mimer.nu>"

        posted = self._process_mail(
            self.MADE_UP_TO,
            msg_id,
            subject="Re: Skrivaren på plan 3",
            env=self.env(user=requester),
            sender=requester.email_formatted,
            extra_headers=self._first_message_headers(ticket),
        )

        self.assertEqual(posted, ticket)
        message = self.env["mail.message"].search([("message_id", "=", msg_id)])
        self.assertEqual((message.model, message.res_id), ("helpdesk.ticket", ticket.id))
        self.assertEqual(message.author_id, requester.partner_id)
        ticket.invalidate_recordset()
        self.assertEqual(
            ticket.stage_id, self.env.ref("onecore_helpdesk.stage_user_replied")
        )

    def test_reply_fetched_with_fetch_now_by_a_handler_is_posted(self):
        ticket = self._ticket_awaiting_reply()
        handler = create_user(
            self.env, "IT-handläggare", "it.handlaggare@test.mimer.nu", TEAM_HANDLER
        )
        # "Fetch now" on the incoming mail server: the clicking user, in sudo
        env = self.env(
            user=handler,
            su=True,
            context=dict(self.env.context, fetchmail_cron_running=True),
        )
        msg_id = "<fetch-now-reply@test.mimer.nu>"

        posted = self._process_mail(
            self.MADE_UP_TO,
            msg_id,
            subject="Re: Skrivaren på plan 3",
            env=env,
            extra_headers=self._first_message_headers(ticket),
        )

        self.assertEqual(posted, ticket)
        message = self.env["mail.message"].search([("message_id", "=", msg_id)])
        self.assertEqual((message.model, message.res_id), ("helpdesk.ticket", ticket.id))
        self.assertEqual(message.author_id, ticket.partner_id)
        ticket.invalidate_recordset()
        self.assertEqual(
            ticket.stage_id, self.env.ref("onecore_helpdesk.stage_user_replied")
        )

    def test_mail_script_reply_to_a_ticket_is_posted(self):
        ticket = self._ticket_awaiting_reply()
        # the mailgate script logs in and calls message_process, without sudo
        admin = self.env.ref("base.user_admin")
        msg_id = "<mailgate-reply@test.mimer.nu>"

        posted = self._process_mail(
            self.MADE_UP_TO,
            msg_id,
            subject="Re: Skrivaren på plan 3",
            env=self.env(user=admin),
            model=False,
            extra_headers=self._first_message_headers(ticket),
        )

        self.assertEqual(posted, ticket)
        message = self.env["mail.message"].search([("message_id", "=", msg_id)])
        self.assertEqual((message.model, message.res_id), ("helpdesk.ticket", ticket.id))

    def test_reply_route_with_a_thread_id_that_is_not_a_number_is_refused(self):
        # Odoo turns a missing or string id into a create route and fails on a
        # list before routing, so the check is called with the route directly
        ticket = self._ticket_awaiting_reply()
        employee = create_user(
            self.env, "Frida Följare", "frida.foljare@test.mimer.nu", EMPLOYEE
        )
        ticket.message_subscribe(partner_ids=employee.partner_id.ids)
        self.assertTrue(ticket.with_user(employee).has_access("read"))
        MailThread = self.env["mail.thread"].with_user(employee)

        for thread_id in ([ticket.id], str(ticket.id)):
            with self.subTest(thread_id=thread_id):
                route = ("helpdesk.ticket", thread_id, {}, employee.id, None)
                with self.assertRaisesRegex(AccessError, self.REPLY_REFUSED):
                    MailThread._check_ticket_mail_routes(
                        [route], {"author_id": employee.partner_id.id}
                    )
