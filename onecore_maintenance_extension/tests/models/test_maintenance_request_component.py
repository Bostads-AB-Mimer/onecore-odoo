"""Components an ärende concerns: the link model, its fields on the ärende,
the room grid's RPC and who may see and change the links."""

from unittest.mock import patch

from lxml import etree
from psycopg2 import IntegrityError

from odoo import Command
from odoo.exceptions import AccessError
from odoo.tests import Form, new_test_user, tagged
from odoo.tests.common import TransactionCase
from odoo.tools import mute_logger

from ...models.constants import SPACES
from ...models.services.management_area_service import ManagementAreaService
from ..utils.test_utils import (
    create_external_contractor_user,
    create_facility,
    create_facility_option,
    create_internal_user,
    create_maintenance_request,
    create_maintenance_team,
    create_maintenance_unit,
    create_maintenance_unit_option,
    create_rental_property,
    create_rental_property_option,
)

SERVICE_PATH = (
    "odoo.addons.onecore_maintenance_extension.models.maintenance.ComponentOneCoreService"
)
RENTAL_ID = "406-096-04-0101"
# A maintenance unit's property object id and a facility id in OneCore
UNIT_ID = "_0RZ0Y5F5J"
FACILITY_ID = "_4270KIHDS2PFC9"


def _link_vals(component_id="comp-frys", label="Frys", **kwargs):
    vals = {
        "onecore_component_id": component_id,
        "installation_id": f"inst-{component_id}",
        "space_id": "room-kok",
        "space_name": "Kök",
        "space_sequence": 0,
        "component_name": label,
        "category_type": "EQUIPMENT",
    }
    vals.update(kwargs)
    return vals


def _apartment_request(env, **kwargs):
    rental_property = create_rental_property(env, rental_property_id=RENTAL_ID)
    request = create_maintenance_request(
        env, space_caption="Lägenhet", rental_property_id=rental_property.id, **kwargs
    )
    # Re-browse: create() returns a recordset whose context skips chatter
    # tracking on later writes
    return env["maintenance.request"].browse(request.id)


def _unit_request(env, space_caption="Tvättstuga", property_object_id=UNIT_ID, **kwargs):
    unit = create_maintenance_unit(
        env,
        name="TVÄTTSTUGA",
        caption=space_caption,
        property_object_id=property_object_id,
    )
    request = create_maintenance_request(
        env, space_caption=space_caption, maintenance_unit_id=unit.id, **kwargs
    )
    return env["maintenance.request"].browse(request.id)


def _facility_request(env, **kwargs):
    facility = create_facility(env, facility_id=FACILITY_ID)
    request = create_maintenance_request(
        env, space_caption="Lokal", facility_id=facility.id, **kwargs
    )
    return env["maintenance.request"].browse(request.id)


@tagged("onecore")
class TestRequestComponentLinks(TransactionCase):
    def setUp(self):
        super().setUp()
        self.request = _apartment_request(self.env)

    def test_component_is_linked_with_its_note(self):
        self.request.write(
            {"component_ids": [Command.create(_link_vals(note="Slutat frysa."))]}
        )

        link = self.request.component_ids
        self.assertEqual(len(link), 1)
        self.assertEqual(link.onecore_component_id, "comp-frys")
        self.assertEqual(link.component_name, "Frys")
        self.assertEqual(link.space_name, "Kök")
        self.assertEqual(link.note, "Slutat frysa.")

    def test_links_are_deleted_with_the_request(self):
        self.request.write({"component_ids": [Command.create(_link_vals())]})
        link = self.request.component_ids

        self.request.unlink()

        self.assertFalse(link.exists())

    def test_same_component_twice_on_one_request_is_refused(self):
        self.request.write({"component_ids": [Command.create(_link_vals())]})
        self.env.flush_all()

        with self.assertRaises(IntegrityError), mute_logger("odoo.sql_db"):
            with self.cr.savepoint():
                self.request.write({"component_ids": [Command.create(_link_vals())]})
                self.env.flush_all()

    def test_same_component_on_two_requests_is_allowed(self):
        other = _apartment_request(self.env)

        self.request.write({"component_ids": [Command.create(_link_vals())]})
        other.write({"component_ids": [Command.create(_link_vals())]})
        self.env.flush_all()

        self.assertEqual(other.component_ids.onecore_component_id, "comp-frys")

    def test_uncheck_and_check_again_in_one_save(self):
        # The grid sends a delete and a create for the same component when
        # it is unchecked and checked again before saving
        self.request.write({"component_ids": [Command.create(_link_vals())]})
        self.env.flush_all()
        old_link = self.request.component_ids

        self.request.write(
            {
                "component_ids": [
                    Command.delete(old_link.id),
                    Command.create(_link_vals(note="Ny anteckning")),
                ]
            }
        )
        self.env.flush_all()

        self.assertFalse(old_link.exists())
        self.assertEqual(self.request.component_ids.note, "Ny anteckning")

    def _message_count(self):
        return self.env["mail.message"].search_count(
            [("model", "=", "maintenance.request"), ("res_id", "=", self.request.id)]
        )

    def test_changing_components_posts_no_chatter_note(self):
        messages_before = self._message_count()

        self.request.write({"component_ids": [Command.create(_link_vals())]})
        self.request.write(
            {
                "component_ids": [
                    Command.update(self.request.component_ids.id, {"note": "Läcker"})
                ]
            }
        )

        self.assertEqual(self._message_count(), messages_before)

    def test_choosing_another_rental_object_clears_the_components(self):
        first = create_rental_property_option(self.env, name=RENTAL_ID)
        second = create_rental_property_option(self.env, name="406-096-04-0102")
        record = self.env["maintenance.request"].new(
            {
                "space_caption": "Lägenhet",
                "rental_property_option_id": first.id,
                "component_ids": [Command.create(_link_vals())],
            }
        )
        self.assertEqual(len(record.component_ids), 1)

        record.rental_property_option_id = second
        record._onchange_rental_property_option_id()

        self.assertFalse(record.component_ids)
        self.assertEqual(record.component_source_id, "406-096-04-0102")

    def test_a_new_search_for_the_same_apartment_keeps_the_components(self):
        first = create_rental_property_option(self.env, name=RENTAL_ID)
        same_again = create_rental_property_option(self.env, name=RENTAL_ID)
        record = self.env["maintenance.request"].new(
            {
                "space_caption": "Lägenhet",
                "rental_property_option_id": first.id,
                "component_ids": [Command.create(_link_vals(rental_id=RENTAL_ID))],
            }
        )

        record.rental_property_option_id = same_again
        record._onchange_rental_property_option_id()

        self.assertEqual(len(record.component_ids), 1)

    def test_changing_space_away_from_lagenhet_clears_the_components(self):
        for space_caption in ("Tvättstuga", "Lokal", "Fastighet"):
            with self.subTest(space_caption=space_caption):
                record = self.env["maintenance.request"].new(
                    {
                        "space_caption": "Lägenhet",
                        "component_ids": [Command.create(_link_vals(rental_id=RENTAL_ID))],
                    }
                )

                record.space_caption = space_caption
                record._onchange_space_caption_components()

                self.assertFalse(record.component_ids)

    def test_changing_to_a_space_without_the_grid_clears_every_component(self):
        record = self.env["maintenance.request"].new(
            {
                "space_caption": "Tvättstuga",
                "component_ids": [Command.create(_link_vals())],
            }
        )

        record.space_caption = "Fastighet"
        record._onchange_space_caption_components()

        self.assertFalse(record.component_ids)

    def test_changing_space_from_a_unit_to_a_facility_clears_the_components(self):
        unit = create_maintenance_unit_option(self.env, property_object_id=UNIT_ID)
        record = self.env["maintenance.request"].new(
            {
                "space_caption": "Tvättstuga",
                "maintenance_unit_option_id": unit.id,
                "component_ids": [Command.create(_link_vals(rental_id=UNIT_ID))],
            }
        )

        record.space_caption = "Lokal"
        record._onchange_space_caption_components()

        self.assertFalse(record.component_ids)

    def test_choosing_another_maintenance_unit_clears_the_components(self):
        first = create_maintenance_unit_option(self.env, property_object_id=UNIT_ID)
        second = create_maintenance_unit_option(self.env, property_object_id="_0RZ0Y1G50")
        record = self.env["maintenance.request"].new(
            {
                "space_caption": "Tvättstuga",
                "maintenance_unit_option_id": first.id,
                "component_ids": [
                    Command.create(_link_vals(rental_id=UNIT_ID, space_id=UNIT_ID))
                ],
            }
        )
        self.assertEqual(len(record.component_ids), 1)

        record.maintenance_unit_option_id = second
        record._onchange_maintenance_unit_option_id()

        self.assertFalse(record.component_ids)
        self.assertEqual(record.component_source_id, "_0RZ0Y1G50")

    def test_a_new_search_for_the_same_maintenance_unit_keeps_the_components(self):
        first = create_maintenance_unit_option(self.env, property_object_id=UNIT_ID)
        same_again = create_maintenance_unit_option(self.env, property_object_id=UNIT_ID)
        record = self.env["maintenance.request"].new(
            {
                "space_caption": "Tvättstuga",
                "maintenance_unit_option_id": first.id,
                "component_ids": [Command.create(_link_vals(rental_id=UNIT_ID))],
            }
        )

        record.maintenance_unit_option_id = same_again
        record._onchange_maintenance_unit_option_id()

        self.assertEqual(len(record.component_ids), 1)

    def test_choosing_another_facility_clears_the_components(self):
        first = create_facility_option(self.env, facility_id=FACILITY_ID)
        second = create_facility_option(self.env, facility_id="_4270KIHDS2OTHER")
        record = self.env["maintenance.request"].new(
            {
                "space_caption": "Lokal",
                "facility_option_id": first.id,
                "component_ids": [Command.create(_link_vals(rental_id=FACILITY_ID))],
            }
        )
        self.assertEqual(len(record.component_ids), 1)

        record.facility_option_id = second
        record._onchange_facility_option_id()

        self.assertFalse(record.component_ids)
        self.assertEqual(record.component_source_id, "_4270KIHDS2OTHER")

    def test_a_new_search_for_the_same_facility_keeps_the_components(self):
        first = create_facility_option(self.env, facility_id=FACILITY_ID)
        same_again = create_facility_option(self.env, facility_id=FACILITY_ID)
        record = self.env["maintenance.request"].new(
            {
                "space_caption": "Lokal",
                "facility_option_id": first.id,
                "component_ids": [Command.create(_link_vals(rental_id=FACILITY_ID))],
            }
        )

        record.facility_option_id = same_again
        record._onchange_facility_option_id()

        self.assertEqual(len(record.component_ids), 1)

    def test_a_search_hit_on_a_saved_request_keeps_its_components(self):
        # write() never stores a search hit on a saved ärende: its object stays
        request = _unit_request(self.env)
        request.write(
            {"component_ids": [Command.create(_link_vals(rental_id=UNIT_ID))]}
        )
        other = create_maintenance_unit_option(self.env, property_object_id="_0RZ0Y1G50")
        record = self.env["maintenance.request"].new({}, origin=request)

        record.maintenance_unit_option_id = other
        record._onchange_maintenance_unit_option_id()

        self.assertEqual(len(record.component_ids), 1)

    def test_changing_space_on_a_saved_request_keeps_the_components(self):
        self.request.write({"component_ids": [Command.create(_link_vals())]})
        record = self.env["maintenance.request"].new(
            {"space_caption": "Tvättstuga"}, origin=self.request
        )

        record._onchange_space_caption_components()

        self.assertEqual(len(record.component_ids), 1)

    def test_keeping_lagenhet_keeps_the_components(self):
        record = self.env["maintenance.request"].new(
            {
                "space_caption": "Lägenhet",
                "component_ids": [Command.create(_link_vals())],
            }
        )

        record._onchange_space_caption_components()

        self.assertEqual(len(record.component_ids), 1)


@tagged("onecore")
class TestComponentSource(TransactionCase):
    """Where the room grid loads components from: an apartment, a
    maintenance unit or a facility, from the saved object or the selected
    search hit."""

    def _source(self, record):
        return (
            record.component_source_kind,
            record.component_source_id,
            record.component_source_name,
        )

    def test_apartment_from_the_saved_rental_property(self):
        self.assertEqual(
            self._source(_apartment_request(self.env)), ("rental", RENTAL_ID, False)
        )

    def test_apartment_without_rental_property_has_an_empty_source(self):
        request = create_maintenance_request(self.env, space_caption="Lägenhet")

        self.assertEqual(self._source(request), ("rental", False, False))

    def test_new_apartment_request_takes_the_selected_search_hit(self):
        option = create_rental_property_option(self.env, name=RENTAL_ID)

        record = self.env["maintenance.request"].new(
            {"space_caption": "Lägenhet", "rental_property_option_id": option.id}
        )

        self.assertEqual(self._source(record), ("rental", RENTAL_ID, False))

    def test_maintenance_unit_is_its_property_object_id_and_name(self):
        for space_caption in ("Tvättstuga", "Miljöbod", "Lekplats", "Skyddsrum"):
            with self.subTest(space_caption=space_caption):
                request = _unit_request(self.env, space_caption=space_caption)

                self.assertEqual(self._source(request), ("unit", UNIT_ID, "TVÄTTSTUGA"))

    def test_skyddsrum_has_the_unit_component_source_and_picker(self):
        Request = self.env["maintenance.request"]
        request = _unit_request(self.env, space_caption="Skyddsrum")

        self.assertEqual(Request._component_source_kind_for("Skyddsrum"), "unit")
        self.assertTrue(request._has_component_picker())

    def test_new_unit_request_takes_the_selected_search_hit(self):
        option = create_maintenance_unit_option(
            self.env, name="Miljöbod", property_object_id=UNIT_ID
        )

        record = self.env["maintenance.request"].new(
            {"space_caption": "Miljöbod", "maintenance_unit_option_id": option.id}
        )

        self.assertEqual(self._source(record), ("unit", UNIT_ID, "Miljöbod"))

    def test_unit_stored_without_property_object_id_has_an_empty_source(self):
        # Saved before the id was stored: the grid shows its empty state
        request = _unit_request(self.env, property_object_id=False)

        self.assertEqual(self._source(request), ("unit", False, "TVÄTTSTUGA"))

    def test_a_search_hit_on_a_saved_request_doesnt_change_its_source(self):
        # write() never stores the hit: the grid shows the stored unit
        request = _unit_request(self.env)
        option = create_maintenance_unit_option(
            self.env, name="Miljöbod", property_object_id="_0RZ0Y1G50"
        )
        record = self.env["maintenance.request"].new({}, origin=request)

        record.maintenance_unit_option_id = option
        record._onchange_maintenance_unit_option_id()

        # FormFieldService assigns the hit's name to the many2one, which Odoo
        # caches as empty in the form
        self.assertFalse(record.maintenance_unit_id)
        self.assertEqual(self._source(record), ("unit", UNIT_ID, "TVÄTTSTUGA"))

    def test_nor_does_one_on_a_saved_apartment_or_facility(self):
        apartment = self.env["maintenance.request"].new(
            {}, origin=_apartment_request(self.env)
        )
        apartment.rental_property_option_id = create_rental_property_option(
            self.env, name="406-096-04-0102"
        )
        apartment._onchange_rental_property_option_id()
        facility = self.env["maintenance.request"].new(
            {}, origin=_facility_request(self.env)
        )
        facility.facility_option_id = create_facility_option(
            self.env, facility_id="_4270KIHDS2OTHER"
        )
        facility._onchange_facility_option_id()

        self.assertFalse(apartment.rental_property_id)
        self.assertEqual(self._source(apartment), ("rental", RENTAL_ID, False))
        self.assertFalse(facility.facility_id)
        self.assertEqual(self._source(facility), ("facility", FACILITY_ID, False))

    def test_another_unit_picked_on_a_saved_request_is_its_source(self):
        # The form's own unit field, unlike a search hit, is stored on save
        unit = create_maintenance_unit(
            self.env, name="Tvättstuga 2", property_object_id="_0RZ0Y1G50"
        )
        record = self.env["maintenance.request"].new({}, origin=_unit_request(self.env))
        self.assertEqual(self._source(record), ("unit", UNIT_ID, "TVÄTTSTUGA"))

        record.maintenance_unit_id = unit

        self.assertEqual(self._source(record), ("unit", "_0RZ0Y1G50", "Tvättstuga 2"))

    def test_a_picked_unit_without_property_object_id_gives_an_empty_id(self):
        # Never the stored unit's id with the picked unit's name
        unit = create_maintenance_unit(
            self.env, name="Tvättstuga 2", property_object_id=False
        )
        record = self.env["maintenance.request"].new({}, origin=_unit_request(self.env))

        record.maintenance_unit_id = unit

        self.assertEqual(self._source(record), ("unit", False, "Tvättstuga 2"))

    def test_saved_apartment_changed_to_tvattstuga_has_no_unit_id(self):
        request = _apartment_request(self.env)
        option = create_maintenance_unit_option(self.env, property_object_id=UNIT_ID)
        record = self.env["maintenance.request"].new({}, origin=request)

        record.space_caption = "Tvättstuga"
        # The search that reruns for the new Utrymme picks a hit
        record.maintenance_unit_option_id = option
        record._onchange_maintenance_unit_option_id()

        self.assertEqual(self._source(record), ("unit", False, False))

    def test_facility_is_its_facility_id(self):
        self.assertEqual(
            self._source(_facility_request(self.env)), ("facility", FACILITY_ID, False)
        )

    def test_new_facility_request_takes_the_selected_search_hit(self):
        option = create_facility_option(self.env, facility_id=FACILITY_ID)

        record = self.env["maintenance.request"].new(
            {"space_caption": "Lokal", "facility_option_id": option.id}
        )

        self.assertEqual(self._source(record), ("facility", FACILITY_ID, False))

    def test_other_spaces_have_no_room_grid(self):
        with_grid = {"Lägenhet", "Tvättstuga", "Miljöbod", "Lekplats", "Skyddsrum", "Lokal"}
        rental_property = create_rental_property(self.env, rental_property_id=RENTAL_ID)
        for space_caption in [key for key, _label in SPACES if key not in with_grid]:
            with self.subTest(space_caption=space_caption):
                record = self.env["maintenance.request"].new(
                    {
                        "space_caption": space_caption,
                        "rental_property_id": rental_property.id,
                    }
                )

                self.assertEqual(self._source(record), (False, False, False))
                self.assertFalse(record._has_component_picker())

    def test_a_caption_that_falls_back_to_the_apartment_form_gets_no_apartment_grid(self):
        # A caption outside the selection, e.g. Sopskåp, has no form state of its own
        rental_property = create_rental_property(self.env, rental_property_id=RENTAL_ID)
        record = self.env["maintenance.request"].new(
            {"space_caption": False, "rental_property_id": rental_property.id}
        )

        self.assertEqual(record.form_state, "rental-property")
        self.assertEqual(self._source(record), (False, False, False))
        Request = self.env["maintenance.request"]
        self.assertFalse(Request._component_source_kind_for("Sopskåp"))
        self.assertEqual(Request._component_source_kind_for("Lägenhet"), "rental")


@tagged("onecore")
class TestGetRoomComponents(TransactionCase):
    def setUp(self):
        super().setUp()
        self.result = {"ok": True, "rooms": [{"id": "room-kok", "name": "Kök"}]}

    def _call(self, user, kind="rental", source_id=RENTAL_ID, name=False):
        with patch(SERVICE_PATH) as MockService:
            load = MockService.return_value.load_room_components
            load.return_value = self.result
            result = self.env["maintenance.request"].with_user(user).get_room_components(
                kind, source_id, name
            )
        return result, load

    def test_internal_user_gets_the_rooms(self):
        result, load = self._call(create_internal_user(self.env))

        self.assertEqual(result, self.result)
        load.assert_called_once_with("rental", RENTAL_ID, False)

    def test_each_kind_is_passed_on_with_its_name(self):
        user = create_internal_user(self.env)
        for kind, source_id, name in (
            ("unit", UNIT_ID, "Tvättstuga"),
            ("facility", FACILITY_ID, False),
        ):
            with self.subTest(kind=kind):
                result, load = self._call(user, kind, source_id, name)

                self.assertEqual(result, self.result)
                load.assert_called_once_with(kind, source_id, name)

    def test_unknown_kind_gets_nothing(self):
        user = create_internal_user(self.env)
        for kind in ("parking-space", False, ["rental"]):
            with self.subTest(kind=kind):
                result, load = self._call(user, kind)

                self.assertEqual(result, {"ok": False, "rooms": []})
                load.assert_not_called()

    def _contractor_and_team(self):
        contractor = create_external_contractor_user(self.env)
        team = create_maintenance_team(self.env, member_ids=[Command.link(contractor.id)])
        return contractor, team

    def test_contractor_gets_rooms_of_their_teams_request(self):
        contractor, team = self._contractor_and_team()
        _apartment_request(self.env, maintenance_team_id=team.id)

        result, load = self._call(contractor)

        self.assertEqual(result, self.result)
        load.assert_called_once_with("rental", RENTAL_ID, False)

    def test_contractor_gets_the_unit_and_facility_of_their_teams_requests(self):
        contractor, team = self._contractor_and_team()
        _unit_request(self.env, maintenance_team_id=team.id)
        _facility_request(self.env, maintenance_team_id=team.id)

        for kind, source_id in (("unit", UNIT_ID), ("facility", FACILITY_ID)):
            with self.subTest(kind=kind):
                result, load = self._call(contractor, kind, source_id)

                self.assertEqual(result, self.result)
                load.assert_called_once_with(kind, source_id, False)

    def test_user_without_access_to_arenden_is_refused(self):
        portal_user = new_test_user(self.env, login="portal_rooms", groups="base.group_portal")

        with patch(SERVICE_PATH) as MockService:
            with self.assertRaises(AccessError):
                self.env["maintenance.request"].with_user(portal_user).get_room_components(
                    "rental", RENTAL_ID, False
                )
            MockService.return_value.load_room_components.assert_not_called()

    def test_contractor_gets_nothing_for_another_rental_object(self):
        contractor = create_external_contractor_user(self.env)
        other_team = create_maintenance_team(self.env)
        _apartment_request(self.env, maintenance_team_id=other_team.id)

        result, load = self._call(contractor)

        self.assertEqual(result, {"ok": False, "rooms": []})
        load.assert_not_called()

    def test_contractor_gets_nothing_for_another_teams_unit_or_facility(self):
        contractor, team = self._contractor_and_team()
        other_team = create_maintenance_team(self.env)
        _unit_request(self.env, maintenance_team_id=other_team.id)
        _facility_request(self.env, maintenance_team_id=other_team.id)
        # Their own apartment ärende doesn't open other kinds
        _apartment_request(self.env, maintenance_team_id=team.id)

        for kind, source_id in (("unit", UNIT_ID), ("facility", FACILITY_ID)):
            with self.subTest(kind=kind):
                result, load = self._call(contractor, kind, source_id)

                self.assertEqual(result, {"ok": False, "rooms": []})
                load.assert_not_called()

    def test_ids_and_names_that_arent_strings_get_nothing(self):
        # A list id would be searched with "in" and pass the contractor check
        contractor, team = self._contractor_and_team()
        _unit_request(self.env, maintenance_team_id=team.id)

        for source_id, name in (
            ([UNIT_ID, "_0RZ0Y1G50"], False),
            (UNIT_ID, {"name": "Tvättstuga"}),
            ("", False),
        ):
            with self.subTest(source_id=source_id, name=name):
                result, load = self._call(contractor, "unit", source_id, name)

                self.assertEqual(result, {"ok": False, "rooms": []})
                load.assert_not_called()

    def test_contractor_gets_nothing_for_an_id_of_another_kind(self):
        # Their unit's id isn't a rental id
        contractor, team = self._contractor_and_team()
        _unit_request(self.env, maintenance_team_id=team.id)

        result, load = self._call(contractor, "rental", UNIT_ID)

        self.assertEqual(result, {"ok": False, "rooms": []})
        load.assert_not_called()


@tagged("onecore")
class TestRequestComponentAccess(TransactionCase):
    """A link is visible and editable exactly when its ärende is; contractors
    can't change links once the ärende is in Utförd."""

    def setUp(self):
        super().setUp()
        self.internal_user = create_internal_user(self.env)
        self.contractor = create_external_contractor_user(self.env)
        self.contractor_team = create_maintenance_team(
            self.env, member_ids=[Command.link(self.contractor.id)]
        )
        self.other_team = create_maintenance_team(self.env)

    def _request_with_link(self, team):
        request = _apartment_request(self.env, maintenance_team_id=team.id)
        request.write({"component_ids": [Command.create(_link_vals())]})
        return request

    def test_internal_user_can_add_change_and_remove_components(self):
        request = _apartment_request(self.env, maintenance_team_id=self.other_team.id)
        Link = self.env["maintenance.request.component"].with_user(self.internal_user)

        link = Link.create({"maintenance_request_id": request.id, **_link_vals()})
        link.write({"note": "Läcker vatten"})
        self.assertEqual(link.note, "Läcker vatten")
        link.unlink()

        self.assertFalse(request.component_ids)

    def test_contractor_reads_components_on_their_teams_request(self):
        request = self._request_with_link(self.contractor_team)

        links = request.with_user(self.contractor).component_ids

        self.assertEqual(links.mapped("component_name"), ["Frys"])

    def test_contractor_reads_components_on_a_request_they_follow(self):
        request = self._request_with_link(self.other_team)
        request.message_subscribe(partner_ids=self.contractor.partner_id.ids)

        links = request.with_user(self.contractor).component_ids

        self.assertEqual(links.mapped("component_name"), ["Frys"])

    def test_contractor_cannot_read_components_on_other_requests(self):
        link = self._request_with_link(self.other_team).component_ids

        with self.assertRaises(AccessError):
            link.with_user(self.contractor).read(["component_name"])

    def _move_to_utford(self, request):
        # A resource and outcomes first: an ärende can't be Utförd without them
        self.env["maintenance.request"].browse(request.id).component_ids.write(
            {"outcome": "REPAIRED"}
        )
        request = self.env["maintenance.request"].browse(request.id).with_user(
            self.internal_user
        )
        request.write({"user_id": self.internal_user.id})
        request.write({"stage_id": self.env.ref("maintenance.stage_5").id})

    def test_contractor_can_add_change_and_remove_components_on_their_teams_request(self):
        request = self._request_with_link(self.contractor_team)
        as_contractor = request.with_user(self.contractor)

        # The way the form saves: through the ärende
        as_contractor.write(
            {"component_ids": [Command.create(_link_vals("comp-spis", "Spis"))]}
        )
        spis = as_contractor.component_ids.filtered(lambda l: l.component_name == "Spis")
        spis.write({"note": "Plattorna blir inte varma"})
        self.assertEqual(spis.note, "Plattorna blir inte varma")
        as_contractor.component_ids.filtered(lambda l: l.component_name == "Frys").unlink()

        self.assertEqual(request.component_ids.mapped("component_name"), ["Spis"])

    def test_contractor_can_change_components_on_a_request_they_follow(self):
        request = self._request_with_link(self.other_team)
        request.message_subscribe(partner_ids=self.contractor.partner_id.ids)
        link = request.component_ids.with_user(self.contractor)

        link.write({"note": "Ändrad"})

        self.assertEqual(link.note, "Ändrad")

    def test_contractor_cannot_add_components_on_other_requests(self):
        request = self._request_with_link(self.other_team)
        Link = self.env["maintenance.request.component"].with_user(self.contractor)

        with self.assertRaises(AccessError):
            Link.create({"maintenance_request_id": request.id, **_link_vals("comp-spis", "Spis")})

    def test_contractor_cannot_change_components_once_utford(self):
        request = self._request_with_link(self.contractor_team)
        self._move_to_utford(request)
        Link = self.env["maintenance.request.component"].with_user(self.contractor)
        link = request.component_ids.with_user(self.contractor)

        with self.assertRaises(AccessError):
            Link.create({"maintenance_request_id": request.id, **_link_vals("comp-spis", "Spis")})
        with self.assertRaises(AccessError):
            link.write({"note": "Ändrad"})
        with self.assertRaises(AccessError):
            link.unlink()
        # Still readable
        self.assertEqual(link.component_name, "Frys")

    def test_contractor_adds_a_component_and_moves_to_utford_in_one_write(self):
        # The status bar saves pending changes and the new stage together
        request = self._request_with_link(self.contractor_team)
        request.component_ids.write({"outcome": "REPAIRED"})
        request.with_user(self.internal_user).write({"user_id": self.internal_user.id})
        as_contractor = self.env["maintenance.request"].browse(request.id).with_user(
            self.contractor
        )

        as_contractor.write(
            {
                "stage_id": self.env.ref("maintenance.stage_5").id,
                "component_ids": [
                    Command.create(_link_vals("comp-spis", "Spis", outcome="NO_ACTION"))
                ],
            }
        )

        self.assertEqual(request.stage_id, self.env.ref("maintenance.stage_5"))
        self.assertEqual(
            sorted(request.component_ids.mapped("component_name")), ["Frys", "Spis"]
        )

    def test_contractor_removes_a_component_and_moves_to_utford_in_one_write(self):
        request = self._request_with_link(self.contractor_team)
        request.with_user(self.internal_user).write({"user_id": self.internal_user.id})
        as_contractor = self.env["maintenance.request"].browse(request.id).with_user(
            self.contractor
        )

        as_contractor.write(
            {
                "stage_id": self.env.ref("maintenance.stage_5").id,
                "component_ids": [Command.delete(request.component_ids.id)],
            }
        )

        self.assertEqual(request.stage_id, self.env.ref("maintenance.stage_5"))
        self.assertFalse(request.component_ids)

    def test_contractor_cannot_add_components_once_utford_via_a_context_default(self):
        request = self._request_with_link(self.contractor_team)
        self._move_to_utford(request)
        Link = (
            self.env["maintenance.request.component"]
            .with_user(self.contractor)
            .with_context(default_maintenance_request_id=request.id)
        )

        with self.assertRaises(AccessError):
            Link.create(_link_vals("comp-spis", "Spis"))

    def test_components_follow_the_requests_company(self):
        other_company = self.env["res.company"].create({"name": "Annat bolag"})
        other_team = create_maintenance_team(self.env, company_id=other_company.id)
        request = _apartment_request(self.env)
        request.write(
            {
                "company_id": other_company.id,
                "maintenance_team_id": other_team.id,
                "component_ids": [Command.create(_link_vals())],
            }
        )
        # A manager who follows the ärende, but only has access to the main company
        request.message_subscribe(partner_ids=self.internal_user.partner_id.ids)
        link = request.component_ids.with_user(self.internal_user)

        with self.assertRaises(AccessError):
            link.read(["component_name"])

    def test_internal_user_can_still_change_components_once_utford(self):
        request = self._request_with_link(self.contractor_team)
        self._move_to_utford(request)
        link = request.component_ids.with_user(self.internal_user)

        link.write({"note": "Bytt termostat"})

        self.assertEqual(link.note, "Bytt termostat")


@tagged("onecore")
class TestRequestComponentFormView(TransactionCase):
    def test_form_shows_grid_and_notes_read_only_for_restricted_contractors(self):
        view = self.env.ref(
            "onecore_maintenance_extension.hr_equipment_request_view_form_extension"
        )
        arch = etree.fromstring(view.arch_db)

        nodes = arch.xpath('//field[@name="component_ids"]')
        self.assertEqual(
            sorted(node.get("widget") for node in nodes),
            ["component_notes", "room_components"],
        )
        for node in nodes:
            self.assertEqual(node.get("readonly"), "restricted_external")
            # Statically invisible would stop the lines from loading
            self.assertNotIn(node.get("invisible"), ("1", "True"))
        self.assertEqual(len(arch.xpath('//widget[@name="room_components_count"]')), 1)

    def test_grid_and_notes_show_for_every_space_with_a_component_source(self):
        view = self.env.ref(
            "onecore_maintenance_extension.hr_equipment_request_view_form_extension"
        )
        arch = etree.fromstring(view.arch_db)

        notes = arch.xpath('//field[@name="component_ids"][@widget="component_notes"]')
        grid_section = arch.xpath(
            '//field[@name="component_ids"][@widget="room_components"]'
            '/ancestor::div[contains(@class, "accordion-item")][1]'
        )
        self.assertEqual(len(notes), 1)
        self.assertEqual(len(grid_section), 1)
        for node in notes + grid_section:
            self.assertEqual(node.get("invisible"), "not component_source_kind")
        self.assertEqual(len(arch.xpath('//field[@name="component_source_kind"]')), 1)

    def test_form_has_a_unit_field_pair_for_every_maintenance_unit_type(self):
        from odoo.addons.onecore_api import core_api

        view = self.env.ref(
            "onecore_maintenance_extension.hr_equipment_request_view_form_extension"
        )
        arch = etree.fromstring(view.arch_db)
        captions = ("Tvättstuga", "Miljöbod", "Lekplats", "Skyddsrum")

        self.assertEqual(captions, tuple(core_api.MAINTENANCE_UNIT_TYPES))
        for caption in captions:
            for name in ("maintenance_unit_option_id", "maintenance_unit_id"):
                with self.subTest(caption=caption, field=name):
                    nodes = arch.xpath(
                        f'//field[@name="{name}"][@string="{caption}"]'
                    )
                    self.assertEqual(len(nodes), 1)

    def test_searching_a_skyddsrum_in_the_form_gives_the_unit_component_source(self):
        from odoo.addons.onecore_api.core_api import CoreApi

        def get_json(url, **kwargs):
            if url.startswith("/maintenance-units/by-property-code/"):
                return [
                    {
                        "propertyObjectId": UNIT_ID,
                        "caption": "SKYDDSRUM",
                        "type": "Skyddsrum",
                        "code": "SR01",
                    }
                ]
            return [{"designation": "TEST 1:1", "code": "01001"}]

        api = CoreApi.__new__(CoreApi)
        api._get_json = get_json
        user = create_internal_user(self.env)
        requests = self.env["maintenance.request"].with_user(user)

        with patch.object(
            type(requests), "get_core_api", return_value=api
        ), patch.object(ManagementAreaService, "preview"):
            form = Form(requests)
            form.space_caption = "Skyddsrum"
            form.search_type = "propertyName"
            form.search_value = "TEST"

            self.assertEqual(form.maintenance_unit_option_id.type, "Skyddsrum")
            self.assertEqual(form.component_source_kind, "unit")

    def test_form_view_still_renders(self):
        arch = etree.fromstring(
            self.env["maintenance.request"].get_view(view_type="form")["arch"]
        )

        self.assertEqual(len(arch.xpath('//field[@name="component_ids"]')), 2)
