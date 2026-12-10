"""A saved Lägenhet, Bilplats or Lokal ärende without its object shows the
byggnad or fastighet it still has.

A maintenance unit, or another kind's object, is not such a place.
"""
from unittest.mock import patch

from lxml import etree

from odoo.tests import Form, tagged
from odoo.tests.common import TransactionCase

from ...models.services.maintenance_workflow_service import FieldChangeTracker
from ...models.services.record_management_service import RecordManagementService
from ..utils.test_utils import (
    create_building,
    create_building_option,
    create_facility,
    create_internal_user,
    create_legacy_request_without_place,
    create_maintenance_unit,
    create_property,
    create_rental_property,
    create_staircase,
)


def request_with(env, space_caption, *places):
    """An ärende on ``space_caption`` linked to each of ``places``, given as
    ``(link field, snapshot factory, factory kwargs)``."""
    request = create_legacy_request_without_place(env, space_caption)
    for field, make_snapshot, values in places:
        snapshot = make_snapshot(env, maintenance_request_id=request.id, **values)
        request.write({field: snapshot.id})
    return env["maintenance.request"].browse(request.id)


RENTAL_PROPERTY = ("rental_property_id", create_rental_property, {})
BUILDING = ("building_id", create_building, {"name": "Byggvägen 1"})
STAIRCASE = ("staircase_id", create_staircase, {"name": "Trappvägen 1 A"})
PROPERTY = ("property_id", create_property, {"designation": "FASTIGHET 1:1"})
MAINTENANCE_UNIT = (
    "maintenance_unit_id",
    create_maintenance_unit,
    {"type": "Tvättstuga"},
)
FACILITY = ("facility_id", create_facility, {})


@tagged("onecore")
class TestPlaceWithoutObjectHelper(TransactionCase):
    """``RecordManagementService.place_without_object``."""

    def _place(self, space_caption, *places):
        request = request_with(self.env, space_caption, *places)
        return RecordManagementService(self.env).place_without_object(request)

    def test_lagenhet_with_its_rental_property_has_none(self):
        self.assertIs(self._place("Lägenhet", RENTAL_PROPERTY, BUILDING), False)

    def test_lagenhet_with_only_building_is_building(self):
        self.assertEqual(self._place("Lägenhet", BUILDING), "building")

    def test_lagenhet_with_only_staircase_is_building(self):
        self.assertEqual(self._place("Lägenhet", STAIRCASE), "building")

    def test_lagenhet_with_only_property_is_property(self):
        self.assertEqual(self._place("Lägenhet", PROPERTY), "property")

    def test_building_wins_over_property(self):
        self.assertEqual(self._place("Lägenhet", BUILDING, PROPERTY), "building")

    def test_bilplats_with_only_building_is_building(self):
        self.assertEqual(self._place("Bilplats", BUILDING), "building")

    def test_lokal_with_only_property_is_property(self):
        self.assertEqual(self._place("Lokal", PROPERTY), "property")

    def test_lagenhet_with_only_maintenance_unit_has_none(self):
        self.assertIs(self._place("Lägenhet", MAINTENANCE_UNIT), False)

    def test_lagenhet_with_only_facility_has_none(self):
        self.assertIs(self._place("Lägenhet", FACILITY), False)

    def test_lagenhet_with_nothing_has_none(self):
        self.assertIs(self._place("Lägenhet"), False)

    def test_byggnad_with_a_building_has_none(self):
        self.assertIs(self._place("Byggnad", BUILDING), False)


@tagged("onecore")
class TestPlaceWithoutObjectForm(TransactionCase):
    """``form_state``, ``place_address`` and the map link."""

    def setUp(self):
        super().setUp()
        self.manager = create_internal_user(self.env)
        self.user_env = self.env(user=self.manager)

    def _request(self, space_caption, *places):
        request = request_with(self.env, space_caption, *places)
        return request.with_user(self.manager)

    def test_removing_the_rental_property_shows_the_building(self):
        request = self._request("Lägenhet", RENTAL_PROPERTY, BUILDING)

        request.action_remove_rental_object()

        self.assertEqual(request.form_state, "building")
        self.assertEqual(request.place_address, "Byggvägen 1")

    def test_lagenhet_with_only_property_shows_the_property(self):
        request = self._request("Lägenhet", PROPERTY)

        self.assertEqual(request.form_state, "property")
        self.assertEqual(request.place_address, "FASTIGHET 1:1")

    def test_bilplats_with_only_building_shows_the_building(self):
        request = self._request("Bilplats", BUILDING)

        self.assertEqual(request.form_state, "building")

    def test_lokal_with_only_building_shows_the_building(self):
        request = self._request("Lokal", BUILDING)

        self.assertEqual(request.form_state, "building")

    def test_lagenhet_with_its_rental_property_has_no_place_address(self):
        # The flat has no lease, so reading the ärende would ask OneCore for one.
        with patch.object(RecordManagementService, "_create_missing_lease_and_tenant"):
            request = self._request("Lägenhet", RENTAL_PROPERTY, BUILDING)

            self.assertEqual(request.form_state, "rental-property")
            self.assertIs(request.place_address, False)

    def test_byggnad_with_a_building_has_no_place_address(self):
        request = self._request("Byggnad", BUILDING)

        self.assertEqual(request.form_state, "building")
        self.assertIs(request.place_address, False)

    def test_create_form_keeps_the_rental_property_group(self):
        option = create_building_option(self.user_env)
        form = Form(self.user_env["maintenance.request"])
        # The byggnad field is only editable on a building Utrymme: pick it
        # there, then change Utrymme.
        form.space_caption = "Byggnad"
        form.building_option_id = option
        form.space_caption = "Lägenhet"

        self.assertEqual(form.building_option_id, option)
        self.assertEqual(form.form_state, "rental-property")

        # An unsaved record that carries a location link, as the create form's
        # does before save.
        building = create_building(self.env, name="Byggvägen 1")
        unsaved = self.user_env["maintenance.request"].new(
            {"space_caption": "Lägenhet", "building_id": building.id}
        )
        self.assertEqual(unsaved.form_state, "rental-property")
        self.assertIs(unsaved.place_address, False)

    def test_map_link_uses_the_building_address(self):
        request = self._request("Lägenhet", BUILDING)

        self.assertEqual(
            request.google_maps_url,
            "https://maps.google.com/?q=Byggv%C3%A4gen%201",
        )

    def test_place_address_is_not_logged_as_a_change(self):
        self.assertIn("place_address", FieldChangeTracker.SKIP_FIELDS)


@tagged("onecore")
class TestPlaceWithoutObjectView(TransactionCase):
    def setUp(self):
        super().setUp()
        self.manager = create_internal_user(self.env)

    def _form_arch(self):
        Request = self.env["maintenance.request"].with_user(self.manager)
        return Request.get_view(view_type="form")["arch"]

    def test_building_group_has_the_address_row_with_map_pin(self):
        form = etree.fromstring(self._form_arch())
        (group,) = form.xpath("//group[@invisible=\"form_state != 'building'\"]")

        (address,) = group.xpath(".//field[@name='place_address']")
        (label,) = group.xpath(".//label[@for='place_address']")
        (pin,) = group.xpath(".//field[@name='google_maps_url']")

        self.assertEqual(address.get("invisible"), "not place_address")
        self.assertEqual(label.get("string"), "Adress")
        self.assertEqual(label.getparent().get("invisible"), "not place_address")
        self.assertEqual(pin.getparent(), label.getparent())
        self.assertEqual(pin.get("widget"), "mimer_icon_link")

    def test_form_view_still_leaves_out_the_stored_location(self):
        arch = self._form_arch()

        self.assertIn('name="place_address"', arch)
        self.assertNotIn('name="address"', arch)
        self.assertNotIn('name="estate"', arch)

    def test_lagenhet_with_removed_rental_property_shows_the_building(self):
        request = request_with(
            self.env, "Lägenhet", RENTAL_PROPERTY, BUILDING
        ).with_user(self.manager)

        request.action_remove_rental_object()
        form = Form(request)

        self.assertEqual(form.form_state, "building")
        self.assertEqual(form.building_name, "Byggvägen 1")
        self.assertEqual(form.place_address, "Byggvägen 1")
