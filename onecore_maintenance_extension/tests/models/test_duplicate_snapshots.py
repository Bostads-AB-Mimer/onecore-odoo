"""A duplicated ärende gets its own copies of the place, contract and tenant
snapshots, so changing or removing them on the duplicate leaves the source's
alone.
"""
from odoo.tests import tagged
from odoo.tests.common import TransactionCase

from ...models.services.record_management_service import RecordManagementService
from ..utils.test_utils import (
    create_building,
    create_facility,
    create_internal_user,
    create_lease,
    create_legacy_request_without_place,
    create_parking_space,
    create_rental_property,
    create_tenant,
)

SNAPSHOT_LINK_FIELDS = (
    "rental_property_id",
    "parking_space_id",
    "staircase_id",
    "maintenance_unit_id",
    "facility_id",
    "building_id",
    "property_id",
    "lease_id",
    "tenant_id",
)


@tagged("onecore")
class TestDuplicateOwnsItsSnapshots(TransactionCase):
    def setUp(self):
        super().setUp()
        self.user = create_internal_user(self.env)

    def _source(self, space_caption, **snapshots):
        """An ärende on ``space_caption`` linking one new snapshot per
        ``link_field=(factory, values)``, as the internal user sees it."""
        request = create_legacy_request_without_place(
            self.env, space_caption, name="Duplicate source"
        )
        links = {
            field: make(self.env, maintenance_request_id=request.id, **values).id
            for field, (make, values) in snapshots.items()
        }
        if links:
            request.sudo().with_context(skip_change_tracking=True).write(links)
        return self.env["maintenance.request"].with_user(self.user).browse(request.id)

    def _lagenhet_source(self):
        return self._source(
            "Lägenhet",
            rental_property_id=(
                create_rental_property,
                {"rental_property_id": "705-001-01-0101"},
            ),
            building_id=(create_building, {"code": "BUILD-A"}),
            lease_id=(create_lease, {"lease_id": "705-001-01-0101/01"}),
            tenant_id=(
                create_tenant,
                {"contact_code": "P123456", "phone_number": "0731111111"},
            ),
        )

    def test_duplicate_gets_its_own_snapshots_with_the_same_values(self):
        source = self._lagenhet_source()
        identities = {
            "rental_property_id": "rental_property_id",
            "building_id": "code",
            "lease_id": "lease_id",
            "tenant_id": "contact_code",
        }
        before = {field: source[field] for field in identities}

        copy = source.copy()

        for field, identity in identities.items():
            with self.subTest(field=field):
                self.assertTrue(copy[field])
                self.assertNotEqual(copy[field].id, before[field].id)
                self.assertEqual(copy[field][identity], before[field][identity])
                self.assertEqual(copy[field].maintenance_request_id.id, copy.id)
                self.assertEqual(source[field], before[field])

    def test_trashing_the_duplicates_object_keeps_the_sources(self):
        source = self._lagenhet_source()
        source_rental = source.rental_property_id
        source_building = source.building_id
        copy = source.copy()
        copy_rental = copy.rental_property_id

        copy.with_user(self.user).action_remove_rental_object()

        self.assertEqual(source.rental_property_id, source_rental)
        self.assertTrue(source_rental.exists())
        self.assertFalse(copy.rental_property_id)
        self.assertFalse(copy_rental.exists())
        self.assertEqual(source.building_id, source_building)

    def test_duplicate_of_bilplats_and_lokal_owns_its_object(self):
        cases = (
            ("Bilplats", "parking_space_id", create_parking_space),
            ("Lokal", "facility_id", create_facility),
        )
        for space, field, make_object in cases:
            with self.subTest(space_caption=space):
                source = self._source(
                    space,
                    **{field: (make_object, {}), "building_id": (create_building, {})},
                )
                source_object = source[field]

                copy = source.copy()
                copy_object = copy[field]

                self.assertNotEqual(copy_object.id, source_object.id)
                self.assertEqual(copy_object.code, source_object.code)

                copy.with_user(self.user).action_remove_rental_object()

                self.assertFalse(copy[field])
                self.assertFalse(copy_object.exists())
                self.assertEqual(source[field], source_object)
                self.assertTrue(source_object.exists())

    def test_removing_the_duplicates_tenant_keeps_the_sources(self):
        source = self._lagenhet_source()
        source_lease, source_tenant = source.lease_id, source.tenant_id
        copy = source.copy()

        RecordManagementService(copy.env).remove_tenant(copy)

        self.assertFalse(copy.lease_id)
        self.assertFalse(copy.tenant_id)
        self.assertEqual(source.lease_id, source_lease)
        self.assertEqual(source.tenant_id, source_tenant)
        self.assertTrue(source_lease.exists())
        self.assertTrue(source_tenant.exists())

    def test_changing_the_duplicates_phone_number_keeps_the_sources(self):
        source = self._lagenhet_source()
        copy = source.copy()

        copy.phone_number = "0701234567"

        self.assertEqual(copy.tenant_id.phone_number, "0701234567")
        self.assertEqual(source.tenant_id.phone_number, "0731111111")

    def test_batch_duplicate_copies_each_sources_own_building(self):
        first = self._source("Byggnad", building_id=(create_building, {"code": "BUILD-A"}))
        second = self._source("Byggnad", building_id=(create_building, {"code": "BUILD-B"}))
        sources = first | second
        source_building_ids = sources.building_id.ids

        copies = sources.copy()

        self.assertEqual(copies.mapped(lambda c: c.building_id.code), ["BUILD-A", "BUILD-B"])
        for copy in copies:
            self.assertNotIn(copy.building_id.id, source_building_ids)
            self.assertEqual(copy.building_id.maintenance_request_id.id, copy.id)

    def test_batch_duplicate_creates_snapshots_only_where_the_source_has_them(self):
        without_place = self._source("Övrigt")
        with_building = self._source("Byggnad", building_id=(create_building, {}))
        Building = self.env["maintenance.building"].sudo()
        before = Building.search_count([])

        copies = (without_place | with_building).copy()

        for field in SNAPSHOT_LINK_FIELDS:
            self.assertFalse(copies[0][field], field)
        self.assertEqual(Building.search_count([]), before + 1)

    def test_a_link_given_in_default_is_left_alone(self):
        source = self._lagenhet_source()
        other = create_building(self.env, code="BUILD-OTHER")

        copy = source.copy(default={"building_id": other.id})

        self.assertEqual(copy.building_id, other)
        self.assertFalse(other.maintenance_request_id)
        self.assertNotEqual(copy.rental_property_id.id, source.rental_property_id.id)

    def test_duplicates_own_snapshots_leave_no_change_note(self):
        source = self._lagenhet_source()

        copy = source.copy()

        self.assertNotEqual(copy.building_id.id, source.building_id.id)
        messages = self.env["mail.message"].search(
            [("model", "=", "maintenance.request"), ("res_id", "=", copy.id)]
        )
        bodies = " ".join(str(message.body or "") for message in messages)
        self.assertNotIn("Hyresobjekt", bodies)
        self.assertNotIn("Byggnad", bodies)
