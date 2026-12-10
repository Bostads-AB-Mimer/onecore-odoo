"""A new ärende on a Utrymme that needs a place can't be saved without one,
and the Objektsinformation trash can doesn't remove the last place.

Övrigt and Gården/Utomhus need no place. Existing ärenden stay editable.
"""
from unittest.mock import Mock, patch

from odoo.exceptions import UserError
from odoo.tests import Form, tagged
from odoo.tests.common import TransactionCase

from ...models.services.management_area_service import ManagementAreaService
from ..utils.test_utils import (
    create_building,
    create_building_option,
    create_facility,
    create_internal_user,
    create_lease_option,
    create_maintenance_request,
    create_legacy_request_without_place,
    create_maintenance_unit,
    create_parking_space,
    create_property_option,
    create_rental_property,
    create_rental_property_option,
    create_tenant_option,
)

ONCHANGE_LOGGER = "odoo.tests.form.onchange"
SERVICE_LOGGER = (
    "odoo.addons.onecore_maintenance_extension.models.services."
    "record_management_service"
)

LOCATION_LINK_FIELDS = (
    "rental_property_id",
    "parking_space_id",
    "staircase_id",
    "maintenance_unit_id",
    "facility_id",
    "building_id",
    "property_id",
)

SPACES_NEEDING_A_PLACE = (
    "Lägenhet",
    "Bilplats",
    "Lokal",
    "Uppgång",
    "Byggnad",
    "Fastighet",
    "Tvättstuga",
    "Miljöbod",
    "Lekplats",
    "Vind",
    "Källare",
    "Cykelförråd",
)


def place_required_message(space):
    return (
        f"Utrymme {space} kräver en plats. Sök fram och välj ett objekt innan "
        "du sparar."
    )


def last_place_message(request, space):
    return (
        f"Hyresobjektet är den enda platsen på od-{request.id} och kan inte tas "
        f"bort när Utrymme är {space}. Byt objekt med "
        '"Lägg till / ändra hyresobjekt" (pennan) i stället.'
    )


@tagged("onecore")
class TestRequirePlaceOnCreate(TransactionCase):
    def setUp(self):
        super().setUp()
        self.user = create_internal_user(self.env)
        self.user_env = self.env(user=self.user)
        self.Request = self.user_env["maintenance.request"]
        self.category = self.env.ref("onecore_maintenance_extension.category_1")

    def _vals(self, space_caption, **kwargs):
        vals = {
            "name": f"Test {space_caption}",
            "maintenance_request_category_id": self.category.id,
            "space_caption": space_caption,
            "priority_expanded": "7",
        }
        vals.update(kwargs)
        return vals

    def _request_count(self):
        return self.env["maintenance.request"].sudo().search_count([])

    # Refused -------------------------------------------------------------

    def test_create_lagenhet_without_place_is_refused(self):
        before = self._request_count()

        with self.assertRaises(UserError) as caught:
            self.Request.create(self._vals("Lägenhet"))

        self.assertEqual(str(caught.exception), place_required_message("Lägenhet"))
        self.assertEqual(self._request_count(), before)

    def test_form_lagenhet_without_search_is_refused_on_save(self):
        before = self._request_count()
        form = Form(self.Request)
        form.name = "Formtest utan plats"
        form.maintenance_request_category_id = self.category
        form.space_caption = "Lägenhet"

        with self.assertRaises(UserError) as caught:
            form.save()

        self.assertEqual(str(caught.exception), place_required_message("Lägenhet"))
        self.assertEqual(self._request_count(), before)

    def test_every_space_needing_a_place_is_refused_without_one(self):
        for space in SPACES_NEEDING_A_PLACE:
            with self.subTest(space_caption=space):
                before = self._request_count()

                with self.assertRaises(UserError) as caught:
                    self.Request.create(self._vals(space))

                self.assertEqual(str(caught.exception), place_required_message(space))
                self.assertEqual(self._request_count(), before)

    def test_form_byggnad_search_without_hit_is_refused_on_save(self):
        """The building search finds nothing, so no option and no place."""
        api = Mock()
        api.fetch_building.return_value = None
        buildings_before = self.env["maintenance.building"].sudo().search_count([])
        before = self._request_count()

        with patch.object(type(self.Request), "get_core_api", return_value=api):
            with self.assertLogs(ONCHANGE_LOGGER, "WARNING"):
                form = Form(self.Request)
                form.name = "Formtest byggnad utan träff"
                form.maintenance_request_category_id = self.category
                form.space_caption = "Byggnad"
                form.search_type = "buildingCode"
                form.search_value = "123-456"

            with self.assertRaises(UserError) as caught:
                form.save()

        api.fetch_building.assert_called_once_with("123-456", "Byggnad")
        self.assertEqual(str(caught.exception), place_required_message("Byggnad"))
        self.assertEqual(self._request_count(), before)
        self.assertEqual(
            self.env["maintenance.building"].sudo().search_count([]), buildings_before
        )

    def test_batch_with_one_request_without_place_creates_none_and_calls_no_core(self):
        before = self._request_count()

        with patch.object(
            type(self.Request), "_send_creation_sms"
        ) as send_sms, patch.object(ManagementAreaService, "populate") as populate:
            with self.assertRaises(UserError) as caught:
                self.Request.create([self._vals("Övrigt"), self._vals("Lägenhet")])

        self.assertEqual(str(caught.exception), place_required_message("Lägenhet"))
        self.assertEqual(self._request_count(), before)
        send_sms.assert_not_called()
        populate.assert_not_called()

    def test_stale_building_option_with_byggnad_is_refused(self):
        option = create_building_option(self.user_env)
        option_id = option.id
        option.unlink()
        buildings_before = self.env["maintenance.building"].sudo().search_count([])

        with self.assertRaises(UserError) as caught:
            self.Request.create(self._vals("Byggnad", building_option_id=option_id))

        self.assertEqual(str(caught.exception), place_required_message("Byggnad"))
        self.assertEqual(
            self.env["maintenance.building"].sudo().search_count([]), buildings_before
        )

    # Allowed -------------------------------------------------------------

    def test_spaces_without_place_requirement_are_created(self):
        for space in ("Övrigt", "Gården/Utomhus"):
            with self.subTest(space_caption=space):
                request = self.Request.create(self._vals(space))

                self.assertTrue(request.exists())
                self.assertEqual(request.space_caption, space)
                for field in LOCATION_LINK_FIELDS:
                    self.assertFalse(request[field], field)

    def test_building_or_property_option_alone_is_a_place(self):
        cases = (
            ("Tvättstuga", "building_option_id", create_building_option, "building_id"),
            ("Cykelförråd", "property_option_id", create_property_option, "property_id"),
            ("Lägenhet", "building_option_id", create_building_option, "building_id"),
        )
        for space, option_field, make_option, link_field in cases:
            with self.subTest(space_caption=space, option=option_field):
                option = make_option(self.user_env)

                request = self.Request.create(
                    self._vals(space, **{option_field: option.id})
                )

                self.assertEqual(request.space_caption, space)
                self.assertEqual(request[link_field].code, option.code)

    def test_stale_building_option_with_ovrigt_creates_no_building(self):
        option = create_building_option(self.user_env)
        option_id = option.id
        option.unlink()
        buildings_before = self.env["maintenance.building"].sudo().search_count([])

        with self.assertLogs(SERVICE_LOGGER, "WARNING") as logs:
            request = self.Request.create(
                self._vals("Övrigt", building_option_id=option_id)
            )

        self.assertTrue(request.exists())
        self.assertFalse(request.building_id)
        self.assertEqual(
            [record.getMessage() for record in logs.records],
            [
                f"Option maintenance.building.option {option_id} no longer "
                f"exists; ignored for od-{request.id}"
            ],
        )
        self.assertEqual(
            self.env["maintenance.building"].sudo().search_count([]), buildings_before
        )

    # Existing ärenden without a place stay editable ----------------------

    def _legacy_lagenhet(self):
        request = create_legacy_request_without_place(self.env, space_caption="Lägenhet")
        self.assertEqual(request.space_caption, "Lägenhet")
        for field in LOCATION_LINK_FIELDS:
            self.assertFalse(request[field], field)
        self.assertFalse(
            request.message_ids.filtered(lambda message: "Utrymme" in (message.body or "")),
            "the fixture's Utrymme move must not leave a change note",
        )
        return self.user_env["maintenance.request"].browse(request.id)

    def test_existing_lagenhet_without_place_can_be_edited(self):
        request = self._legacy_lagenhet()

        request.write({"description": "<p>Ny beskrivning</p>"})

        self.assertEqual(request.description, "<p>Ny beskrivning</p>")

    def test_archived_lagenhet_without_place_can_be_edited(self):
        request = self._legacy_lagenhet()
        request.sudo().write({"archive": True})

        request.write({"description": "<p>Arkiverad</p>"})

        self.assertEqual(request.description, "<p>Arkiverad</p>")

    def test_closed_lagenhet_without_place_can_be_edited(self):
        request = self._legacy_lagenhet()
        request.sudo().write({"stage_id": self.env.ref("maintenance.stage_6").id})
        self.assertEqual(request.stage_id, self.env.ref("maintenance.stage_6"))

        request.write({"description": "<p>Avslutad</p>"})

        self.assertEqual(request.description, "<p>Avslutad</p>")


@tagged("onecore")
class TestRemoveLastPlace(TransactionCase):
    """The Objektsinformation trash can, through the button's method."""

    def setUp(self):
        super().setUp()
        self.manager = create_internal_user(self.env)

    def _request_with(self, space_caption, make_object, field):
        request = create_legacy_request_without_place(self.env, space_caption=space_caption)
        obj = make_object(self.env, maintenance_request_id=request.id)
        request.write({field: obj.id})
        return self.env["maintenance.request"].browse(request.id), obj

    def _assert_refused(self, request, obj, field, space):
        with self.assertRaises(UserError) as caught:
            request.with_user(self.manager).action_remove_rental_object()

        self.assertEqual(str(caught.exception), last_place_message(request, space))
        self.assertEqual(request[field], obj)
        self.assertTrue(obj.exists())

    def test_lagenhet_with_only_rental_property_is_refused(self):
        request, rental = self._request_with(
            "Lägenhet", create_rental_property, "rental_property_id"
        )
        self._assert_refused(request, rental, "rental_property_id", "Lägenhet")

    def test_bilplats_with_only_parking_space_is_refused(self):
        request, parking = self._request_with(
            "Bilplats", create_parking_space, "parking_space_id"
        )
        self._assert_refused(request, parking, "parking_space_id", "Bilplats")

    def test_lokal_with_only_facility_is_refused(self):
        request, facility = self._request_with("Lokal", create_facility, "facility_id")
        self._assert_refused(request, facility, "facility_id", "Lokal")

    def test_lagenhet_with_a_building_too_is_removed_and_keeps_the_building(self):
        request, rental = self._request_with(
            "Lägenhet", create_rental_property, "rental_property_id"
        )
        building = create_building(self.env, maintenance_request_id=request.id)
        request.write({"building_id": building.id})

        request.with_user(self.manager).action_remove_rental_object()

        self.assertFalse(request.rental_property_id)
        self.assertFalse(rental.exists())
        self.assertEqual(request.building_id, building)

    def test_lagenhet_with_a_maintenance_unit_too_is_refused(self):
        """A maintenance unit serves the rental object; it isn't a place of
        its own for the trash can."""
        request, rental = self._request_with(
            "Lägenhet", create_rental_property, "rental_property_id"
        )
        unit = create_maintenance_unit(
            self.env, maintenance_request_id=request.id, type="Tvättstuga"
        )
        request.write({"maintenance_unit_id": unit.id})

        self._assert_refused(request, rental, "rental_property_id", "Lägenhet")
        self.assertEqual(request.maintenance_unit_id, unit)

    def test_tvattstuga_keeps_its_unit_as_the_place(self):
        """On a Utrymme that is a maintenance unit, the unit is the place."""
        request, rental = self._request_with(
            "Tvättstuga", create_rental_property, "rental_property_id"
        )
        unit = create_maintenance_unit(
            self.env, maintenance_request_id=request.id, type="Tvättstuga"
        )
        request.write({"maintenance_unit_id": unit.id})

        request.with_user(self.manager).action_remove_rental_object()

        self.assertFalse(request.rental_property_id)
        self.assertEqual(request.maintenance_unit_id, unit)

    def test_closed_lagenhet_with_only_rental_property_is_refused(self):
        request, rental = self._request_with(
            "Lägenhet", create_rental_property, "rental_property_id"
        )
        request.with_user(self.manager).write(
            {"stage_id": self.env.ref("maintenance.stage_6").id}
        )
        self.assertTrue(request.stage_id.done)

        self._assert_refused(request, rental, "rental_property_id", "Lägenhet")

    def test_ovrigt_with_only_rental_property_is_removed(self):
        request, rental = self._request_with(
            "Övrigt", create_rental_property, "rental_property_id"
        )

        request.with_user(self.manager).action_remove_rental_object()

        self.assertFalse(request.rental_property_id)
        self.assertFalse(rental.exists())

    def test_archived_lagenhet_with_only_rental_property_is_removed(self):
        request, rental = self._request_with(
            "Lägenhet", create_rental_property, "rental_property_id"
        )
        request.sudo().write({"archive": True})

        request.with_user(self.manager).action_remove_rental_object()

        self.assertFalse(request.rental_property_id)
        self.assertFalse(rental.exists())

    def test_lagenhet_with_nothing_attached_is_a_noop(self):
        request = create_legacy_request_without_place(self.env, space_caption="Lägenhet")
        request = self.env["maintenance.request"].browse(request.id)

        request.with_user(self.manager).action_remove_rental_object()

        for field in LOCATION_LINK_FIELDS:
            self.assertFalse(request[field], field)


@tagged("onecore")
class TestNoResultsWarningNamesThePlace(TransactionCase):
    """The "Inga resultat" warning says the ärende can't be saved, on a
    Utrymme that needs a place."""

    def setUp(self):
        super().setUp()
        self.user_env = self.env(user=create_internal_user(self.env))

    def _warning_for_building_search(self, space_caption):
        Request = self.user_env["maintenance.request"]
        api = Mock()
        api.fetch_building.return_value = None
        with patch.object(type(Request), "get_core_api", return_value=api):
            with self.assertLogs(ONCHANGE_LOGGER, "WARNING") as logs:
                form = Form(Request)
                form.name = "Test"
                form.space_caption = space_caption
                form.search_type = "buildingCode"
                form.search_value = "123-456"
        return [record.getMessage() for record in logs.records]

    def test_byggnad_no_hit_says_it_cant_be_saved(self):
        messages = self._warning_for_building_search("Byggnad")

        self.assertIn(
            "Inga resultat Kunde inte hitta något resultat för 123-456. "
            "Kontrollera att sökvärdet är korrekt. "
            "Ärendet kan inte sparas utan en plats.",
            messages,
        )

    def test_ovrigt_no_hit_has_no_extra_sentence(self):
        messages = self._warning_for_building_search("Övrigt")

        self.assertIn(
            "Inga resultat Kunde inte hitta något resultat för 123-456. "
            "Kontrollera att sökvärdet är korrekt.",
            messages,
        )


@tagged("onecore")
class TestDuplicateNeedsAPlace(TransactionCase):
    """Duplicating an ärende that needs a place and has none is refused,
    with advice that names the source."""

    def setUp(self):
        super().setUp()
        self.user = create_internal_user(self.env)
        self.user_env = self.env(user=self.user)

    def _request_count(self):
        return self.env["maintenance.request"].sudo().search_count([])

    def test_duplicate_of_lagenhet_without_place_is_refused(self):
        source = create_legacy_request_without_place(self.env, "Lägenhet")
        before = self._request_count()

        with self.assertRaises(UserError) as caught:
            source.with_user(self.user).copy()

        self.assertEqual(
            str(caught.exception),
            f"Ärendet od-{source.id} saknar plats. Lägg till en plats på "
            f"od-{source.id} innan du duplicerar.",
        )
        self.assertEqual(self._request_count(), before)

    def test_duplicate_of_every_space_needing_a_place_is_refused(self):
        for space in SPACES_NEEDING_A_PLACE:
            with self.subTest(space_caption=space):
                source = create_legacy_request_without_place(self.env, space)

                with self.assertRaises(UserError) as caught:
                    source.with_user(self.user).copy()

                self.assertIn(
                    f"Ärendet od-{source.id} saknar plats", str(caught.exception)
                )
                self.assertIn("innan du duplicerar", str(caught.exception))

    def test_duplicate_of_lagenhet_with_a_place_is_created(self):
        option = create_building_option(self.user_env)
        source = create_maintenance_request(
            self.user_env, space_caption="Lägenhet", building_option_id=option.id
        )
        before = self._request_count()

        copy = source.copy()

        self.assertNotEqual(copy.id, source.id)
        self.assertEqual(copy.space_caption, "Lägenhet")
        self.assertEqual(self._request_count(), before + 1)
        self.assertNotEqual(copy.building_id.id, source.building_id.id)
        self.assertEqual(copy.building_id.code, option.code)

    def test_duplicate_of_ovrigt_without_place_is_created(self):
        source = create_maintenance_request(self.user_env, space_caption="Övrigt")
        before = self._request_count()

        copy = source.copy()

        self.assertNotEqual(copy.id, source.id)
        self.assertEqual(copy.space_caption, "Övrigt")
        self.assertEqual(self._request_count(), before + 1)


@tagged("onecore")
class TestOptionBelongsToTheCreatingUser(TransactionCase):
    """A search option of another user is ignored like a missing one."""

    def setUp(self):
        super().setUp()
        self.owner = create_internal_user(self.env)
        self.other = create_internal_user(self.env)
        self.owner_env = self.env(user=self.owner)
        self.other_env = self.env(user=self.other)

    def _building_count(self):
        return self.env["maintenance.building"].sudo().search_count([])

    def test_byggnad_with_another_users_option_is_refused(self):
        option = create_building_option(self.owner_env)
        buildings_before = self._building_count()
        requests_before = self.env["maintenance.request"].sudo().search_count([])

        with self.assertLogs(SERVICE_LOGGER, "WARNING"):
            with self.assertRaises(UserError) as caught:
                create_maintenance_request(
                    self.other_env,
                    space_caption="Byggnad",
                    building_option_id=option.id,
                )

        self.assertEqual(str(caught.exception), place_required_message("Byggnad"))
        self.assertEqual(self._building_count(), buildings_before)
        self.assertEqual(
            self.env["maintenance.request"].sudo().search_count([]), requests_before
        )
        self.assertTrue(option.exists())

    def test_ovrigt_with_another_users_option_is_created_without_the_place(self):
        option = create_building_option(self.owner_env)
        buildings_before = self._building_count()

        with self.assertLogs(SERVICE_LOGGER, "WARNING") as logs:
            request = create_maintenance_request(
                self.other_env, space_caption="Övrigt", building_option_id=option.id
            )

        self.assertFalse(request.building_id)
        self.assertEqual(
            [record.getMessage() for record in logs.records],
            [
                f"Option maintenance.building.option {option.id} no longer "
                f"exists; ignored for od-{request.id}"
            ],
        )
        self.assertEqual(self._building_count(), buildings_before)

    def test_the_owners_own_option_is_used(self):
        option = create_building_option(self.owner_env)

        request = create_maintenance_request(
            self.owner_env, space_caption="Byggnad", building_option_id=option.id
        )

        self.assertEqual(request.building_id.code, option.code)

    def test_another_users_property_option_is_refused_on_fastighet(self):
        option = create_property_option(self.owner_env)

        with self.assertLogs(SERVICE_LOGGER, "WARNING"):
            with self.assertRaises(UserError) as caught:
                create_maintenance_request(
                    self.other_env,
                    space_caption="Fastighet",
                    property_option_id=option.id,
                )

        self.assertEqual(str(caught.exception), place_required_message("Fastighet"))

    def _count(self, model):
        return self.env[model].sudo().search_count([])

    def _assert_ignored(self, logs, model, option_id, request):
        self.assertEqual(
            [record.getMessage() for record in logs.records],
            [
                f"Option {model} {option_id} no longer exists; ignored for "
                f"od-{request.id}"
            ],
        )

    def test_another_users_lease_option_is_ignored(self):
        option = create_lease_option(self.owner_env)
        leases_before = self._count("maintenance.lease")

        with self.assertLogs(SERVICE_LOGGER, "WARNING") as logs:
            request = create_maintenance_request(
                self.other_env, lease_option_id=option.id
            )

        self.assertTrue(request.exists())
        self.assertFalse(request.lease_id)
        self.assertEqual(self._count("maintenance.lease"), leases_before)
        self._assert_ignored(logs, "maintenance.lease.option", option.id, request)

    def test_another_users_tenant_option_is_ignored(self):
        option = create_tenant_option(self.owner_env)
        tenants_before = self._count("maintenance.tenant")

        with self.assertLogs(SERVICE_LOGGER, "WARNING") as logs:
            request = create_maintenance_request(
                self.other_env,
                tenant_option_id=option.id,
                hidden_from_my_pages=True,
            )

        self.assertFalse(request.tenant_id)
        self.assertEqual(self._count("maintenance.tenant"), tenants_before)
        self._assert_ignored(logs, "maintenance.tenant.option", option.id, request)

    def test_deleted_lease_option_is_ignored(self):
        option = create_lease_option(self.owner_env)
        option_id = option.id
        option.unlink()
        leases_before = self._count("maintenance.lease")

        with self.assertLogs(SERVICE_LOGGER, "WARNING") as logs:
            request = create_maintenance_request(
                self.owner_env, lease_option_id=option_id
            )

        self.assertFalse(request.lease_id)
        self.assertEqual(self._count("maintenance.lease"), leases_before)
        self._assert_ignored(logs, "maintenance.lease.option", option_id, request)

    def test_deleted_tenant_option_is_ignored(self):
        option = create_tenant_option(self.owner_env)
        option_id = option.id
        option.unlink()
        tenants_before = self._count("maintenance.tenant")

        with self.assertLogs(SERVICE_LOGGER, "WARNING") as logs:
            request = create_maintenance_request(
                self.owner_env,
                tenant_option_id=option_id,
                hidden_from_my_pages=True,
            )

        self.assertFalse(request.tenant_id)
        self.assertEqual(self._count("maintenance.tenant"), tenants_before)
        self._assert_ignored(logs, "maintenance.tenant.option", option_id, request)

    def test_no_creation_sms_when_the_tenant_option_is_ignored(self):
        """The form sends the phone number along with the tenant option."""
        option = create_tenant_option(self.owner_env)
        option_id = option.id
        option.unlink()

        with patch.object(type(self.env["mail.message"]), "_send_sms") as send_sms:
            with self.assertLogs(SERVICE_LOGGER, "WARNING"):
                create_maintenance_request(
                    self.owner_env,
                    tenant_option_id=option_id,
                    phone_number="0701234567",
                )

        send_sms.assert_not_called()

    def test_the_owners_own_lease_and_tenant_options_are_used(self):
        lease_option = create_lease_option(
            self.owner_env, lease_id="705-023-04-0201/01"
        )
        tenant_option = create_tenant_option(
            self.owner_env, lease_option_id=lease_option.id
        )

        request = create_maintenance_request(
            self.owner_env,
            lease_option_id=lease_option.id,
            tenant_option_id=tenant_option.id,
            hidden_from_my_pages=True,
        )

        self.assertEqual(request.lease_id.lease_id, "705-023-04-0201/01")
        self.assertEqual(request.tenant_id.contact_code, tenant_option.contact_code)

    def test_another_users_rental_property_option_is_refused_on_lagenhet(self):
        option = create_rental_property_option(self.owner_env)
        rentals_before = self._count("maintenance.rental.property")
        requests_before = self._count("maintenance.request")

        with self.assertLogs(SERVICE_LOGGER, "WARNING"):
            with self.assertRaises(UserError) as caught:
                create_maintenance_request(
                    self.other_env,
                    space_caption="Lägenhet",
                    rental_property_option_id=option.id,
                )

        self.assertEqual(str(caught.exception), place_required_message("Lägenhet"))
        self.assertEqual(self._count("maintenance.rental.property"), rentals_before)
        self.assertEqual(self._count("maintenance.request"), requests_before)
        self.assertTrue(option.exists())


@tagged("onecore")
class TestCanRemoveRentalObject(TransactionCase):
    """``can_remove_rental_object`` says what the trash can button does."""

    def setUp(self):
        super().setUp()
        self.manager = create_internal_user(self.env)

    def _request_with(self, space_caption, make_object, field):
        request = create_legacy_request_without_place(self.env, space_caption)
        obj = make_object(self.env, maintenance_request_id=request.id)
        request.write({field: obj.id})
        return self.env["maintenance.request"].browse(request.id)

    def _can_remove(self, request):
        return request.with_user(self.manager).can_remove_rental_object

    def test_lagenhet_with_only_rental_property_cannot_be_removed(self):
        request = self._request_with(
            "Lägenhet", create_rental_property, "rental_property_id"
        )

        self.assertIs(self._can_remove(request), False)
        with self.assertRaises(UserError) as caught:
            request.with_user(self.manager).action_remove_rental_object()
        self.assertEqual(str(caught.exception), last_place_message(request, "Lägenhet"))

    def test_lagenhet_with_a_building_too_can_be_removed(self):
        request = self._request_with(
            "Lägenhet", create_rental_property, "rental_property_id"
        )
        building = create_building(self.env, maintenance_request_id=request.id)
        request.write({"building_id": building.id})

        self.assertIs(self._can_remove(request), True)
        request.with_user(self.manager).action_remove_rental_object()
        self.assertFalse(request.rental_property_id)
        self.assertIs(self._can_remove(request), False)

    def test_archived_lagenhet_with_only_rental_property_can_be_removed(self):
        request = self._request_with(
            "Lägenhet", create_rental_property, "rental_property_id"
        )
        request.sudo().write({"archive": True})

        self.assertIs(self._can_remove(request), True)

    def test_tvattstuga_keeps_its_unit_so_the_object_can_be_removed(self):
        request = self._request_with(
            "Tvättstuga", create_rental_property, "rental_property_id"
        )
        unit = create_maintenance_unit(
            self.env, maintenance_request_id=request.id, type="Tvättstuga"
        )
        request.write({"maintenance_unit_id": unit.id})

        self.assertIs(self._can_remove(request), True)

    def test_lagenhet_with_only_a_maintenance_unit_besides_cannot_be_removed(self):
        request = self._request_with(
            "Lägenhet", create_rental_property, "rental_property_id"
        )
        unit = create_maintenance_unit(
            self.env, maintenance_request_id=request.id, type="Tvättstuga"
        )
        request.write({"maintenance_unit_id": unit.id})

        self.assertIs(self._can_remove(request), False)

    def test_ovrigt_with_only_rental_property_can_be_removed(self):
        request = self._request_with(
            "Övrigt", create_rental_property, "rental_property_id"
        )

        self.assertIs(self._can_remove(request), True)

    def test_parking_space_and_facility_count_as_rental_objects(self):
        cases = (
            ("Övrigt", create_parking_space, "parking_space_id"),
            ("Övrigt", create_facility, "facility_id"),
        )
        for space, make_object, field in cases:
            with self.subTest(field=field):
                request = self._request_with(space, make_object, field)

                self.assertIs(self._can_remove(request), True)

    def test_lagenhet_with_a_building_but_no_rental_object_cannot_be_removed(self):
        request = create_legacy_request_without_place(self.env, "Lägenhet")
        building = create_building(self.env, maintenance_request_id=request.id)
        request.write({"building_id": building.id})

        self.assertIs(self._can_remove(request), False)

    def test_nothing_attached_cannot_be_removed(self):
        request = create_legacy_request_without_place(self.env, "Lägenhet")

        self.assertIs(self._can_remove(request), False)

    def test_trash_button_is_hidden_by_the_field(self):
        from lxml import etree

        view = self.env.ref(
            "onecore_maintenance_extension.hr_equipment_request_view_form_extension"
        )
        arch = etree.fromstring(view.arch_db)
        (button,) = arch.xpath("//button[@name='action_remove_rental_object']")

        self.assertIn("can_remove_rental_object", button.get("invisible"))
