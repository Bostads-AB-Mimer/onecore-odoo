"""Adress and Fastighet on ärenden of every Utrymme.

``address`` and ``estate`` on maintenance.request are stored computes over the
location snapshots, so the list can search, sort and group on them whatever
the ärende is on.
"""
from unittest.mock import patch

from odoo.tests import Form, tagged
from odoo.tests.common import TransactionCase

from ...models.services import management_area_service as mas_module
from ...models.services import onecore_flag_sync_service as sync_module
from ...models.services.management_area_service import LOOKUP_TIMEOUT
from ...models.services.record_management_service import RecordManagementService
from ..utils.test_utils import (
    create_building,
    create_building_option,
    create_facility,
    create_facility_option,
    create_internal_user,
    create_maintenance_request,
    create_legacy_request_without_place,
    create_parking_space,
    create_parking_space_option,
    create_property,
    create_property_option,
    create_rental_property,
    create_rental_property_option,
    create_staircase,
    create_staircase_option,
)


@tagged("onecore")
class TestLocationAddress(TransactionCase):
    def setUp(self):
        super().setUp()
        self.user = create_internal_user(self.env)
        self.user_env = self.env(user=self.user)

    def _request(self, **kwargs):
        return create_maintenance_request(self.user_env, **kwargs)

    # Address and estate per location -------------------------------------

    def test_rental_property_gives_address_and_estate(self):
        option = create_rental_property_option(
            self.user_env, address="Gatan 1", estate="FASTIGHET 1:1"
        )
        request = self._request(
            space_caption="Lägenhet", rental_property_option_id=option.id
        )
        self.assertEqual(request.address, "Gatan 1")
        self.assertEqual(request.estate, "FASTIGHET 1:1")

    def test_parking_space_gives_address_and_estate(self):
        option = create_parking_space_option(
            self.user_env, address="Parkvägen 3", property_name="PARKEN 2:1"
        )
        request = self._request(
            space_caption="Bilplats", parking_space_option_id=option.id
        )
        self.assertEqual(request.address, "Parkvägen 3")
        self.assertEqual(request.estate, "PARKEN 2:1")

    def test_staircase_gives_address_and_building_gives_estate(self):
        building = create_building_option(
            self.user_env, name="Byggnad A", property_name="SVARVAREN 3"
        )
        staircase = create_staircase_option(self.user_env, name="SVARVARGATAN 8 B")
        request = self._request(
            space_caption="Uppgång",
            building_option_id=building.id,
            staircase_option_id=staircase.id,
        )
        self.assertEqual(request.address, "SVARVARGATAN 8 B")
        self.assertEqual(request.estate, "SVARVAREN 3")

    def test_facility_gives_address_and_estate(self):
        option = create_facility_option(
            self.user_env, name="Lokalgatan 5", property_name="LOKALEN 4"
        )
        request = self._request(space_caption="Lokal", facility_option_id=option.id)
        self.assertEqual(request.address, "Lokalgatan 5")
        self.assertEqual(request.estate, "LOKALEN 4")

    def test_building_gives_address_and_estate(self):
        option = create_building_option(
            self.user_env, name="Byggnadsgatan 2", property_name="BYGGET 1"
        )
        request = self._request(space_caption="Byggnad", building_option_id=option.id)
        self.assertEqual(request.address, "Byggnadsgatan 2")
        self.assertEqual(request.estate, "BYGGET 1")

    def test_property_only_shows_designation_as_address_and_estate(self):
        option = create_property_option(self.user_env, designation="GÅRDEN 7")
        request = self._request(space_caption="Fastighet", property_option_id=option.id)
        self.assertEqual(request.address, "GÅRDEN 7")
        self.assertEqual(request.estate, "GÅRDEN 7")

    def test_rental_property_wins_over_building(self):
        building = create_building_option(
            self.user_env, name="Byggnad B", property_name="BYGGET 2"
        )
        rental = create_rental_property_option(
            self.user_env, address="Lägenhetsgatan 9", estate="LÄGENHETEN 9"
        )
        request = self._request(
            space_caption="Lägenhet",
            building_option_id=building.id,
            rental_property_option_id=rental.id,
        )
        self.assertEqual(request.address, "Lägenhetsgatan 9")
        self.assertEqual(request.estate, "LÄGENHETEN 9")

    def test_no_place_leaves_address_and_estate_empty(self):
        request = self._request(space_caption="Övrigt")
        self.assertFalse(request.address)
        self.assertFalse(request.estate)

    def test_placeholder_and_blank_names_are_skipped(self):
        for name in ("Namn saknas", "   "):
            with self.subTest(name=name):
                request = create_legacy_request_without_place(
                    self.user_env, space_caption="Uppgång"
                )
                building = create_building(
                    self.env,
                    maintenance_request_id=request.id,
                    name="Reservgatan 1",
                    property_name="RESERV 1",
                )
                staircase = create_staircase(
                    self.env, maintenance_request_id=request.id, name=name
                )
                request.write(
                    {"building_id": building.id, "staircase_id": staircase.id}
                )
                self.assertEqual(request.address, "Reservgatan 1")

    def test_blank_rental_address_falls_back_to_building(self):
        request = create_legacy_request_without_place(
            self.user_env, space_caption="Lägenhet"
        )
        request.write(
            {
                "rental_property_id": create_rental_property(
                    self.env, maintenance_request_id=request.id, address="", estate=""
                ).id,
                "building_id": create_building(
                    self.env,
                    maintenance_request_id=request.id,
                    name="Byggnadsvägen 4",
                    property_name="BYGGET 4",
                ).id,
            }
        )
        self.assertEqual(request.address, "Byggnadsvägen 4")
        self.assertEqual(request.estate, "BYGGET 4")

    # Following the links ---------------------------------------------------

    def test_address_follows_removing_and_swapping_the_location(self):
        request = create_legacy_request_without_place(
            self.user_env, space_caption="Uppgång"
        )
        building = create_building(
            self.env,
            maintenance_request_id=request.id,
            name="Husgatan 1",
            property_name="HUSET 1",
        )
        staircase = create_staircase(
            self.env, maintenance_request_id=request.id, name="Trappgatan 2"
        )
        request.write({"building_id": building.id, "staircase_id": staircase.id})
        self.assertEqual(request.address, "Trappgatan 2")

        request.write({"staircase_id": False})
        self.assertEqual(request.address, "Husgatan 1")

        other = create_staircase(
            self.env, maintenance_request_id=request.id, name="Trappgatan 3"
        )
        request.write({"staircase_id": other.id})
        self.assertEqual(request.address, "Trappgatan 3")

        request.write({"staircase_id": False, "building_id": False})
        self.assertFalse(request.address)
        self.assertFalse(request.estate)

    def test_batch_create_fills_each_request(self):
        staircase = create_staircase_option(self.user_env, name="Batchgatan 1")
        facility = create_facility_option(
            self.user_env, name="Batchlokalen 2", property_name="BATCH 2"
        )
        category = self.env.ref("onecore_maintenance_extension.category_1")
        common = {"maintenance_request_category_id": category.id, "priority_expanded": "7"}
        requests = self.user_env["maintenance.request"].create(
            [
                {**common, "name": "A", "space_caption": "Uppgång",
                 "staircase_option_id": staircase.id},
                {**common, "name": "B", "space_caption": "Lokal",
                 "facility_option_id": facility.id},
                {**common, "name": "C", "space_caption": "Övrigt"},
            ]
        )
        self.assertEqual(requests.mapped("address"), ["Batchgatan 1", "Batchlokalen 2", False])
        self.assertEqual(requests.mapped("estate"), [False, "BATCH 2", False])

    def test_writing_a_snapshot_recomputes_the_address(self):
        request = create_legacy_request_without_place(
            self.user_env, space_caption="Byggnad"
        )
        building = create_building(
            self.env,
            maintenance_request_id=request.id,
            name="Gamla gatan 1",
            property_name="GAMLA 1",
        )
        request.write({"building_id": building.id})
        self.assertEqual(request.address, "Gamla gatan 1")

        building.write({"name": "Nya gatan 1", "property_name": "NYA 1"})

        self.assertEqual(request.address, "Nya gatan 1")
        self.assertEqual(request.estate, "NYA 1")

    def test_form_with_a_building_search_saves_the_buildings_address(self):
        """The onchange puts the option's id in building_id; the saved ärende
        reads the building built from the option, not that id."""
        option = create_building_option(
            self.user_env, name="Formbyggnaden 3", property_name="FORMBYGGET 3"
        )
        form = Form(self.user_env["maintenance.request"])
        form.name = "Formtest byggnad"
        form.maintenance_request_category_id = self.env.ref(
            "onecore_maintenance_extension.category_1"
        )
        form.space_caption = "Byggnad"
        form.building_option_id = option

        request = form.save()

        self.assertEqual(request.building_id.maintenance_request_id, request)
        self.assertEqual(request.address, "Formbyggnaden 3")
        self.assertEqual(request.estate, "FORMBYGGET 3")

    # Search, sort, group ---------------------------------------------------

    def test_search_on_address_finds_every_space(self):
        rental = self._request(
            space_caption="Lägenhet",
            rental_property_option_id=create_rental_property_option(
                self.user_env, address="Unikgatan 77 A"
            ).id,
        )
        staircase = self._request(
            space_caption="Uppgång",
            staircase_option_id=create_staircase_option(
                self.user_env, name="UNIKGATAN 77 B"
            ).id,
        )
        facility = self._request(
            space_caption="Lokal",
            facility_option_id=create_facility_option(
                self.user_env, name="Unikgatan 77 lokal"
            ).id,
        )
        found = self.user_env["maintenance.request"].search(
            [("address", "ilike", "unikgatan 77")]
        )
        self.assertEqual(found, rental | staircase | facility)

    def test_sort_on_address_covers_every_space(self):
        tag = "Sortgatan"
        b = self._request(
            space_caption="Uppgång",
            staircase_option_id=create_staircase_option(self.user_env, name=f"{tag} 2").id,
        )
        a = self._request(
            space_caption="Lägenhet",
            rental_property_option_id=create_rental_property_option(
                self.user_env, address=f"{tag} 1"
            ).id,
        )
        c = self._request(
            space_caption="Byggnad",
            building_option_id=create_building_option(self.user_env, name=f"{tag} 3").id,
        )
        found = self.user_env["maintenance.request"].search(
            [("address", "=like", f"{tag}%")], order="address"
        )
        self.assertEqual(list(found), [a, b, c])

    def test_group_by_estate_covers_every_space(self):
        estate = "GRUPPEN 5:1"
        self._request(
            space_caption="Lägenhet",
            rental_property_option_id=create_rental_property_option(
                self.user_env, estate=estate
            ).id,
        )
        self._request(
            space_caption="Byggnad",
            building_option_id=create_building_option(
                self.user_env, property_name=estate
            ).id,
        )
        self._request(
            space_caption="Bilplats",
            parking_space_option_id=create_parking_space_option(
                self.user_env, property_name=estate
            ).id,
        )
        groups = self.user_env["maintenance.request"]._read_group(
            [("estate", "=", estate)], ["estate"], ["__count"]
        )
        self.assertEqual(groups, [(estate, 3)])

    # OneCore and the form --------------------------------------------------

    def test_form_shows_the_flats_address_and_saves_the_stored_one(self):
        option = create_rental_property_option(
            self.user_env, address="Formgatan 6", estate="FORMEN 6"
        )
        form = Form(self.user_env["maintenance.request"])
        form.name = "Formtest"
        form.maintenance_request_category_id = self.env.ref(
            "onecore_maintenance_extension.category_1"
        )
        form.space_caption = "Lägenhet"
        form.rental_property_option_id = option
        self.assertEqual(form.rental_property_address, "Formgatan 6")
        self.assertEqual(form.rental_property_estate, "FORMEN 6")

        # The flat has no lease, so reading the saved ärende would ask OneCore
        # for one (RecordManagementService.handle_empty_tenant_logic).
        with patch.object(
            RecordManagementService, "_create_missing_lease_and_tenant"
        ):
            request = form.save()

        self.assertEqual(request.address, "Formgatan 6")
        self.assertEqual(request.estate, "FORMEN 6")

    def test_form_view_does_not_load_the_stored_computes(self):
        arch = self.user_env["maintenance.request"].get_view(view_type="form")["arch"]
        self.assertNotIn('name="address"', arch)
        self.assertNotIn('name="estate"', arch)
        self.assertIn('name="rental_property_address"', arch)


@tagged("onecore")
class TestLocationAddressSkipsSnapshotNames(TransactionCase):
    """A parking space or facility snapshot named "Namn saknas" by the search
    handler is not an address."""

    def test_facility_placeholder_falls_back_to_property(self):
        request = create_legacy_request_without_place(self.env, space_caption="Lokal")
        facility = create_facility(
            self.env,
            maintenance_request_id=request.id,
            name="Namn saknas",
            building_name="",
            property_name="",
        )
        prop = create_property(
            self.env, maintenance_request_id=request.id, designation="LOKALEN 8"
        )
        request.write({"facility_id": facility.id, "property_id": prop.id})
        self.assertEqual(request.address, "LOKALEN 8")
        self.assertEqual(request.estate, "LOKALEN 8")

    def test_parking_space_without_address_falls_back(self):
        request = create_legacy_request_without_place(self.env, space_caption="Bilplats")
        parking = create_parking_space(
            self.env,
            maintenance_request_id=request.id,
            address="",
            property_name="PARKEN 9",
        )
        building = create_building(
            self.env, maintenance_request_id=request.id, name="Garagegatan 9"
        )
        request.write({"parking_space_id": parking.id, "building_id": building.id})
        self.assertEqual(request.address, "Garagegatan 9")
        self.assertEqual(request.estate, "PARKEN 9")

    def test_unnamed_facility_falls_back_to_its_building_name(self):
        request = create_legacy_request_without_place(self.env, space_caption="Lokal")
        facility = create_facility(
            self.env,
            maintenance_request_id=request.id,
            name="Namn saknas",
            building_name="Lokalhuset 10",
            property_name="LOKALHUSET 10",
        )
        request.write({"facility_id": facility.id})
        self.assertEqual(request.address, "Lokalhuset 10")
        self.assertEqual(request.estate, "LOKALHUSET 10")

    def test_parking_space_without_address_or_building_shows_its_estate(self):
        request = create_legacy_request_without_place(self.env, space_caption="Bilplats")
        parking = create_parking_space(
            self.env,
            maintenance_request_id=request.id,
            address="",
            property_name="PARKEN 11",
        )
        request.write({"parking_space_id": parking.id})
        self.assertEqual(request.address, "PARKEN 11")
        self.assertEqual(request.estate, "PARKEN 11")


CORE_API_PATH = "odoo.addons.onecore_api.core_api.CoreApi"


@tagged("onecore")
class TestOneCoreCreatePayload(TransactionCase):
    """OneCore's creates, with the vals its odoo-adapter sends (work-order
    service, adapters/odoo-adapter/index.ts): createWorkOrderRecord for Mina
    sidor and createInspectionWorkOrders for besiktning. Every Many2one id
    arrives as a string, and the integration account creates the snapshots
    before the ärende."""

    RENTAL_ID = "705-022-04-0201"

    def setUp(self):
        super().setUp()
        self.integration_user = create_internal_user(
            self.env, name="Integration Testsson"
        )
        self.core_env = self.env(user=self.integration_user)
        self.team = self.env.ref("onecore_maintenance_extension.7")
        mas_module._district_cache.clear()
        sync_module._pest_set_cache.clear()
        self.addCleanup(mas_module._district_cache.clear)
        self.addCleanup(sync_module._pest_set_cache.clear)
        # The lease and tenant ids read back empty inside create(), so reading
        # the ärende would ask OneCore for a lease; that is not what is tested.
        patcher = patch.object(
            RecordManagementService, "_create_missing_lease_and_tenant"
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def _rental_property(self):
        """createRentalPropertyRecord."""
        return self.core_env["maintenance.rental.property"].create(
            {
                "name": self.RENTAL_ID,
                "rental_property_id": self.RENTAL_ID,
                "property_type": "Lägenhet",
                "address": "Coregatan 4",
                "code": "0201",
                "area": "61",
                "entrance": "A",
                "floor": "2",
                "has_elevator": "Nej",
                "estate_code": "2201",
                "estate": "COREN 4",
                "building_code": "220",
                "building": "COREN",
            }
        )

    def _mina_sidor_vals(self):
        """createWorkOrderRecord, for a tvättstuga fault."""
        rental = self._rental_property()
        lease = self.core_env["maintenance.lease"].create(
            {
                "name": f"{self.RENTAL_ID}/01",
                "lease_id": f"{self.RENTAL_ID}/01",
                "lease_number": "01",
                "lease_type": "Bostadskontrakt",
                "lease_start_date": "2020-01-01",
                "lease_end_date": False,
                "contract_date": False,
                "approval_date": False,
            }
        )
        tenant = self.core_env["maintenance.tenant"].create(
            {
                "name": "Testa Testsson",
                "contact_code": "P123456",
                "contact_key": "_ABC123",
                "national_registration_number": "195001011234",
                "email_address": "testa@example.com",
                "phone_number": "",
                "is_tenant": True,
            }
        )
        unit = self.core_env["maintenance.maintenance.unit"].create(
            {
                "name": "Tvättstuga",
                "caption": "Tvättstuga",
                "type": "Tvättstuga",
                "code": "TV01",
            }
        )
        vals = {
            "rental_property_id": str(rental.id),
            "lease_id": str(lease.id),
            "tenant_id": str(tenant.id),
            "maintenance_unit_id": str(unit.id),
            "hearing_impaired": False,
            "call_between": "08:00 - 17:00",
            "pet": "Nej",
            "space_code": "TV",
            "equipment_code": "TM",
            "description": "Tvättmaskinen startar inte",
            "images": [],
            "name": "Felanmäld Tvättstuga - Tvättmaskin",
            "master_key": False,
            "space_caption": "Tvättstuga",
            "maintenance_team_id": self.team.id,
            "maintenance_request_category_id": self.env.ref(
                "onecore_maintenance_extension.category_2"
            ).id,
            "creation_origin": "mimer-nu",
        }
        return vals, rental, unit

    def _besiktning_vals(self):
        """createInspectionWorkOrders, one group."""
        category = self.env["maintenance.request.category"].create(
            {"name": "Besiktning"}
        )
        rental = self._rental_property()
        vals = {
            "name": f"Besiktning INS-1 – {self.team.name}",
            "space_caption": "Lägenhet",
            "description": "<p>Byt tätningslist</p>",
            "rental_property_id": str(rental.id),
            "maintenance_team_id": self.team.id,
            "maintenance_request_category_id": category.id,
            "priority_expanded": "7",
            "search_type": "rentalObjectId",
            "search_value": self.RENTAL_ID,
        }
        return vals, rental

    def test_mina_sidor_create_gets_the_flats_address(self):
        vals, rental, unit = self._mina_sidor_vals()

        request = self.core_env["maintenance.request"].create(vals)

        self.assertEqual(request.rental_property_id, rental)
        self.assertEqual(request.maintenance_unit_id, unit)
        self.assertEqual(request.address, "Coregatan 4")
        self.assertEqual(request.estate, "COREN 4")

    def test_mina_sidor_lagenhet_create_has_its_place(self):
        """A flat fault: core sends Lägenhet and no maintenance unit."""
        vals, rental, _unit = self._mina_sidor_vals()
        vals.update(
            {
                "space_caption": "Lägenhet",
                "space_code": "LGH",
                "maintenance_unit_id": False,
            }
        )

        request = self.core_env["maintenance.request"].create(vals)

        self.assertEqual(request.space_caption, "Lägenhet")
        self.assertEqual(request.rental_property_id, rental)
        self.assertFalse(request.maintenance_unit_id)

    def test_besiktning_create_gets_the_flats_address(self):
        vals, rental = self._besiktning_vals()

        request = self.core_env["maintenance.request"].create(vals)
        # Core's back-ref, written after the create.
        rental.write({"maintenance_request_id": request.id})

        self.assertEqual(request.rental_property_id, rental)
        self.assertEqual(request.address, "Coregatan 4")
        self.assertEqual(request.estate, "COREN 4")

    def test_mina_sidor_create_looks_up_the_district_during_create(self):
        """The location link is readable inside create(), so the district
        is looked up and stamped there, not left for the backfill cron."""
        self.env["ir.config_parameter"].sudo().set_param(
            "onecore_base_url", "https://core.test"
        )
        vals, _rental, _unit = self._mina_sidor_vals()

        with patch(CORE_API_PATH) as MockApi:
            MockApi.return_value.fetch_kvv_area_for_location.return_value = {
                "kvvArea": {"id": 41, "code": "61141", "name": "Distrikt Väst: BÄCKBY"},
                "costCenter": {"id": 4, "code": "61140", "name": "Distrikt Väst"},
                "responsible": None,
            }
            MockApi.return_value.fetch_pest_blocked_rental_ids.return_value = []
            request = self.core_env["maintenance.request"].create(vals)

        MockApi.return_value.fetch_kvv_area_for_location.assert_called_once_with(
            rental_id=self.RENTAL_ID, timeout=LOOKUP_TIMEOUT
        )
        self.assertEqual(request.cost_center_code, "61140")
        self.assertEqual(request.kvv_area_code, "61141")
        self.assertTrue(request.management_area_lookup_at)
