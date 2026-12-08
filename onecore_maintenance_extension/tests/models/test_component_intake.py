"""Component rows from the OneCore component ids that core sends with create
and write, as for the ärenden an inspection creates."""

from unittest.mock import Mock, PropertyMock, patch

from psycopg2.errors import SerializationFailure

from odoo import Command
from odoo.exceptions import AccessError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase

from odoo.addons.onecore_maintenance_extension.models import maintenance
from odoo.addons.onecore_maintenance_extension.models.services import (
    component_onecore_service,
)
from odoo.addons.onecore_maintenance_extension.models.services.component_onecore_service import (
    ComponentOneCoreService,
)

from ..utils.test_utils import (
    create_external_contractor_user,
    create_facility,
    create_internal_user,
    create_lease,
    create_maintenance_team,
    create_maintenance_unit,
    create_rental_property,
    create_tenant,
)
from .services.test_component_onecore_service import _component, _room
from .test_maintenance_request_component import FACILITY_ID, UNIT_ID

RENTAL_ID = "406-096-04-0101"
MAINTENANCE_LOGGER = "odoo.addons.onecore_maintenance_extension.models.maintenance"


@tagged("onecore")
class TestComponentIntake(TransactionCase):
    def setUp(self):
        super().setUp()
        component_onecore_service._room_components_cache.clear()
        self.addCleanup(component_onecore_service._room_components_cache.clear)

        self.api = Mock()
        self.api.fetch_rooms.return_value = [
            _room("room-kok", "KÖK", 1),
            _room("room-bad", "Badrum", 2),
        ]
        self.api.parallel_get_json.return_value = [
            [
                _component("comp-frys", "Frys", "Frysskåp fristående", xpand_code="FRY01"),
                _component("comp-spis", "Spis", "Elspis"),
            ],
            [_component("comp-golv", "Golv", "Klinker", "SURFACE")],
        ]
        patcher = patch.object(
            ComponentOneCoreService, "api", new_callable=PropertyMock, return_value=self.api
        )
        patcher.start()
        self.addCleanup(patcher.stop)

        # The integration user is an equipment manager; root is in the
        # contractor group
        self.manager = create_internal_user(self.env)
        self.rental_property = create_rental_property(
            self.env, rental_property_id=RENTAL_ID
        )

    def _vals(self, component_ids=None, **kwargs):
        """Values the way core creates an inspection's ärenden."""
        vals = {
            "name": "Besiktning 123 – Resursgrupp",
            "space_caption": "Lägenhet",
            "description": "<p>Skadade komponenter</p>",
            # A string id, as core sends it
            "rental_property_id": str(self.rental_property.id),
            "maintenance_request_category_id": self.env.ref(
                "onecore_maintenance_extension.category_1"
            ).id,
            "priority_expanded": "7",
        }
        if component_ids is not None:
            vals["onecore_component_ids"] = component_ids
        vals.update(kwargs)
        return vals

    def _create(self, component_ids=None, **kwargs):
        requests = self.env["maintenance.request"].with_user(self.manager).create(
            self._vals(component_ids, **kwargs)
        )
        # Re-browse: create() returns a recordset whose context skips chatter
        # tracking on later writes
        return self.env["maintenance.request"].with_user(self.manager).browse(requests.id)

    def _notes(self, request):
        return self.env["mail.message"].search(
            [
                ("model", "=", "maintenance.request"),
                ("res_id", "=", request.id),
                ("body", "ilike", "kunde inte kopplas"),
            ]
        )

    def _linked(self, request):
        return sorted(request.component_ids.mapped("onecore_component_id"))

    def test_create_links_the_components_with_the_grids_values(self):
        request = self._create(["comp-frys", "comp-golv"])

        self.assertEqual(
            [
                (
                    row.onecore_component_id,
                    row.installation_id,
                    row.rental_id,
                    row.space_id,
                    row.space_name,
                    row.space_sequence,
                    row.component_name,
                    row.subtype_name,
                    row.subtype_xpand_code,
                    row.category_type,
                )
                for row in request.component_ids.sorted("space_sequence")
            ],
            [
                (
                    "comp-frys", "inst-comp-frys", RENTAL_ID, "room-kok", "Kök", 0,
                    "Frys", "Frysskåp fristående", "FRY01", "EQUIPMENT",
                ),
                (
                    "comp-golv", "inst-comp-golv", RENTAL_ID, "room-bad", "Badrum", 1,
                    "Golv", "Klinker", False, "SURFACE",
                ),
            ],
        )
        self.assertFalse(self._notes(request))
        # Only rows matched from a Mina sidor equipment code are auto-matched
        self.assertEqual(request.component_ids.mapped("auto_matched"), [False, False])

    def test_resubmit_adds_only_the_new_components(self):
        request = self._create(["comp-frys", "comp-spis"])

        # Core sends the full list every time
        request.write(
            {
                "description": "<p>Skadade komponenter, nu tre</p>",
                "onecore_component_ids": ["comp-frys", "comp-spis", "comp-golv"],
            }
        )

        self.assertEqual(self._linked(request), ["comp-frys", "comp-golv", "comp-spis"])
        self.assertFalse(self._notes(request))

    def test_resubmit_with_everything_linked_asks_onecore_nothing(self):
        request = self._create(["comp-frys", "comp-spis"])
        component_onecore_service._room_components_cache.clear()
        self.api.reset_mock()

        request.write({"onecore_component_ids": ["comp-spis", "comp-frys"]})

        self.assertEqual(self._linked(request), ["comp-frys", "comp-spis"])
        self.api.fetch_rooms.assert_not_called()

    def test_resubmit_never_removes_rows(self):
        request = self._create(["comp-frys", "comp-spis"])
        request.write(
            {
                "component_ids": [
                    Command.create(
                        {
                            "onecore_component_id": "comp-golv",
                            "component_name": "Golv",
                            "rental_id": RENTAL_ID,
                            "note": "Spricka vid tröskeln",
                        }
                    )
                ]
            }
        )

        # Fewer ids than before, and not the one chosen in the grid
        request.write(
            {"description": "<p>Bara frysen</p>", "onecore_component_ids": ["comp-frys"]}
        )

        self.assertEqual(self._linked(request), ["comp-frys", "comp-golv", "comp-spis"])
        golv = request.component_ids.filtered(
            lambda row: row.onecore_component_id == "comp-golv"
        )
        self.assertEqual(golv.note, "Spricka vid tröskeln")

    def test_component_chosen_in_the_grid_is_not_linked_twice(self):
        request = self._create()
        request.write(
            {
                "component_ids": [
                    Command.create(
                        {
                            "onecore_component_id": "comp-frys",
                            "component_name": "Frys",
                            "rental_id": RENTAL_ID,
                        }
                    )
                ]
            }
        )
        self.env.flush_all()

        request.write({"onecore_component_ids": ["comp-frys", "comp-spis"]})
        self.env.flush_all()

        self.assertEqual(self._linked(request), ["comp-frys", "comp-spis"])

    def test_grid_and_component_ids_in_one_write_link_once(self):
        request = self._create()

        request.write(
            {
                "component_ids": [
                    Command.create(
                        {
                            "onecore_component_id": "comp-frys",
                            "component_name": "Frys",
                            "rental_id": RENTAL_ID,
                        }
                    )
                ],
                "onecore_component_ids": ["comp-frys"],
            }
        )
        self.env.flush_all()

        self.assertEqual(self._linked(request), ["comp-frys"])

    def test_component_linked_by_a_concurrent_transaction_is_skipped(self):
        request = self._create()
        # This transaction has read the rows: none yet
        self.assertFalse(request.component_ids)
        # Meanwhile another transaction links comp-frys
        self.env.cr.execute(
            "INSERT INTO maintenance_request_component"
            " (maintenance_request_id, onecore_component_id, component_name)"
            " VALUES (%s, 'comp-frys', 'Frys från en annan transaktion')",
            [request.id],
        )

        request.write({"onecore_component_ids": ["comp-frys", "comp-spis"]})

        request.invalidate_recordset(["component_ids"])
        self.assertEqual(self._linked(request), ["comp-frys", "comp-spis"])
        frys = request.component_ids.filtered(
            lambda row: row.onecore_component_id == "comp-frys"
        )
        self.assertEqual(frys.component_name, "Frys från en annan transaktion")

    def test_a_database_error_during_the_lookup_is_raised_for_a_retry(self):
        # E.g. a serialization failure when the OneCore token is refreshed:
        # Odoo rolls back and retries the whole call
        self.api.fetch_rooms.side_effect = SerializationFailure(
            "could not serialize access due to concurrent update"
        )

        with self.assertRaises(SerializationFailure):
            self._create(["comp-frys"])

    def test_unknown_and_uninstalled_components_get_a_note(self):
        removed = _component("comp-gammal", "Spis", "Elspis")
        removed["componentInstallations"][0]["deinstallationDate"] = "2025-01-01"
        self.api.parallel_get_json.return_value = [
            [_component("comp-frys", "Frys", "Frysskåp"), removed],
            [],
        ]

        with self.assertLogs(MAINTENANCE_LOGGER, "WARNING") as logs:
            request = self._create(["comp-frys", "comp-okand", "comp-gammal"])

        self.assertEqual(self._linked(request), ["comp-frys"])
        note = self._notes(request)
        self.assertEqual(len(note), 1)
        self.assertIn(
            "2 komponenter hittades inte i OneCore och kunde inte kopplas till ärendet. "
            "Välj rätt komponenter under Rum och komponenter.",
            note.body,
        )
        self.assertIn("not found in OneCore", "\n".join(logs.output))

    def test_components_in_a_room_that_failed_to_load_get_their_own_note(self):
        self.api.parallel_get_json.return_value = [
            [_component("comp-frys", "Frys", "Frysskåp")],
            # Badrum failed to load
            None,
        ]

        with self.assertLogs(MAINTENANCE_LOGGER, "WARNING") as logs:
            request = self._create(["comp-frys", "comp-golv"])

        self.assertEqual(self._linked(request), ["comp-frys"])
        self.assertIn(
            "1 komponent kunde inte kopplas till ärendet eftersom alla rum inte kunde "
            "hämtas från OneCore.",
            self._notes(request).body,
        )
        self.assertIn("some rooms failed to load", "\n".join(logs.output))

    def test_onecore_down_still_creates_the_request_with_a_note(self):
        self.api.fetch_rooms.side_effect = Exception("503 Service Unavailable")

        request = self._create(["comp-frys", "comp-spis"])

        self.assertTrue(request.exists())
        self.assertFalse(request.component_ids)
        note = self._notes(request).body
        self.assertIn(
            "2 komponenter kunde inte kopplas till ärendet eftersom OneCore inte svarade. "
            "Försök igen senare under Rum och komponenter.",
            note,
        )

    def test_onecore_down_on_resubmit_still_saves_the_description(self):
        request = self._create()
        self.api.fetch_rooms.side_effect = Exception("503 Service Unavailable")

        request.write(
            {
                "description": "<p>Ny beskrivning</p>",
                "onecore_component_ids": ["comp-frys"],
            }
        )

        self.assertIn("Ny beskrivning", request.description)
        self.assertFalse(request.component_ids)
        self.assertEqual(len(self._notes(request)), 1)

    def test_request_without_rental_object_gets_a_note(self):
        with self.assertLogs(MAINTENANCE_LOGGER, "WARNING") as logs:
            request = self._create(["comp-frys"], rental_property_id=False)

        self.assertFalse(request.component_ids)
        self.assertIn(
            "1 komponent kunde inte kopplas till ärendet eftersom ärendet saknar ett "
            "objekt med id i OneCore.",
            self._notes(request).body,
        )
        self.assertIn("no OneCore object id", "\n".join(logs.output))
        self.api.fetch_rooms.assert_not_called()

    def _unit_vals(self, property_object_id=UNIT_ID):
        unit = create_maintenance_unit(
            self.env,
            name="TVÄTTSTUGA",
            caption="Tvättstuga",
            property_object_id=property_object_id,
        )
        # A string id, as core sends it
        return {
            "space_caption": "Tvättstuga",
            "rental_property_id": False,
            "maintenance_unit_id": str(unit.id),
        }

    def test_unit_request_links_its_components_as_one_room(self):
        self.api.fetch_components_by_room.return_value = [
            _component("comp-tvatt", "Tvättmaskin", "Tvättmaskin 8 kg"),
            _component("comp-tork", "Torktumlare", "Kondenstumlare"),
        ]

        request = self._create(["comp-tvatt"], **self._unit_vals())

        self.assertEqual(
            [
                (
                    row.onecore_component_id,
                    row.rental_id,
                    row.space_id,
                    row.space_name,
                    row.space_sequence,
                    row.component_name,
                )
                for row in request.component_ids
            ],
            # The room the grid shows for the unit: the unit itself
            [("comp-tvatt", UNIT_ID, UNIT_ID, "Tvättstuga", 0, "Tvättmaskin")],
        )
        self.api.fetch_components_by_room.assert_called_once_with(UNIT_ID)
        self.api.fetch_rooms.assert_not_called()
        self.assertFalse(self._notes(request))

    def test_unit_request_without_property_object_id_gets_a_note(self):
        request = self._create(["comp-tvatt"], **self._unit_vals(property_object_id=False))

        self.assertFalse(request.component_ids)
        self.assertIn(
            "eftersom ärendet saknar ett objekt med id i OneCore.",
            self._notes(request).body,
        )
        self.api.fetch_components_by_room.assert_not_called()

    def test_unit_request_with_onecore_down_gets_a_note(self):
        self.api.fetch_components_by_room.side_effect = Exception("503 Service Unavailable")

        request = self._create(["comp-tvatt"], **self._unit_vals())

        self.assertTrue(request.exists())
        self.assertFalse(request.component_ids)
        self.assertIn("eftersom OneCore inte svarade", self._notes(request).body)

    def test_facility_request_links_the_components_of_its_rooms(self):
        facility = create_facility(self.env, facility_id=FACILITY_ID)
        self.api.fetch_rooms_by_facility_id.return_value = [_room("room-kontor", "KONTOR", 1)]
        self.api.parallel_get_json.return_value = [
            [_component("comp-golv", "Golv", "Linoleum", "SURFACE")]
        ]

        request = self._create(
            ["comp-golv"],
            space_caption="Lokal",
            rental_property_id=False,
            facility_id=str(facility.id),
        )

        row = request.component_ids
        self.assertEqual(
            (row.rental_id, row.space_id, row.space_name),
            (FACILITY_ID, "room-kontor", "Kontor"),
        )
        self.api.fetch_rooms_by_facility_id.assert_called_once_with(FACILITY_ID)
        self.api.fetch_rooms.assert_not_called()

    def test_unit_request_puts_the_note_on_its_row(self):
        self.api.fetch_components_by_room.return_value = [
            _component("comp-tvatt", "Tvättmaskin", "Tvättmaskin 8 kg"),
        ]

        request = self._create(
            onecore_components=[{"id": "comp-tvatt", "note": "Läcker"}],
            **self._unit_vals(),
        )

        row = request.component_ids
        self.assertEqual(
            (row.onecore_component_id, row.rental_id, row.note),
            ("comp-tvatt", UNIT_ID, "Läcker"),
        )

    def test_facility_request_puts_the_note_on_its_row(self):
        facility = create_facility(self.env, facility_id=FACILITY_ID)
        self.api.fetch_rooms_by_facility_id.return_value = [_room("room-kontor", "KONTOR", 1)]
        self.api.parallel_get_json.return_value = [
            [_component("comp-golv", "Golv", "Linoleum", "SURFACE")]
        ]

        request = self._create(
            onecore_components=[{"id": "comp-golv", "note": "Spricka"}],
            space_caption="Lokal",
            rental_property_id=False,
            # A string id, as core sends it
            facility_id=str(facility.id),
        )

        row = request.component_ids
        self.assertEqual(
            (row.onecore_component_id, row.rental_id, row.note),
            ("comp-golv", FACILITY_ID, "Spricka"),
        )

    def test_request_without_the_room_grid_gets_a_note(self):
        # A rental object alone isn't enough: the Utrymme decides
        with self.assertLogs(MAINTENANCE_LOGGER, "WARNING") as logs:
            request = self._create(["comp-frys"], space_caption="Fastighet")

        self.assertFalse(request.component_ids)
        self.assertIn(
            "1 komponent kunde inte kopplas till ärendet eftersom dess Utrymme inte "
            "har Rum och komponenter.",
            self._notes(request).body,
        )
        self.assertIn("space has no room grid", "\n".join(logs.output))
        self.api.fetch_rooms.assert_not_called()

    def test_resubmit_on_a_unit_request_adds_only_the_new_components(self):
        self.api.fetch_components_by_room.return_value = [
            _component("comp-tvatt", "Tvättmaskin", "Tvättmaskin 8 kg"),
            _component("comp-tork", "Torktumlare", "Kondenstumlare"),
        ]
        request = self._create(["comp-tvatt"], **self._unit_vals())
        component_onecore_service._room_components_cache.clear()

        # Core sends the full list every time
        request.write({"onecore_component_ids": ["comp-tvatt", "comp-tork"]})

        self.assertEqual(self._linked(request), ["comp-tork", "comp-tvatt"])
        self.assertEqual(set(request.component_ids.mapped("space_id")), {UNIT_ID})
        self.assertEqual(self.api.fetch_components_by_room.call_count, 2)
        self.assertFalse(self._notes(request))

    def test_values_that_are_not_component_ids_are_ignored(self):
        request = self._create([None, 5, "", "comp-frys", "comp-frys", {"id": "comp-spis"}])

        self.assertEqual(self._linked(request), ["comp-frys"])
        self.assertFalse(self._notes(request))

    def test_a_value_that_is_not_a_list_is_ignored(self):
        request = self._create("comp-frys")
        request.write({"onecore_component_ids": False})

        self.assertFalse(request.component_ids)
        self.assertFalse(self._notes(request))
        self.api.fetch_rooms.assert_not_called()

    def test_no_or_empty_component_ids_ask_onecore_nothing(self):
        request = self._create([])
        request.write({"description": "<p>Ändrad beskrivning</p>"})
        request.write({"onecore_component_ids": []})

        self.assertFalse(request.component_ids)
        self.api.fetch_rooms.assert_not_called()

    def test_the_note_notifies_no_one(self):
        request = self._create()
        watcher = create_internal_user(self.env)
        request.message_subscribe(
            partner_ids=watcher.partner_id.ids,
            subtype_ids=self.env.ref("mail.mt_note").ids,
        )
        # The watcher does get ordinary notes
        control = request.message_post(body="Kontroll", subtype_xmlid="mail.mt_note")
        self.assertIn(watcher.partner_id, control.notification_ids.res_partner_id)

        request.write({"onecore_component_ids": ["comp-okand"]})

        note = self._notes(request)
        self.assertEqual(len(note), 1)
        self.assertIn("1 komponent hittades inte i OneCore", note.body)
        self.assertEqual(note.subtype_id, self.env.ref("mail.mt_note"))
        self.assertFalse(
            self.env["mail.notification"].search([("mail_message_id", "=", note.id)])
        )

    def test_create_of_several_requests_links_each_its_own_components(self):
        requests = self.env["maintenance.request"].with_user(self.manager).create(
            [
                self._vals(name="Besiktning 123 – Utan komponenter"),
                self._vals(["comp-frys"], name="Besiktning 123 – Kök"),
                self._vals(["comp-golv", "comp-spis"], name="Besiktning 123 – Golv"),
            ]
        )

        self.assertEqual(
            [self._linked(request) for request in requests],
            [[], ["comp-frys"], ["comp-golv", "comp-spis"]],
        )

    def test_write_on_several_requests_links_the_components_on_each(self):
        first = self._create(["comp-frys"])
        second = self._create()

        (first | second).write({"onecore_component_ids": ["comp-frys", "comp-spis"]})

        self.assertEqual(self._linked(first), ["comp-frys", "comp-spis"])
        self.assertEqual(self._linked(second), ["comp-frys", "comp-spis"])

    def _contractor_request(self):
        contractor = create_external_contractor_user(self.env)
        team = create_maintenance_team(self.env, member_ids=[Command.link(contractor.id)])
        return contractor, self._create(maintenance_team_id=team.id)

    def test_contractor_adds_components_to_their_teams_request(self):
        contractor, request = self._contractor_request()

        request.with_user(contractor).write({"onecore_component_ids": ["comp-frys"]})

        self.assertEqual(self._linked(request), ["comp-frys"])

    def test_contractor_cannot_add_components_once_utford(self):
        contractor, request = self._contractor_request()
        # A resource first: an ärende can't be Utförd without one
        request.write({"user_id": self.manager.id})
        request.write({"stage_id": self.env.ref("maintenance.stage_5").id})

        with self.assertRaises(AccessError) as error:
            request.with_user(contractor).write({"onecore_component_ids": ["comp-frys"]})

        # The guard on the component rows, not a record rule
        self.assertIn("Entreprenörer kan inte ändra komponenter", str(error.exception))
        self.assertFalse(request.component_ids)

    # auto_matched: set by the server only

    def test_client_value_for_auto_matched_on_create_is_dropped(self):
        request = self._create()

        request.write(
            {
                "component_ids": [
                    Command.create(
                        {
                            "onecore_component_id": "comp-frys",
                            "component_name": "Frys",
                            "rental_id": RENTAL_ID,
                            "auto_matched": True,
                        }
                    )
                ]
            }
        )

        self.assertEqual(request.component_ids.mapped("auto_matched"), [False])

    def test_client_value_for_auto_matched_on_write_is_dropped(self):
        request = self._create(["comp-frys"])
        row = request.component_ids

        row.write({"auto_matched": True})

        row.invalidate_recordset(["auto_matched"])
        self.assertFalse(row.auto_matched)

    def test_the_server_can_set_auto_matched(self):
        request = self._create(["comp-frys"])
        row = request.component_ids

        row.sudo().write({"auto_matched": True})

        row.invalidate_recordset(["auto_matched"])
        self.assertTrue(row.auto_matched)

    # onecore_components: component ids with a note for each new row

    def _row_notes(self, request):
        return sorted(
            (row.onecore_component_id, row.note) for row in request.component_ids
        )

    def test_create_puts_each_note_on_its_row(self):
        request = self._create(
            onecore_components=[
                {"id": "comp-frys", "note": "Dörren sluter inte"},
                {"id": "comp-golv", "note": None},
            ]
        )

        self.assertEqual(
            self._row_notes(request),
            [("comp-frys", "Dörren sluter inte"), ("comp-golv", False)],
        )
        self.assertFalse(self._notes(request))

    def test_component_notes_are_stripped_and_blank_or_non_text_is_empty(self):
        request = self._create(
            onecore_components=[
                {"id": "comp-frys", "note": "  Isig \n"},
                {"id": "comp-spis", "note": "   "},
                {"id": "comp-golv", "note": 5},
            ]
        )

        self.assertEqual(
            self._row_notes(request),
            [("comp-frys", "Isig"), ("comp-golv", False), ("comp-spis", False)],
        )

    def test_component_ids_and_components_are_both_linked(self):
        request = self._create(
            ["comp-spis"], onecore_components=[{"id": "comp-frys", "note": "Isig"}]
        )

        self.assertEqual(self._linked(request), ["comp-frys", "comp-spis"])
        self.assertEqual(
            self._row_notes(request), [("comp-frys", "Isig"), ("comp-spis", False)]
        )

    def test_component_sent_under_both_keys_is_one_row_with_the_note(self):
        request = self._create(
            ["comp-frys"], onecore_components=[{"id": "comp-frys", "note": "Isig"}]
        )

        self.assertEqual(self._row_notes(request), [("comp-frys", "Isig")])

    def test_repeated_component_keeps_its_first_non_empty_note(self):
        request = self._create(
            onecore_components=[
                {"id": "comp-frys", "note": None},
                {"id": "comp-frys", "note": "Isig"},
                {"id": "comp-frys", "note": "Dörren sluter inte"},
            ]
        )

        self.assertEqual(self._row_notes(request), [("comp-frys", "Isig")])

    def test_create_of_several_requests_puts_each_its_own_note(self):
        requests = self.env["maintenance.request"].with_user(self.manager).create(
            [
                self._vals(name="Besiktning 123 – Utan komponenter"),
                self._vals(
                    name="Besiktning 123 – Kök",
                    onecore_components=[{"id": "comp-frys", "note": "Isig"}],
                ),
                self._vals(
                    name="Besiktning 123 – Golv",
                    onecore_components=[{"id": "comp-golv", "note": "Spricka"}],
                ),
            ]
        )

        self.assertEqual(
            [self._row_notes(request) for request in requests],
            [[], [("comp-frys", "Isig")], [("comp-golv", "Spricka")]],
        )

    def test_component_entries_without_an_id_are_ignored(self):
        request = self._create(
            onecore_components=[
                None,
                5,
                "",
                {"id": 5},
                {"note": "x"},
                {"id": ""},
                {"id": "comp-frys"},
                "comp-spis",
            ]
        )

        self.assertEqual(self._linked(request), ["comp-frys", "comp-spis"])
        self.assertFalse(self._notes(request))

    def test_resubmit_keeps_a_changed_note_and_notes_the_new_row(self):
        request = self._create(onecore_components=[{"id": "comp-frys", "note": "Isig"}])
        request.component_ids.write({"note": "Ändrad av handläggare"})

        request.write(
            {
                "onecore_components": [
                    {"id": "comp-frys", "note": "Isig"},
                    {"id": "comp-spis", "note": "Plattan värmer inte"},
                ]
            }
        )

        self.assertEqual(
            self._row_notes(request),
            [
                ("comp-frys", "Ändrad av handläggare"),
                ("comp-spis", "Plattan värmer inte"),
            ],
        )

    def test_resubmit_does_not_fill_an_empty_note_on_a_linked_row(self):
        request = self._create()
        request.write(
            {
                "component_ids": [
                    Command.create(
                        {
                            "onecore_component_id": "comp-golv",
                            "component_name": "Golv",
                            "rental_id": RENTAL_ID,
                        }
                    )
                ]
            }
        )

        request.write({"onecore_components": [{"id": "comp-golv", "note": "Spricka"}]})

        self.assertEqual(self._row_notes(request), [("comp-golv", False)])

    def test_write_adds_a_row_with_its_note(self):
        request = self._create()

        request.write(
            {"onecore_components": [{"id": "comp-spis", "note": "Plattan värmer inte"}]}
        )

        self.assertEqual(
            self._row_notes(request), [("comp-spis", "Plattan värmer inte")]
        )

    def test_write_on_several_requests_puts_the_note_on_each(self):
        first = self._create()
        second = self._create()

        (first | second).write({"onecore_components": [{"id": "comp-spis", "note": "N"}]})

        self.assertEqual(self._row_notes(first), [("comp-spis", "N")])
        self.assertEqual(self._row_notes(second), [("comp-spis", "N")])

    def test_unknown_component_with_a_note_gets_a_chatter_note(self):
        request = self._create(onecore_components=[{"id": "comp-okand", "note": "x"}])

        self.assertFalse(request.component_ids)
        self.assertIn("1 komponent hittades inte i OneCore", self._notes(request).body)

    def test_onecore_down_with_component_notes_still_creates_the_request(self):
        self.api.fetch_rooms.side_effect = Exception("503 Service Unavailable")

        request = self._create(onecore_components=[{"id": "comp-frys", "note": "Isig"}])

        self.assertTrue(request.exists())
        self.assertFalse(request.component_ids)
        self.assertIn(
            "1 komponent kunde inte kopplas till ärendet eftersom OneCore inte svarade.",
            self._notes(request).body,
        )

    def test_components_that_are_not_a_list_are_ignored_with_a_warning(self):
        with self.assertLogs(MAINTENANCE_LOGGER, "WARNING") as logs:
            request = self._create(None, onecore_components="comp-frys")

        self.assertIn(
            "Ignoring onecore_components 'comp-frys' on maintenance request",
            "\n".join(logs.output),
        )
        self.assertFalse(request.component_ids)
        self.assertFalse(self._notes(request))
        self.api.fetch_rooms.assert_not_called()

    def test_a_value_that_is_not_a_list_is_warned_about_once_per_write(self):
        first = self._create()
        second = self._create()

        with self.assertLogs(MAINTENANCE_LOGGER, "WARNING") as logs:
            (first | second).write({"onecore_components": "comp-spis"})

        self.assertEqual(
            [
                record.getMessage()
                for record in logs.records
                if "not a list" in record.getMessage()
            ],
            [
                "Ignoring onecore_components 'comp-spis' on maintenance request "
                f"{[first.id, second.id]}: not a list"
            ],
        )
        self.assertFalse((first | second).component_ids)

    def test_the_create_log_leaves_out_component_notes(self):
        note = "Hyresgästen har en hund"

        # Patched rather than assertLogs, which captures no INFO line from
        # this logger on Odoo 19.0-20260324
        with patch.object(maintenance._logger, "info") as info:
            request = self._create(onecore_components=[{"id": "comp-frys", "note": note}])

        output = str(info.call_args_list)
        self.assertIn("Creating maintenance requests", output)
        self.assertNotIn(note, output)
        # The note itself is still saved
        self.assertEqual(self._row_notes(request), [("comp-frys", note)])

    # A Mina sidor fault report: the equipment code ticks the flat's components

    def _mina_sidor_vals(self, equipment_code, **kwargs):
        """Values the way core creates a Mina sidor ärende (odoo-adapter
        createWorkOrderRecord), with a tenant without a phone so no creation
        SMS is sent."""
        lease = create_lease(self.env)
        tenant = create_tenant(self.env)
        vals = {
            # String ids, as core sends them
            "rental_property_id": str(self.rental_property.id),
            "lease_id": str(lease.id),
            "tenant_id": str(tenant.id),
            "maintenance_unit_id": False,
            "hearing_impaired": False,
            "call_between": "08:00 - 17:00",
            "pet": "Nej",
            "space_code": "KÖ",
            "equipment_code": equipment_code,
            "description": "Den läcker vatten",
            "images": [],
            "name": "Felanmäld Lägenhet - Diskmaskin",
            "master_key": True,
            "space_caption": "Lägenhet",
            "maintenance_team_id": self.env.ref("onecore_maintenance_extension.1").id,
            "maintenance_request_category_id": self.env.ref(
                "onecore_maintenance_extension.category_1"
            ).id,
            "creation_origin": "mimer-nu",
        }
        vals.update(kwargs)
        return vals

    def _create_mina_sidor(self, equipment_code, **kwargs):
        created = self.env["maintenance.request"].with_user(self.manager).create(
            self._mina_sidor_vals(equipment_code, **kwargs)
        )
        return self.env["maintenance.request"].with_user(self.manager).browse(created.id)

    def _component_notes(self, request):
        """Every intake note: unlinked ids and components not pre-ticked."""
        return self.env["mail.message"].search(
            [
                ("model", "=", "maintenance.request"),
                ("res_id", "=", request.id),
                ("body", "ilike", "Rum och komponenter"),
            ]
        )

    def _kitchen(self, *components):
        self.api.fetch_rooms.return_value = [_room("room-kok", "KÖK", 1)]
        self.api.parallel_get_json.return_value = [list(components)]

    def _rows(self, request):
        return [
            (row.onecore_component_id, row.component_name, row.space_name, row.auto_matched)
            for row in request.component_ids.sorted(lambda r: (r.space_sequence, r.id))
        ]

    def test_dishwasher_report_ticks_the_flats_dishwasher(self):
        self._kitchen(
            _component("comp-disk", "Diskmaskin", "Diskmaskin 60 cm"),
            _component("comp-spis", "Spis", "Elspis"),
        )

        request = self._create_mina_sidor("DM")

        self.assertEqual(self._rows(request), [("comp-disk", "Diskmaskin", "Kök", True)])
        row = request.component_ids
        self.assertEqual(
            (row.rental_id, row.space_id, row.space_sequence, row.installation_id),
            (RENTAL_ID, "room-kok", 0, "inst-comp-disk"),
        )
        self.assertFalse(self._component_notes(request))

    def test_several_codes_tick_each_their_component(self):
        self._kitchen(
            _component("comp-disk", "Diskmaskin", "Diskmaskin 60 cm"),
            _component("comp-spis", "Spis", "Elspis"),
            _component("comp-frys", "Frys", "Frysskåp"),
        )

        request = self._create_mina_sidor("DM, SP")

        self.assertEqual(
            sorted(self._rows(request)),
            [
                ("comp-disk", "Diskmaskin", "Kök", True),
                ("comp-spis", "Spis", "Kök", True),
            ],
        )

    def test_dishwashers_in_two_rooms_are_both_ticked(self):
        self.api.parallel_get_json.return_value = [
            [_component("comp-disk-kok", "Diskmaskin", "Diskmaskin 60 cm")],
            [_component("comp-disk-bad", "Diskmaskin", "Diskmaskin 45 cm")],
        ]

        request = self._create_mina_sidor("DM")

        self.assertEqual(
            self._rows(request),
            [
                ("comp-disk-kok", "Diskmaskin", "Kök", True),
                ("comp-disk-bad", "Diskmaskin", "Badrum", True),
            ],
        )

    def test_onecore_down_still_creates_the_report_with_a_note(self):
        self.api.fetch_rooms.side_effect = Exception("503 Service Unavailable")

        with self.assertLogs(MAINTENANCE_LOGGER, "WARNING"):
            request = self._create_mina_sidor("DM")

        self.assertTrue(request.exists())
        self.assertFalse(request.component_ids)
        note = self._component_notes(request)
        self.assertEqual(len(note), 1)
        self.assertIn(
            "Felanmälans komponenter kunde inte förbockas eftersom OneCore inte svarade. "
            "Välj dem under Rum och komponenter.",
            note.body,
        )

    def test_no_match_while_a_room_failed_to_load_gets_a_note(self):
        self.api.parallel_get_json.return_value = [
            [_component("comp-frys", "Frys", "Frysskåp")],
            # Badrum failed to load
            None,
        ]

        request = self._create_mina_sidor("DM")

        self.assertFalse(request.component_ids)
        note = self._component_notes(request)
        self.assertEqual(len(note), 1)
        self.assertIn(
            "Felanmälans komponenter kunde inte förbockas eftersom alla rum inte kunde "
            "hämtas från OneCore. Välj dem under Rum och komponenter.",
            note.body,
        )

    def test_a_match_in_a_loaded_room_is_enough(self):
        self.api.parallel_get_json.return_value = [
            [_component("comp-disk", "Diskmaskin", "Diskmaskin 60 cm")],
            None,
        ]

        request = self._create_mina_sidor("DM")

        self.assertEqual(self._rows(request), [("comp-disk", "Diskmaskin", "Kök", True)])
        self.assertFalse(self._component_notes(request))

    def test_component_ids_from_core_win_over_the_equipment_code(self):
        self._kitchen(
            _component("comp-frys", "Frys", "Frysskåp"),
            _component("comp-disk", "Diskmaskin", "Diskmaskin 60 cm"),
        )

        request = self._create_mina_sidor("DM", onecore_component_ids=["comp-frys"])

        self.assertEqual(self._rows(request), [("comp-frys", "Frys", "Kök", False)])

    def test_empty_component_ids_still_tick_by_equipment_code(self):
        self._kitchen(_component("comp-disk", "Diskmaskin", "Diskmaskin 60 cm"))

        request = self._create_mina_sidor("DM", onecore_component_ids=[])

        self.assertEqual(self._rows(request), [("comp-disk", "Diskmaskin", "Kök", True)])

    def test_components_from_core_win_over_the_equipment_code(self):
        self._kitchen(
            _component("comp-frys", "Frys", "Frysskåp"),
            _component("comp-disk", "Diskmaskin", "Diskmaskin 60 cm"),
        )

        request = self._create_mina_sidor(
            "DM", onecore_components=[{"id": "comp-frys", "note": "Isig"}]
        )

        self.assertEqual(self._rows(request), [("comp-frys", "Frys", "Kök", False)])
        self.assertEqual(request.component_ids.note, "Isig")

    def test_components_without_an_id_still_tick_by_equipment_code(self):
        self._kitchen(_component("comp-disk", "Diskmaskin", "Diskmaskin 60 cm"))

        request = self._create_mina_sidor("DM", onecore_components=[{"id": ""}])

        self.assertEqual(self._rows(request), [("comp-disk", "Diskmaskin", "Kök", True)])

    def test_empty_components_still_tick_by_equipment_code(self):
        self._kitchen(_component("comp-disk", "Diskmaskin", "Diskmaskin 60 cm"))

        request = self._create_mina_sidor("DM", onecore_components=[])

        self.assertEqual(self._rows(request), [("comp-disk", "Diskmaskin", "Kök", True)])

    def test_unmapped_code_asks_onecore_nothing(self):
        self._kitchen(_component("comp-disk", "Diskmaskin", "Diskmaskin 60 cm"))

        request = self._create_mina_sidor("SD", name="Felanmäld Skadedjur - Lägenhet")

        self.assertFalse(request.component_ids)
        self.assertFalse(self._component_notes(request))
        self.api.fetch_rooms.assert_not_called()
        # The same flat with a mapped code is ticked
        control = self._create_mina_sidor("DM")
        self.assertEqual(self._rows(control), [("comp-disk", "Diskmaskin", "Kök", True)])

    def test_no_dishwasher_in_the_flat_ticks_nothing_without_a_note(self):
        self._kitchen(_component("comp-spis", "Spis", "Elspis"))

        with patch.object(ComponentOneCoreService, "warn_missing_equipment_types") as warn:
            request = self._create_mina_sidor("DM")

        self.assertFalse(request.component_ids)
        self.assertFalse(self._component_notes(request))
        # The rooms were asked: the code was mapped, not skipped
        self.api.fetch_rooms.assert_called_once_with(RENTAL_ID)
        warn.assert_called_once()
        args, kwargs = warn.call_args
        self.assertEqual(args[-1] if args else kwargs["type_names"], {"diskmaskin"})

    def test_a_match_checks_no_type_names(self):
        self._kitchen(_component("comp-disk", "Diskmaskin", "Diskmaskin 60 cm"))

        with patch.object(ComponentOneCoreService, "warn_missing_equipment_types") as warn:
            request = self._create_mina_sidor("DM")

        self.assertEqual(len(request.component_ids), 1)
        warn.assert_not_called()

    def test_internal_request_with_an_equipment_code_ticks_nothing(self):
        self._kitchen(_component("comp-disk", "Diskmaskin", "Diskmaskin 60 cm"))

        request = self._create_mina_sidor("DM", creation_origin="internal")

        self.assertFalse(request.component_ids)
        self.api.fetch_rooms.assert_not_called()
        # The same values from Mina sidor are ticked
        control = self._create_mina_sidor("DM")
        self.assertEqual(self._rows(control), [("comp-disk", "Diskmaskin", "Kök", True)])

    def test_laundry_room_report_ticks_nothing(self):
        self.api.fetch_components_by_room.return_value = [
            _component("comp-tvatt", "Tvättmaskin", "Tvättmaskin 8 kg"),
        ]

        request = self._create_mina_sidor(
            "TM",
            space_code="TV",
            name="Felanmäld Tvättstuga - Tvättmaskin",
            **self._unit_vals(),
        )

        self.assertFalse(request.component_ids)
        self.assertFalse(self._component_notes(request))
        self.api.fetch_components_by_room.assert_not_called()
        # A washer in the flat is ticked by the same code
        self._kitchen(_component("comp-tvatt-lgh", "Tvättmaskin", "Tvättmaskin 6 kg"))
        control = self._create_mina_sidor("TM")
        self.assertEqual(
            self._rows(control), [("comp-tvatt-lgh", "Tvättmaskin", "Kök", True)]
        )

    def test_batch_create_ticks_each_reports_own_component(self):
        self._kitchen(
            _component("comp-disk", "Diskmaskin", "Diskmaskin 60 cm"),
            _component("comp-spis", "Spis", "Elspis"),
        )

        created = self.env["maintenance.request"].with_user(self.manager).create(
            [self._mina_sidor_vals("DM"), self._mina_sidor_vals("SP")]
        )

        self.assertEqual(
            [
                [(row.onecore_component_id, row.auto_matched) for row in request.component_ids]
                for request in created
            ],
            [[("comp-disk", True)], [("comp-spis", True)]],
        )
