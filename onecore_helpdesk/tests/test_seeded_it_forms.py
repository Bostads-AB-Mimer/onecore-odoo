from odoo import http
from odoo.tests import TransactionCase, tagged

from odoo.addons.base.tests.common import DISABLED_MAIL_CONTEXT, HttpCaseWithUserPortal

MODULE = "onecore_helpdesk"

YES_NO = [("yes", "Ja"), ("no", "Nej")]

# xml-id -> category xml-id, name, sequence and questions
# (name, type, required, label, selection options or None)
FORMS = {
    "form_equipment_accessories": {
        "category": "category_equipment_order",
        "name": "Beställning tillbehör",
        "sequence": 1,
        "questions": [
            ("accessories_needed", "text", True, "Vad behöver du?", None),
            ("accessories_quantity", "integer", True, "Hur många behöver du?", None),
        ],
    },
    "form_equipment_computer": {
        "category": "category_equipment_order",
        "name": "Beställning dator",
        "sequence": 2,
        "questions": [
            (
                "computer_bag",
                "selection",
                True,
                "Ange här vilken typ av väska du önskar till din bärbara dator.",
                [
                    ("bag", "Datorväska"),
                    ("backpack", "Ryggsäck"),
                    ("none", "Behöver ej väska"),
                ],
            ),
            ("computer_other_info", "char", False, "Ange övrig information", None),
        ],
    },
    "form_equipment_loan_computer": {
        "category": "category_equipment_order",
        "name": "Beställning lånedator",
        "sequence": 3,
        "questions": [
            (
                "loan_user_name",
                "char",
                True,
                "Ange namn på personen som ska använda datorn",
                None,
            ),
            (
                "loan_return_date",
                "date",
                False,
                "Ange datum när datorn ska lämnas tillbaka",
                None,
            ),
            ("loan_bag", "selection", True, "Behövs väska till datorn?", YES_NO),
        ],
    },
    "form_equipment_phone": {
        "category": "category_equipment_order",
        "name": "Beställning iPhone",
        "sequence": 4,
        "questions": [
            ("phone_wishes", "text", False, "Övriga önskemål?", None),
        ],
    },
    "form_teams_new": {
        "category": "category_teams_order",
        "name": "Beställ nytt Team",
        "sequence": 1,
        "questions": [
            ("new_team_name", "char", True, "Vad ska Teamet heta?", None),
            ("new_team_description", "text", True, "Beskrivning av Teamet:", None),
            (
                "new_team_owners",
                "text",
                True,
                "Namnge två ägare till Teamet (om möjligt)",
                None,
            ),
            (
                "new_team_visibility",
                "selection",
                True,
                "Är det ett Offentligt eller Privat Team?",
                [("public", "Offentligt"), ("private", "Privat")],
            ),
        ],
    },
    "form_teams_remove": {
        "category": "category_teams_order",
        "name": "Ta bort befintligt Team",
        "sequence": 2,
        "questions": [
            ("removed_team_name", "char", True, "Vad heter Teamet", None),
        ],
    },
    "form_property_vlan85": {
        "category": "category_property_it_order",
        "name": "Beställning VLAN85 till fastighet",
        "sequence": 1,
        "questions": [
            (
                "vlan85_switch_location",
                "text",
                True,
                "Var finns stadsnätsswitchen? Ange fastighetens namn, adress och "
                "plats/rum på adressen.",
                None,
            ),
            (
                "vlan85_switch_number",
                "char",
                False,
                "Ange numret på stadsnätsswitchen (ex 64:xxxx)",
                None,
            ),
            (
                "vlan85_free_port",
                "selection",
                False,
                "Finns det en ledig port i switchen?",
                YES_NO,
            ),
            (
                "vlan85_equipment",
                "text",
                True,
                "Vad är det för utrustning som ska installeras?",
                None,
            ),
            ("vlan85_other_info", "text", False, "Ange ev övrig information", None),
        ],
    },
    "form_property_distribution_switch": {
        "category": "category_property_it_order",
        "name": "Beställning fördelningsswitch",
        "sequence": 2,
        "questions": [
            (
                "switch_location",
                "char",
                True,
                "Var ska fördelningsswitchen sitta? Ange fastighetens namn, adress "
                "och plats/rum på adressen.",
                None,
            ),
            (
                "switch_city_switch_number",
                "char",
                False,
                "Ange om möjligt numret på den stadsnätsswitch som sitter i "
                "fastigheten (ex 64:xxxx)",
                None,
            ),
            (
                "switch_equipment",
                "text",
                True,
                "Vad är det för utrustning som ska kopplas in i fördelningsswitchen?",
                None,
            ),
            ("switch_other_info", "text", False, "Ange ev övrig information", None),
        ],
    },
    "form_property_telephony": {
        "category": "category_property_it_order",
        "name": "Beställning telefoni fastigheter",
        "sequence": 3,
        "questions": [
            (
                "telephony_city_network",
                "selection",
                True,
                "Finns stadsnät i fastigheten (VLAN85)?",
                [("yes", "Ja"), ("no", "Nej"), ("unknown", "Vet ej")],
            ),
            (
                "telephony_location",
                "text",
                True,
                "Ange var abonnemanget ska finnas: fastighet och adress",
                None,
            ),
            (
                "telephony_switch_number",
                "text",
                False,
                "Ange om möjligt numret på den stadsnätsswitch som sitter i "
                "fastigheten (ex 64:xxxx)",
                None,
            ),
        ],
    },
    "form_property_ip_addresses": {
        "category": "category_property_it_order",
        "name": "Beställning av IP-adresser",
        "sequence": 4,
        "questions": [
            (
                "ip_project_orderer",
                "char",
                False,
                "Vem på Mimer är beställare av projektet (om det inte är du)?",
                None,
            ),
        ],
    },
    "form_tenant_fault": {
        "category": "category_tenant_fault",
        "name": "Felanmälan för hyresgäster och sökande",
        "sequence": 1,
        "questions": [
            (
                "tenant_affected_scope",
                "selection",
                True,
                "Vilka påverkas?",
                [
                    ("one", "En hyresgäst"),
                    ("several", "Ett antal hyresgäster"),
                    ("all", "Alla hyresgäster"),
                ],
            ),
            (
                "tenant_impact",
                "selection",
                True,
                "Hur drabbas de?",
                [
                    ("can_work", "Kan arbeta"),
                    ("partly", "Kan delvis arbeta"),
                    ("cannot_work", "Kan inte arbeta"),
                ],
            ),
        ],
    },
}

# What a requester fills in, per form: every question, as the portal posts it
ANSWERS = {
    "form_equipment_accessories": {
        "accessories_needed": "Tre skärmar",
        "accessories_quantity": "2",
    },
    "form_equipment_computer": {
        "computer_bag": "backpack",
        "computer_other_info": "Extra laddare",
    },
    "form_equipment_loan_computer": {
        "loan_user_name": "Anna Andersson",
        "loan_return_date": "2027-01-15",
        "loan_bag": "no",
    },
    "form_equipment_phone": {"phone_wishes": "Svart telefon"},
    "form_teams_new": {
        "new_team_name": "Projekt Vinter",
        "new_team_description": "Samarbete kring vinterunderhåll",
        "new_team_owners": "Anna Andersson och Bo Svensson",
        "new_team_visibility": "private",
    },
    "form_teams_remove": {"removed_team_name": "Projekt Höst"},
    "form_property_vlan85": {
        "vlan85_switch_location": "Fastighet Eken, Storgatan 1, källaren",
        "vlan85_switch_number": "64:1234",
        "vlan85_free_port": "no",
        "vlan85_equipment": "Två accesspunkter",
        "vlan85_other_info": "Nyckel hos vaktmästaren",
    },
    "form_property_distribution_switch": {
        "switch_location": "Fastighet Björken, Lillgatan 2, rum 3",
        "switch_city_switch_number": "64:5678",
        "switch_equipment": "En kamera",
        "switch_other_info": "Ring före besök",
    },
    "form_property_telephony": {
        "telephony_city_network": "unknown",
        "telephony_location": "Fastighet Eken, Storgatan 1",
        "telephony_switch_number": "64:4321",
    },
    "form_property_ip_addresses": {"ip_project_orderer": "Kalle Karlsson"},
    "form_tenant_fault": {
        "tenant_affected_scope": "several",
        "tenant_impact": "partly",
    },
}

# Forms whose intro points IT to the management system as plain text
FORMS_WITH_MANAGEMENT_SYSTEM_INTRO = (
    "form_property_vlan85",
    "form_property_distribution_switch",
    "form_property_telephony",
)


def _stored(form_xmlid, name, raw):
    """The value a question keeps after the portal parsed the posted text."""
    type_ = next(q[1] for q in FORMS[form_xmlid]["questions"] if q[0] == name)
    return int(raw) if type_ == "integer" else raw


def _label(form_xmlid, name, raw):
    """What the ticket page shows for an answer: the option label for a
    selection, the answer itself otherwise."""
    question = next(q for q in FORMS[form_xmlid]["questions"] if q[0] == name)
    if question[4]:
        return dict(question[4])[raw]
    return raw


@tagged("onecore", "post_install", "-at_install")
class TestSeededItForms(TransactionCase):
    """The IT forms seeded for equipment, Teams, property IT and tenant faults."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Ticket = cls.env["helpdesk.ticket"]
        cls.team = cls.env.ref(f"{MODULE}.team_it")

    def _ref(self, xmlid):
        return self.env.ref(f"{MODULE}.{xmlid}")

    def _assert_seeded(self, xmlid, category_xmlid, name, sequence, questions):
        """questions: list of (name, type, required)."""
        form = self._ref(xmlid)
        self.assertEqual(form.name, name)
        self.assertEqual(form.kind, "form")
        self.assertEqual(form.category_id, self._ref(category_xmlid))
        self.assertEqual(form.sequence, sequence)
        self.assertTrue(form.show_in_portal)
        self.assertTrue(form.description, f"{xmlid} has an intro")
        self.assertEqual(
            [
                (p["name"], p["type"], bool(p.get("required")))
                for p in form.ticket_properties
            ],
            questions,
        )

    def test_each_form_is_seeded_with_its_questions(self):
        for xmlid, spec in FORMS.items():
            with self.subTest(form=xmlid):
                self._assert_seeded(
                    xmlid,
                    spec["category"],
                    spec["name"],
                    spec["sequence"],
                    [(q[0], q[1], q[2]) for q in spec["questions"]],
                )

    def test_each_question_has_its_label_and_options(self):
        for xmlid, spec in FORMS.items():
            by_name = {p["name"]: p for p in self._ref(xmlid).ticket_properties}
            for name, _type, _required, label, options in spec["questions"]:
                with self.subTest(form=xmlid, question=name):
                    self.assertEqual(by_name[name]["string"], label)
                    if options:
                        self.assertEqual(
                            [list(o) for o in by_name[name]["selection"]],
                            [list(o) for o in options],
                        )

    def test_eleven_forms_are_seeded(self):
        self.assertEqual(len(FORMS), 11)
        for xmlid in FORMS:
            self.assertTrue(self._ref(xmlid), xmlid)

    def test_question_names_are_unique_across_all_forms(self):
        seeded = {q[0] for spec in FORMS.values() for q in spec["questions"]}
        names = [
            p["name"]
            for form in self.env["helpdesk.ticket.form"].search([])
            for p in form.ticket_properties
        ]
        self.assertTrue(seeded <= set(names), "seeded questions exist")
        self.assertTrue({"port_replicator", "program"} <= set(names))
        self.assertEqual(len(names), len(set(names)), "duplicate question names")

    def test_intros_have_no_images_links_or_placeholders(self):
        for xmlid in FORMS:
            with self.subTest(form=xmlid):
                intro = self._ref(xmlid).description
                self.assertTrue(intro)
                self.assertNotIn("<img", intro)
                self.assertNotIn("<a ", intro)
                self.assertNotIn("[IT:", intro)

    def test_equipment_intros_have_no_approval_text(self):
        for xmlid, spec in FORMS.items():
            if spec["category"] != "category_equipment_order":
                continue
            with self.subTest(form=xmlid):
                intro = self._ref(xmlid).description
                self.assertNotIn("godkännande", intro)
                self.assertNotIn("din chef för", intro)
                self.assertNotIn("Exempel på datorväska", intro)

    def test_remove_team_intro_warns_that_documents_cannot_be_restored(self):
        intro = self._ref("form_teams_remove").description
        self.assertIn("kan dokument inte återskapas", intro)

    def test_property_it_intros_mention_the_management_system_as_text(self):
        for xmlid in FORMS_WITH_MANAGEMENT_SYSTEM_INTRO:
            with self.subTest(form=xmlid):
                self.assertIn("ledningssystemet", self._ref(xmlid).description)

    def test_ip_address_intro_asks_for_the_excel_template_without_a_link(self):
        intro = self._ref("form_property_ip_addresses").description
        self.assertIn("Be IT om Excel-mallen för IP-adresser", intro)
        self.assertNotIn(".xlsx", intro)

    def test_tenant_intro_forbids_personal_identity_numbers(self):
        intro = self._ref("form_tenant_fault").description
        self.assertIn("Skriv inte personnummer.", intro)

    def test_tenant_form_has_no_category_question(self):
        labels = [p["string"] for p in self._ref("form_tenant_fault").ticket_properties]
        self.assertNotIn("Kategori", labels)

    def test_tenant_ticket_without_form_gets_the_tenant_form(self):
        category = self._ref("category_tenant_fault")
        ticket = self.Ticket.create(
            {
                "name": "Hyresgäster når inte portalen",
                "description": "<p>Inloggningen fungerar inte.</p>",
                "team_id": self.team.id,
                "category_id": category.id,
                "properties": {
                    "tenant_affected_scope": "all",
                    "tenant_impact": "cannot_work",
                },
            }
        )
        self.assertEqual(ticket.form_id, self._ref("form_tenant_fault"))
        answers = {p["name"]: p.get("value") for p in ticket.read(["properties"])[0]["properties"]}
        self.assertEqual(answers["tenant_affected_scope"], "all")
        self.assertEqual(answers["tenant_impact"], "cannot_work")

    def test_equipment_category_offers_the_four_forms_in_order(self):
        category = self._ref("category_equipment_order")
        self.assertEqual(
            [f.name for f in category.form_ids.sorted("sequence")],
            [
                "Beställning tillbehör",
                "Beställning dator",
                "Beställning lånedator",
                "Beställning iPhone",
            ],
        )


@tagged("onecore", "post_install", "-at_install")
class TestSeededItFormsInPortal(HttpCaseWithUserPortal):
    """Requesters order through the seeded forms in the portal."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context=dict(cls.env.context, **DISABLED_MAIL_CONTEXT))
        cls.Ticket = cls.env["helpdesk.ticket"]
        cls.team = cls.env.ref(f"{MODULE}.team_it")
        # the portal must offer categories even when the OCA setting is off
        cls.env.ref("base.main_company").helpdesk_mgmt_portal_select_category = False
        cls.user_portal.tz = "Europe/Stockholm"

    def setUp(self):
        super().setUp()
        self.authenticate("portal", "portal")

    def _ref(self, xmlid):
        return self.env.ref(f"{MODULE}.{xmlid}")

    def _post(self, subject="Beställning från portalen", **values):
        data = {
            "csrf_token": http.Request.csrf_token(self),
            "subject": subject,
            "description": "Se frågorna nedan",
        }
        data.update(values)
        return self.url_open("/submitted/ticket", data=data, allow_redirects=False)

    def _post_form(self, xmlid, answers, subject="Beställning från portalen"):
        form = self._ref(xmlid)
        values = {f"question_{name}": value for name, value in answers.items()}
        return self._post(
            subject=subject,
            category=form.category_id.id,
            form=form.id,
            **values,
        )

    def _ticket(self, subject="Beställning från portalen"):
        return self.Ticket.search(
            [("partner_id", "=", self.partner_portal.id), ("name", "=", subject)]
        )

    def _answers(self, ticket):
        return {
            prop["name"]: prop.get("value")
            for prop in ticket.read(["properties"])[0]["properties"]
        }

    def assertRejected(self, response, message, subject="Beställning från portalen"):
        self.assertEqual(response.status_code, 200)
        self.assertIn(message, response.text)
        self.assertFalse(self._ticket(subject))

    def _assert_submitted_and_shown(self, xmlid):
        """Post the form fully answered; the ticket keeps every answer and its
        page shows each label and answer."""
        answers = ANSWERS[xmlid]
        subject = f"Beställning {xmlid}"
        response = self._post_form(xmlid, answers, subject=subject)
        ticket = self._ticket(subject)
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers["Location"].endswith(f"/my/ticket/{ticket.id}"))
        self.assertEqual(ticket.form_id, self._ref(xmlid))
        self.assertEqual(ticket.category_id, self._ref(FORMS[xmlid]["category"]))
        self.assertEqual(ticket.team_id, self.team)
        stored = self._answers(ticket)
        for name, raw in answers.items():
            self.assertEqual(stored[name], _stored(xmlid, name, raw), name)
        page = self.url_open(f"/my/ticket/{ticket.id}")
        self.assertEqual(page.status_code, 200)
        self.assertIn("Svar från formuläret", page.text)
        for name, _type, _required, label, _options in FORMS[xmlid]["questions"]:
            self.assertIn(label, page.text)
            if name in answers and _type == "selection":
                self.assertIn(_label(xmlid, name, answers[name]), page.text)

    # Required answers ----------------------------------------------------------

    def test_a_missing_required_answer_is_refused_naming_the_question(self):
        for xmlid, spec in FORMS.items():
            for name, _type, required, label, _options in spec["questions"]:
                if not required:
                    continue
                with self.subTest(form=xmlid, question=name):
                    answers = {k: v for k, v in ANSWERS[xmlid].items() if k != name}
                    subject = f"Utan {name}"
                    response = self._post_form(xmlid, answers, subject=subject)
                    self.assertRejected(
                        response, "Besvara de obligatoriska frågorna", subject
                    )
                    self.assertIn(label, response.text)

    def test_loan_computer_without_bag_answer_is_refused(self):
        answers = {
            k: v
            for k, v in ANSWERS["form_equipment_loan_computer"].items()
            if k != "loan_bag"
        }
        response = self._post_form("form_equipment_loan_computer", answers)
        self.assertRejected(response, "Behövs väska till datorn?")

    def test_accessories_without_quantity_is_refused(self):
        answers = {
            k: v
            for k, v in ANSWERS["form_equipment_accessories"].items()
            if k != "accessories_quantity"
        }
        response = self._post_form("form_equipment_accessories", answers)
        self.assertRejected(response, "Besvara de obligatoriska frågorna")
        self.assertIn("Hur många behöver du?", response.text)

    def test_tenant_form_without_impact_is_refused(self):
        answers = {
            k: v
            for k, v in ANSWERS["form_tenant_fault"].items()
            if k != "tenant_impact"
        }
        response = self._post_form("form_tenant_fault", answers)
        self.assertRejected(response, "Hur drabbas de?")

    # Fully answered ------------------------------------------------------------

    def test_equipment_forms_keep_every_answer(self):
        for xmlid in (
            "form_equipment_accessories",
            "form_equipment_computer",
            "form_equipment_loan_computer",
            "form_equipment_phone",
        ):
            with self.subTest(form=xmlid):
                self._assert_submitted_and_shown(xmlid)

    def test_loan_computer_shows_the_no_answer(self):
        self._assert_submitted_and_shown("form_equipment_loan_computer")
        ticket = self._ticket("Beställning form_equipment_loan_computer")
        page = self.url_open(f"/my/ticket/{ticket.id}")
        self.assertIn("Nej", page.text)
        self.assertEqual(self._answers(ticket)["loan_return_date"], "2027-01-15")

    def test_teams_forms_keep_every_answer(self):
        for xmlid in ("form_teams_new", "form_teams_remove"):
            with self.subTest(form=xmlid):
                self._assert_submitted_and_shown(xmlid)
        ticket = self._ticket("Beställning form_teams_new")
        page = self.url_open(f"/my/ticket/{ticket.id}")
        self.assertIn("Privat", page.text)

    def test_property_it_forms_keep_every_answer(self):
        for xmlid in (
            "form_property_vlan85",
            "form_property_distribution_switch",
            "form_property_telephony",
            "form_property_ip_addresses",
        ):
            with self.subTest(form=xmlid):
                self._assert_submitted_and_shown(xmlid)
        ticket = self._ticket("Beställning form_property_telephony")
        page = self.url_open(f"/my/ticket/{ticket.id}")
        self.assertIn("Vet ej", page.text)

    def test_tenant_form_keeps_both_answers(self):
        self._assert_submitted_and_shown("form_tenant_fault")

    # No required question ------------------------------------------------------

    def test_iphone_with_only_subject_and_description_creates_a_ticket(self):
        response = self._post_form("form_equipment_phone", {})
        ticket = self._ticket()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(ticket.form_id, self._ref("form_equipment_phone"))
        self.assertEqual(ticket.team_id, self.team)

    def test_ip_addresses_with_only_subject_and_description_creates_a_ticket(self):
        response = self._post_form("form_property_ip_addresses", {})
        ticket = self._ticket()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(ticket.form_id, self._ref("form_property_ip_addresses"))
        self.assertEqual(ticket.team_id, self.team)

    # The page ------------------------------------------------------------------

    def test_page_offers_the_new_forms_and_their_questions(self):
        response = self.url_open("/new/ticket")
        self.assertEqual(response.status_code, 200)
        for xmlid, spec in FORMS.items():
            self.assertIn(spec["name"], response.text, xmlid)
            for question in spec["questions"]:
                self.assertIn(f'name="question_{question[0]}"', response.text)
