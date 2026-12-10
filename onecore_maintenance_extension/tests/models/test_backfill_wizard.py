from unittest.mock import MagicMock, patch

from odoo.tests.common import TransactionCase
from odoo.tests import Form, tagged
from odoo.exceptions import UserError

from ..utils.test_utils import (
    create_building,
    create_external_contractor_user,
    create_internal_user,
    create_maintenance_request,
    create_legacy_request_without_place,
    create_maintenance_team,
    create_maintenance_unit,
    create_property,
    create_rental_property,
    create_tenant,
)
from ...models.services.management_area_service import ManagementAreaService
from ...models.services.onecore_flag_sync_service import OneCoreFlagSyncService
from ...models.services.record_management_service import RecordManagementService

SOFT_RELOAD = {"type": "ir.actions.client", "tag": "soft_reload"}


def _residence(rental_id, code):
    return {
        "rentalInformation": {"rentalId": rental_id},
        "name": f"Gatan {code}",
        "code": code,
        "type": {"name": "4 rum och kök"},
        "areaSize": 96,
        "entrance": "03",
        "accessibility": {"elevator": False},
        "property": {"code": "P-1", "name": "Klädnypan 3"},
        "building": {"code": "B-1", "name": "Byggnaden"},
    }


def _parking(rental_id, code):
    return {
        "parkingSpace": {
            "name": f"P {code}",
            "code": code,
            "parkingSpaceType": {"name": "Parkeringsplats utan el", "code": "PP"},
            "parkingNumber": code,
        },
        "propertyCode": "P-1",
        "propertyName": "Klädnypan 3",
        "address": {
            "streetAddress": "Håkantorpsgatan 117",
            "postalCode": "72340",
            "city": "Västerås",
        },
    }


def _facility(rental_id, code):
    return {
        "name": f"Lokal {code}",
        "code": code,
        "type": {"name": "Butik", "code": "BUT"},
        "area": 120,
        "building": {"code": "B-1", "name": "Byggnaden"},
        "property": {"code": "P-1", "name": "Klädnypan 3"},
        "rentalInformation": {"type": {"name": "Lokal"}},
    }


def _tenant(contact_code, name):
    first, last = name.split(" ", 1)
    return {
        "contactCode": contact_code,
        "contactKey": "K-" + contact_code,
        "firstName": first,
        "lastName": last,
        "nationalRegistrationNumber": "194903073015",
        "emailAddress": "t@example.com",
        "phoneNumbers": [{"phoneNumber": "0700000000", "isMainNumber": 1}],
        "isTenant": True,
        "specialAttention": False,
    }


def _lease(lease_id, rental_id, lease_type, contact_code, name):
    return {
        "leaseId": lease_id,
        "leaseNumber": lease_id.split("/")[-1],
        "type": lease_type,
        "status": "Current",
        "leaseStartDate": "1977-06-01",
        "lastDebitDate": False,
        "contractDate": "1977-05-01",
        "approvalDate": "1977-05-15",
        "rentalPropertyId": rental_id,
        "tenants": [_tenant(contact_code, name)],
    }


RES_LEASE = _lease(
    "216-034-03-0101/01", "216-034-03-0101", "Bostadskontrakt", "P005468", "Sven Olofsson"
)
PARK_LEASE = _lease(
    "216-704-00-0034/01", "216-704-00-0034", "P-Platskontrakt", "P005468", "Sven Olofsson"
)
OTHER_RES_LEASE = _lease(
    "700-111-22-3333/01", "700-111-22-3333", "Bostadskontrakt", "P000999", "Bengt Bengtsson"
)

RESIDENCE = _residence("216-034-03-0101", "RES-001")
OTHER_RESIDENCE = _residence("700-111-22-3333", "RES-OTHER")
PARKING = _parking("216-704-00-0034", "0034")
FACILITY_LEASE = _lease(
    "216-900-00-0001/01", "216-900-00-0001", "Lokalkontrakt", "P005468", "Sven Olofsson"
)
FACILITY = _facility("216-900-00-0001", "LOK-001")

# A co-signed lease: two tenants in payload order (primary first).
CO_SIGNED_LEASE = dict(
    RES_LEASE,
    tenants=[_tenant("P005468", "Sven Olofsson"), _tenant("P009999", "Anna Andersson")],
)
# A contract with no tenants (should never occur in real data, but must be handled).
TENANTLESS_LEASE = dict(OTHER_RES_LEASE, tenants=[])


@tagged("onecore")
class TestBackfillWizard(TransactionCase):
    def setUp(self):
        super().setUp()
        self.fake_api = MagicMock()

    def _wizard(self, request, kind):
        return self.env["maintenance.backfill.wizard"].create(
            {"maintenance_request_id": request.id, "lookup_kind": kind}
        )

    def _onecore_returns(self, leases, residence=None, parking=None, facility=None):
        """Stub the two calls a lookup makes: the leases, then their object."""
        self.fake_api.fetch_leases_unfiltered.return_value = leases
        self.fake_api.fetch_residence.return_value = residence
        self.fake_api.fetch_parking_space.return_value = parking
        self.fake_api.fetch_facility.return_value = facility

    def _lease_options(self):
        return self.env["maintenance.lease.option"].search(
            [("user_id", "=", self.env.uid)]
        )

    def test_object_lookup_attaches_object_lease_tenant(self):
        request = create_legacy_request_without_place(self.env, space_caption="Lägenhet")
        self._onecore_returns([RES_LEASE], residence=RESIDENCE)
        wiz = self._wizard(request, "rental_object")
        wiz.lookup_value = "216-034-03-0101"
        with patch.object(type(wiz), "_get_core_api", return_value=self.fake_api):
            wiz.action_search()
            self.assertTrue(wiz.lease_option_id)
            self.assertFalse(wiz.is_vacant)  # a contract was found
            wiz.action_confirm()
            # A first tenant was attached - the wizard pauses to ask before
            # closing (MIM-1953).
            result = wiz.action_confirm_hide()

        self.assertEqual(result, SOFT_RELOAD)
        reloaded = self.env["maintenance.request"].browse(request.id)
        reloaded.invalidate_recordset()
        self.assertTrue(reloaded.rental_property_id)
        self.assertTrue(reloaded.lease_id)
        self.assertEqual(reloaded.contact_code, "P005468")

    def test_tenant_lookup_attaches_object_lease_tenant(self):
        request = create_legacy_request_without_place(self.env, space_caption="Lägenhet")
        self._onecore_returns([RES_LEASE], residence=RESIDENCE)
        wiz = self._wizard(request, "tenant")
        wiz.lookup_value = "P005468"
        with patch.object(type(wiz), "_get_core_api", return_value=self.fake_api):
            wiz.action_search()
            self.assertTrue(wiz.lease_option_id)
            wiz.action_confirm()

        reloaded = self.env["maintenance.request"].browse(request.id)
        reloaded.invalidate_recordset()
        self.assertTrue(reloaded.rental_property_id)
        self.assertTrue(reloaded.lease_id)
        self.assertEqual(reloaded.contact_code, "P005468")
        self.assertEqual(reloaded.space_caption, "Lägenhet")

    def test_vacant_object_attaches_object_only(self):
        request = create_legacy_request_without_place(self.env, space_caption="Lägenhet")
        self._onecore_returns([], residence=RESIDENCE)
        wiz = self._wizard(request, "rental_object")
        wiz.lookup_value = "216-034-03-0101"
        with patch.object(type(wiz), "_get_core_api", return_value=self.fake_api):
            wiz.action_search()
            self.assertFalse(wiz.lease_option_id)
            self.assertTrue(wiz.is_vacant)  # flagged for the wizard banner
            result = wiz.action_confirm()

        # No tenant attached - nothing to ask about, the dialog closes directly.
        self.assertEqual(result, SOFT_RELOAD)
        reloaded = self.env["maintenance.request"].browse(request.id)
        reloaded.invalidate_recordset()
        self.assertTrue(reloaded.rental_property_id)
        self.assertFalse(reloaded.tenant_id)
        # No tenant attached - nothing new to hide from Mina sidor (MIM-1953).
        self.assertFalse(reloaded.hidden_from_my_pages)

    def test_new_tenant_attach_pauses_for_hide_confirmation(self):
        # MIM-1953 follow-up: attaching a first tenant is asked about, not
        # decided silently - action_confirm must not close the dialog yet.
        request = create_legacy_request_without_place(self.env, space_caption="Lägenhet")
        self._onecore_returns([RES_LEASE], residence=RESIDENCE)
        wiz = self._wizard(request, "tenant")
        wiz.lookup_value = "P005468"
        with patch.object(type(wiz), "_get_core_api", return_value=self.fake_api):
            wiz.action_search()
            result = wiz.action_confirm()

        self.assertNotEqual(result, SOFT_RELOAD)
        self.assertEqual(wiz.state, "confirm_hide")
        reloaded = self.env["maintenance.request"].browse(request.id)
        reloaded.invalidate_recordset()
        # The attach itself already happened - only the hide decision is pending.
        self.assertTrue(reloaded.tenant_id)
        self.assertFalse(reloaded.hidden_from_my_pages)
        self.assertFalse(reloaded.recently_added_tenant)

    def test_confirm_hide_yes_hides_from_my_pages(self):
        request = create_legacy_request_without_place(self.env, space_caption="Lägenhet")
        self._onecore_returns([RES_LEASE], residence=RESIDENCE)
        wiz = self._wizard(request, "tenant")
        wiz.lookup_value = "P005468"
        with patch.object(type(wiz), "_get_core_api", return_value=self.fake_api):
            wiz.action_search()
            wiz.action_confirm()
            result = wiz.action_confirm_hide()

        self.assertEqual(result, SOFT_RELOAD)
        reloaded = self.env["maintenance.request"].browse(request.id)
        reloaded.invalidate_recordset()
        self.assertTrue(reloaded.hidden_from_my_pages)
        self.assertTrue(reloaded.recently_added_tenant)

    def test_confirm_no_hide_still_flags_new_customer_badge(self):
        # Declining to hide still marks the internal "new customer" badge -
        # that staff notification is orthogonal to Mina sidor visibility.
        request = create_legacy_request_without_place(self.env, space_caption="Lägenhet")
        self._onecore_returns([RES_LEASE], residence=RESIDENCE)
        wiz = self._wizard(request, "tenant")
        wiz.lookup_value = "P005468"
        with patch.object(type(wiz), "_get_core_api", return_value=self.fake_api):
            wiz.action_search()
            wiz.action_confirm()
            result = wiz.action_confirm_no_hide()

        self.assertEqual(result, SOFT_RELOAD)
        reloaded = self.env["maintenance.request"].browse(request.id)
        reloaded.invalidate_recordset()
        self.assertFalse(reloaded.hidden_from_my_pages)
        self.assertTrue(reloaded.recently_added_tenant)

    def test_re_attach_after_removal_answers_no_hide_correctly(self):
        # Regression: hide-from-Mina-sidor from an earlier attach cycle must
        # not linger and silently override a fresh "Nej" answer once the
        # tenant is removed and a new one attached.
        request = create_legacy_request_without_place(self.env, space_caption="Lägenhet")
        self._onecore_returns([RES_LEASE], residence=RESIDENCE)
        wiz1 = self._wizard(request, "tenant")
        wiz1.lookup_value = "P005468"
        with patch.object(type(wiz1), "_get_core_api", return_value=self.fake_api):
            wiz1.action_search()
            wiz1.action_confirm()
            wiz1.action_confirm_hide()
        self.assertTrue(request.hidden_from_my_pages)

        RecordManagementService(self.env).remove_tenant(request)
        self.assertFalse(request.tenant_id)

        self._onecore_returns([OTHER_RES_LEASE], residence=OTHER_RESIDENCE)
        wiz2 = self._wizard(request, "tenant")
        wiz2.lookup_value = "P000999"
        with patch.object(type(wiz2), "_get_core_api", return_value=self.fake_api):
            wiz2.action_search()
            wiz2.action_confirm()
            self.assertEqual(wiz2.state, "confirm_hide")
            wiz2.action_confirm_no_hide()

        reloaded = self.env["maintenance.request"].browse(request.id)
        reloaded.invalidate_recordset()
        self.assertTrue(reloaded.tenant_id)
        self.assertFalse(reloaded.hidden_from_my_pages)

    def test_tenant_lookup_on_tenantless_request_hides_from_my_pages(self):
        # MIM-1953: a request raised with no tenant (e.g. a supplier work order
        # on a vacant apartment) must not become visible on Mina sidor to
        # whoever moves in later, once the wizard attaches them and the user
        # confirms hiding it.
        request = create_legacy_request_without_place(self.env, space_caption="Lägenhet")
        self.assertFalse(request.hidden_from_my_pages)
        self._onecore_returns([RES_LEASE], residence=RESIDENCE)
        wiz = self._wizard(request, "tenant")
        wiz.lookup_value = "P005468"
        with patch.object(type(wiz), "_get_core_api", return_value=self.fake_api):
            wiz.action_search()
            wiz.action_confirm()
            wiz.action_confirm_hide()

        reloaded = self.env["maintenance.request"].browse(request.id)
        reloaded.invalidate_recordset()
        self.assertTrue(reloaded.tenant_id)
        self.assertTrue(reloaded.hidden_from_my_pages)
        self.assertTrue(reloaded.recently_added_tenant)

    def test_replacing_an_existing_tenant_does_not_reset_hidden_from_my_pages(self):
        # Correcting/replacing a tenant that was already on the request is not
        # "a new customer showed up" - only a genuine no-tenant -> tenant
        # transition should ask about / auto-hide the case.
        request = create_legacy_request_without_place(self.env, space_caption="Lägenhet")
        self._onecore_returns([RES_LEASE], residence=RESIDENCE)
        wiz1 = self._wizard(request, "tenant")
        wiz1.lookup_value = "P005468"
        with patch.object(type(wiz1), "_get_core_api", return_value=self.fake_api):
            wiz1.action_search()
            wiz1.action_confirm()
            wiz1.action_confirm_hide()
        self.assertTrue(request.hidden_from_my_pages)
        # A Mimer handler reviewed the case and decided it's fine to show after all.
        request.hidden_from_my_pages = False

        self._onecore_returns([OTHER_RES_LEASE], residence=OTHER_RESIDENCE)
        wiz2 = self._wizard(request, "tenant")
        wiz2.lookup_value = "P000999"
        with patch.object(type(wiz2), "_get_core_api", return_value=self.fake_api):
            wiz2.action_search()
            wiz2.action_confirm()

        reloaded = self.env["maintenance.request"].browse(request.id)
        reloaded.invalidate_recordset()
        self.assertEqual(reloaded.contact_code, "P000999")
        self.assertFalse(reloaded.hidden_from_my_pages)

    def test_vacant_object_over_contract_clears_stale_lease_tenant(self):
        # Regression: attaching a vacant object on top of an existing contract must
        # not leave the old lease + tenant dangling (they mismatch the new object).
        request = create_legacy_request_without_place(self.env, space_caption="Lägenhet")
        self._onecore_returns([RES_LEASE], residence=RESIDENCE)
        wiz1 = self._wizard(request, "rental_object")
        wiz1.lookup_value = "216-034-03-0101"
        with patch.object(type(wiz1), "_get_core_api", return_value=self.fake_api):
            wiz1.action_search()
            wiz1.action_confirm()
        old_lease_id = request.lease_id.id
        old_tenant_id = request.tenant_id.id
        self.assertTrue(old_lease_id)
        self.assertTrue(old_tenant_id)
        request.recently_added_tenant = True

        self._onecore_returns([], residence=RESIDENCE)
        wiz2 = self._wizard(request, "rental_object")
        wiz2.lookup_value = "216-034-03-0101"
        with patch.object(type(wiz2), "_get_core_api", return_value=self.fake_api):
            wiz2.action_search()
            self.assertFalse(wiz2.lease_option_id)
            wiz2.action_confirm()

        reloaded = self.env["maintenance.request"].browse(request.id)
        reloaded.invalidate_recordset()
        self.assertTrue(reloaded.rental_property_id)
        self.assertFalse(reloaded.lease_id)
        self.assertFalse(reloaded.tenant_id)
        self.assertFalse(reloaded.recently_added_tenant)
        self.assertTrue(reloaded.manually_vacated)
        self.assertFalse(self.env["maintenance.lease"].browse(old_lease_id).exists())
        self.assertFalse(self.env["maintenance.tenant"].browse(old_tenant_id).exists())

    def test_space_type_change_is_recorded_in_the_chatter(self):
        # Realigning the request from Lägenhet to Bilplats is exactly the kind of
        # change a handler needs to see afterwards. Change tracking is suppressed
        # during the attach, so the summary note has to carry it.
        request = create_legacy_request_without_place(self.env, space_caption="Lägenhet")
        self._onecore_returns([PARK_LEASE], parking=PARKING)
        wiz = self._wizard(request, "rental_object")
        wiz.lookup_value = "216-704-00-0034"
        with patch.object(type(wiz), "_get_core_api", return_value=self.fake_api):
            wiz.action_search()
            wiz.action_confirm()

        self.assertEqual(request.space_caption, "Bilplats")
        note = request.message_ids[0].body
        self.assertIn("Utrymme", note)
        self.assertIn("Lägenhet", note)
        self.assertIn("Bilplats", note)

    def test_blocked_unlink_does_not_roll_back_the_attach(self):
        # Deleting a replaced record can be blocked at the DB level (a foreign key
        # still referencing it). That aborts the transaction, so merely logging the
        # error is not enough: the rest of the confirm — reconciling the remaining
        # records and posting the chatter note — must still go through.
        request = create_legacy_request_without_place(self.env, space_caption="Lägenhet")
        self._onecore_returns([RES_LEASE], residence=RESIDENCE)
        wiz1 = self._wizard(request, "rental_object")
        wiz1.lookup_value = "216-034-03-0101"
        with patch.object(type(wiz1), "_get_core_api", return_value=self.fake_api):
            wiz1.action_search()
            wiz1.action_confirm()
        self.assertTrue(request.lease_id)

        def _blocked_unlink(*args, **kwargs):
            # Fails the way a foreign-key violation does: the statement errors and
            # leaves the transaction aborted.
            self.env.cr.execute("SELECT id FROM maintenance_lease WHERE id = 'x'")

        self._onecore_returns([], residence=RESIDENCE)
        wiz2 = self._wizard(request, "rental_object")
        wiz2.lookup_value = "216-034-03-0101"
        with patch.object(type(wiz2), "_get_core_api", return_value=self.fake_api):
            wiz2.action_search()
            with patch.object(
                type(self.env["maintenance.lease"]),
                "unlink",
                side_effect=_blocked_unlink,
            ):
                wiz2.action_confirm()

        reloaded = self.env["maintenance.request"].browse(request.id)
        reloaded.invalidate_recordset()
        self.assertTrue(reloaded.rental_property_id)
        self.assertFalse(reloaded.lease_id)
        self.assertFalse(reloaded.tenant_id)
        self.assertTrue(reloaded.manually_vacated)

    def test_vacant_object_is_not_refetched_by_cron(self):
        # Regression: a deliberately vacant object must not be picked up by the
        # missing-tenant cron (which would re-create the tenant/lease).
        request = create_legacy_request_without_place(self.env, space_caption="Lägenhet")
        self._onecore_returns([], residence=RESIDENCE)
        wiz = self._wizard(request, "rental_object")
        wiz.lookup_value = "216-034-03-0101"
        with patch.object(type(wiz), "_get_core_api", return_value=self.fake_api):
            wiz.action_search()
            wiz.action_confirm()

        reloaded = self.env["maintenance.request"].browse(request.id)
        reloaded.invalidate_recordset()
        self.env["ir.config_parameter"].sudo().set_param(
            "onecore_base_url", "https://core.test"
        )
        with patch("odoo.addons.onecore_api.core_api.CoreApi") as MockApi:
            OneCoreFlagSyncService(self.env).refetch_missing_tenants()

        MockApi.return_value.fetch_form_data.assert_not_called()
        self.assertFalse(reloaded.lease_id)
        self.assertFalse(reloaded.tenant_id)

    def test_cosigned_lease_attaches_searched_tenant(self):
        # Regression: searching the co-signer's kundnummer must attach that person,
        # not the lease's primary tenant.
        request = create_legacy_request_without_place(self.env, space_caption="Lägenhet")
        self._onecore_returns([CO_SIGNED_LEASE], residence=RESIDENCE)
        wiz = self._wizard(request, "tenant")
        wiz.lookup_value = "P009999"  # the co-signer, not the primary tenant
        with patch.object(type(wiz), "_get_core_api", return_value=self.fake_api):
            wiz.action_search()
            self.assertEqual(wiz.prev_tenant_contact, "P009999")
            wiz.action_confirm()

        reloaded = self.env["maintenance.request"].browse(request.id)
        reloaded.invalidate_recordset()
        self.assertEqual(reloaded.contact_code, "P009999")

    def test_contract_without_tenant_clears_previous_tenant(self):
        # Regression: switching to a contract that has no tenants must clear the old
        # tenant rather than leaving it attached.
        request = create_legacy_request_without_place(self.env, space_caption="Lägenhet")
        self._onecore_returns([RES_LEASE], residence=RESIDENCE)
        wiz1 = self._wizard(request, "rental_object")
        wiz1.lookup_value = "216-034-03-0101"
        with patch.object(type(wiz1), "_get_core_api", return_value=self.fake_api):
            wiz1.action_search()
            wiz1.action_confirm()
        old_tenant_id = request.tenant_id.id
        self.assertTrue(old_tenant_id)

        self._onecore_returns([TENANTLESS_LEASE], residence=OTHER_RESIDENCE)
        wiz2 = self._wizard(request, "rental_object")
        wiz2.lookup_value = "700-111-22-3333"
        with patch.object(type(wiz2), "_get_core_api", return_value=self.fake_api):
            wiz2.action_search()
            self.assertTrue(wiz2.lease_option_id)  # a contract IS attached...
            wiz2.action_confirm()

        reloaded = self.env["maintenance.request"].browse(request.id)
        reloaded.invalidate_recordset()
        self.assertTrue(reloaded.lease_id)
        self.assertFalse(reloaded.tenant_id)  # ...but no stale tenant
        self.assertFalse(
            self.env["maintenance.tenant"].browse(old_tenant_id).exists()
        )

    def test_kundnummer_shows_all_types_and_switching_realigns_space(self):
        request = create_legacy_request_without_place(self.env, space_caption="Lägenhet")
        self._onecore_returns(
            [RES_LEASE, PARK_LEASE], residence=RESIDENCE, parking=PARKING
        )

        # First attach the residence contract.
        wiz1 = self._wizard(request, "tenant")
        wiz1.lookup_value = "P005468"
        with patch.object(type(wiz1), "_get_core_api", return_value=self.fake_api):
            wiz1.action_search()
            leases = self._lease_options()
            self.assertEqual(len(leases), 2)  # both types offered
            wiz1.lease_option_id = leases.filtered(
                lambda l: l.rental_property_option_id
            ).id
            wiz1.action_confirm()
        first_object_id = request.rental_property_id.id
        self.assertTrue(first_object_id)
        self.assertEqual(request.space_caption, "Lägenhet")

        # Then switch to the parking contract → space realigns, old object cleared.
        wiz2 = self._wizard(request, "tenant")
        wiz2.lookup_value = "P005468"
        with patch.object(type(wiz2), "_get_core_api", return_value=self.fake_api):
            wiz2.action_search()
            wiz2.lease_option_id = self._lease_options().filtered(
                lambda l: l.parking_space_option_id
            ).id
            wiz2.action_confirm()

        reloaded = self.env["maintenance.request"].browse(request.id)
        reloaded.invalidate_recordset()
        self.assertEqual(reloaded.space_caption, "Bilplats")
        self.assertTrue(reloaded.parking_space_id)
        self.assertFalse(reloaded.rental_property_id)
        # The replaced residence record was deleted.
        self.assertFalse(
            self.env["maintenance.rental.property"].browse(first_object_id).exists()
        )

    def test_object_lookup_resolves_other_type_and_switches_space(self):
        # Request is a Bilplats, but the pasted objektnummer is a residence: it
        # should resolve as a residence and realign the request to Lägenhet.
        request = create_legacy_request_without_place(self.env, space_caption="Bilplats")
        self._onecore_returns([RES_LEASE], residence=RESIDENCE)
        wiz = self._wizard(request, "rental_object")
        wiz.lookup_value = "216-034-03-0101"
        with patch.object(type(wiz), "_get_core_api", return_value=self.fake_api):
            wiz.action_search()
            wiz.action_confirm()

        reloaded = self.env["maintenance.request"].browse(request.id)
        reloaded.invalidate_recordset()
        self.assertEqual(reloaded.space_caption, "Lägenhet")
        self.assertTrue(reloaded.rental_property_id)
        self.assertFalse(reloaded.parking_space_id)

    def test_replace_deletes_previous(self):
        request = create_legacy_request_without_place(self.env, space_caption="Lägenhet")
        self._onecore_returns([RES_LEASE], residence=RESIDENCE)
        wiz1 = self._wizard(request, "rental_object")
        wiz1.lookup_value = "216-034-03-0101"
        with patch.object(type(wiz1), "_get_core_api", return_value=self.fake_api):
            wiz1.action_search()
            wiz1.action_confirm()
        first_object_id = request.rental_property_id.id
        first_tenant_id = request.tenant_id.id

        self._onecore_returns([OTHER_RES_LEASE], residence=OTHER_RESIDENCE)
        wiz2 = self._wizard(request, "rental_object")
        wiz2.lookup_value = "700-111-22-3333"
        with patch.object(type(wiz2), "_get_core_api", return_value=self.fake_api):
            wiz2.action_search()
            wiz2.action_confirm()

        reloaded = self.env["maintenance.request"].browse(request.id)
        reloaded.invalidate_recordset()
        self.assertEqual(reloaded.contact_code, "P000999")
        self.assertFalse(
            self.env["maintenance.rental.property"].browse(first_object_id).exists()
        )
        self.assertFalse(
            self.env["maintenance.tenant"].browse(first_tenant_id).exists()
        )

    def test_not_found_raises(self):
        request = create_legacy_request_without_place(self.env, space_caption="Lägenhet")
        self.fake_api.fetch_leases_unfiltered.return_value = []
        self.fake_api.fetch_residence.return_value = None
        self.fake_api.fetch_parking_space.return_value = None
        self.fake_api.fetch_facility.return_value = None
        wiz = self._wizard(request, "rental_object")
        wiz.lookup_value = "000"
        with patch.object(type(wiz), "_get_core_api", return_value=self.fake_api):
            with self.assertRaises(UserError) as caught:
                wiz.action_search()
        self.assertIn("Inget hyresobjekt hittades", str(caught.exception))

    def test_failed_lookup_reports_outage_not_wrong_number(self):
        request = create_legacy_request_without_place(self.env, space_caption="Lägenhet")
        self.fake_api.fetch_leases_unfiltered.side_effect = ConnectionError("boom")
        wiz = self._wizard(request, "rental_object")
        wiz.lookup_value = "216-034-03-0101"
        with patch.object(type(wiz), "_get_core_api", return_value=self.fake_api):
            with self.assertRaises(UserError) as caught:
                wiz.action_search()
        self.assertIn("misslyckades", str(caught.exception))

    def test_attach_posts_one_summary_note(self):
        # The attach writes half a dozen fields; the user should get a single
        # chatter entry for it, not one per write.
        request = create_legacy_request_without_place(self.env, space_caption="Lägenhet")
        self._onecore_returns([RES_LEASE], residence=RESIDENCE)
        before = len(request.message_ids)
        wiz = self._wizard(request, "rental_object")
        wiz.lookup_value = "216-034-03-0101"
        with patch.object(type(wiz), "_get_core_api", return_value=self.fake_api):
            wiz.action_search()
            wiz.action_confirm()

        posted = request.message_ids[: len(request.message_ids) - before]
        self.assertEqual(len(posted), 1)
        body = posted.body
        self.assertIn("Hyresobjekt", body)
        self.assertIn("Hyresgäst", body)

    def test_attach_refreshes_the_district_snapshot(self):
        # Distrikt/kvartersvärdsområde are snapshotted from the attached object's
        # property, on create and on the option onchange. The wizard swaps that
        # object on an already-saved ärende, where neither runs — so without an
        # explicit refresh the snapshot keeps describing the previous object.
        request = create_legacy_request_without_place(self.env, space_caption="Lägenhet")
        request.sudo().write(
            {"cost_center_code": "GAMMAL", "cost_center_name": "Gammalt distrikt"}
        )
        self._onecore_returns([RES_LEASE], residence=RESIDENCE)
        wiz = self._wizard(request, "rental_object")
        wiz.lookup_value = "216-034-03-0101"
        area = {
            "kvv_area_code": "K1",
            "kvv_area_name": "Område 1",
            "cost_center_code": "NY",
            "cost_center_name": "Nytt distrikt",
        }
        with patch.object(type(wiz), "_get_core_api", return_value=self.fake_api):
            with patch.object(
                ManagementAreaService, "fetch_for_location", return_value=(True, area)
            ):
                wiz.action_search()
                wiz.action_confirm()

        reloaded = self.env["maintenance.request"].browse(request.id)
        reloaded.invalidate_recordset()
        self.assertEqual(reloaded.cost_center_code, "NY")
        self.assertEqual(reloaded.kvv_area_code, "K1")

    def test_attach_survives_a_failed_district_refresh(self):
        # The refresh is best-effort: OneCore being unreachable must not undo the
        # attach the user just confirmed.
        request = create_legacy_request_without_place(self.env, space_caption="Lägenhet")
        self._onecore_returns([RES_LEASE], residence=RESIDENCE)
        wiz = self._wizard(request, "rental_object")
        wiz.lookup_value = "216-034-03-0101"
        with patch.object(type(wiz), "_get_core_api", return_value=self.fake_api):
            with patch.object(
                ManagementAreaService,
                "fetch_for_location",
                side_effect=ConnectionError("boom"),
            ):
                wiz.action_search()
                wiz.action_confirm()

        reloaded = self.env["maintenance.request"].browse(request.id)
        reloaded.invalidate_recordset()
        self.assertTrue(reloaded.rental_property_id)
        self.assertTrue(reloaded.lease_id)

    def test_empty_value_raises(self):
        request = create_legacy_request_without_place(self.env, space_caption="Lägenhet")
        wiz = self._wizard(request, "tenant")
        wiz.lookup_value = "   "
        with self.assertRaises(UserError):
            wiz.action_search()

    def test_unsupported_contract_does_not_mark_the_request_vacated(self):
        # The object has a contract, just one of a type this wizard cannot map to
        # an object kind. It is attached on its own, but the ärende must NOT be
        # flagged manually tomställd: that flag is permanent and would suppress the
        # tenant refetch for an object that is in fact let.
        request = create_legacy_request_without_place(self.env, space_caption="Lägenhet")
        self._onecore_returns(
            [dict(RES_LEASE, type="Korttidskontrakt")], residence=RESIDENCE
        )
        wiz = self._wizard(request, "rental_object")
        wiz.lookup_value = "216-034-03-0101"
        with patch.object(type(wiz), "_get_core_api", return_value=self.fake_api):
            wiz.action_search()
            self.assertFalse(wiz.is_vacant)
            self.assertTrue(wiz.has_unsupported_contract)
            wiz.action_confirm()

        reloaded = self.env["maintenance.request"].browse(request.id)
        reloaded.invalidate_recordset()
        self.assertTrue(reloaded.rental_property_id)
        self.assertFalse(reloaded.manually_vacated)

    def test_option_belonging_to_another_user_is_refused(self):
        # The option models have no record rule, only a group-level ACL, so the id
        # posted from the dialog has to be checked against its owner.
        request = create_legacy_request_without_place(self.env, space_caption="Lägenhet")
        self._onecore_returns([RES_LEASE], residence=RESIDENCE)
        wiz = self._wizard(request, "rental_object")
        wiz.lookup_value = "216-034-03-0101"
        with patch.object(type(wiz), "_get_core_api", return_value=self.fake_api):
            wiz.action_search()
            wiz.lease_option_id.user_id = self.env.ref("base.public_user")
            with self.assertRaises(UserError):
                wiz.action_confirm()

    def test_auth_failure_reports_outage_not_wrong_number(self):
        # CoreApi authenticates in its constructor, so on a cold token cache an
        # outage hits before the lookup starts — and must still read as an outage.
        request = create_legacy_request_without_place(self.env, space_caption="Lägenhet")
        wiz = self._wizard(request, "rental_object")
        wiz.lookup_value = "216-034-03-0101"
        with patch.object(
            type(request), "get_core_api", side_effect=ConnectionError("boom")
        ):
            with self.assertRaises(UserError) as caught:
                wiz.action_search()
        self.assertIn("misslyckades", str(caught.exception))

    def test_empty_request_on_non_rental_space_attaches_and_switches_space(self):
        # MIM-2056: an ärende with neither object nor tenant, raised on a space
        # that carries no rentalId, can be filled in from the wizard — the attach
        # realigns Utrymme to the object's type.
        for space in ("Övrigt", "Tvättstuga"):
            with self.subTest(space=space):
                request = create_legacy_request_without_place(self.env, space_caption=space)
                self._onecore_returns([RES_LEASE], residence=RESIDENCE)
                wiz = self._wizard(request, "rental_object")
                wiz.lookup_value = "216-034-03-0101"
                with patch.object(
                    type(wiz), "_get_core_api", return_value=self.fake_api
                ):
                    wiz.action_search()
                    wiz.action_confirm()
                    wiz.action_confirm_no_hide()

                reloaded = self.env["maintenance.request"].browse(request.id)
                reloaded.invalidate_recordset()
                self.assertEqual(reloaded.space_caption, "Lägenhet")
                self.assertTrue(reloaded.rental_property_id)
                self.assertEqual(reloaded.contact_code, "P005468")

    def test_preview_announces_the_space_change(self):
        # The attach realigns Utrymme to the object's type, so the preview says
        # so before the user confirms — on both entry points.
        for kind, value in (
            ("rental_object", "216-034-03-0101"),
            ("tenant", "P005468"),
        ):
            with self.subTest(kind=kind):
                request = create_maintenance_request(self.env, space_caption="Övrigt")
                self._onecore_returns([RES_LEASE], residence=RESIDENCE)
                wiz = self._wizard(request, kind)
                wiz.lookup_value = value
                self.assertFalse(wiz.space_change)  # nothing to say before Sök
                with patch.object(
                    type(wiz), "_get_core_api", return_value=self.fake_api
                ):
                    wiz.action_search()

                self.assertEqual(
                    wiz.space_change, "Utrymme ändras från Övrigt till Lägenhet"
                )

    def test_preview_is_silent_when_the_space_stays(self):
        request = create_legacy_request_without_place(self.env, space_caption="Lägenhet")
        self._onecore_returns([RES_LEASE], residence=RESIDENCE)
        wiz = self._wizard(request, "rental_object")
        wiz.lookup_value = "216-034-03-0101"
        with patch.object(type(wiz), "_get_core_api", return_value=self.fake_api):
            wiz.action_search()

        self.assertFalse(wiz.space_change)

    def test_preview_space_change_follows_the_chosen_contract(self):
        request = create_legacy_request_without_place(self.env, space_caption="Lägenhet")
        self._onecore_returns(
            [RES_LEASE, PARK_LEASE], residence=RESIDENCE, parking=PARKING
        )
        wiz = self._wizard(request, "tenant")
        wiz.lookup_value = "P005468"
        with patch.object(type(wiz), "_get_core_api", return_value=self.fake_api):
            wiz.action_search()
        leases = self._lease_options()

        # Through Form, so the switch goes through onchange like in the dialog.
        with Form(wiz) as form:
            form.lease_option_id = leases.filtered(lambda l: l.parking_space_option_id)
            self.assertEqual(
                form.space_change, "Utrymme ändras från Lägenhet till Bilplats"
            )
            form.lease_option_id = leases.filtered(
                lambda l: l.rental_property_option_id
            )
            self.assertFalse(form.space_change)

    def test_preview_announces_the_space_change_for_a_vacant_object(self):
        request = create_legacy_request_without_place(self.env, space_caption="Tvättstuga")
        self._onecore_returns([], residence=RESIDENCE)
        wiz = self._wizard(request, "rental_object")
        wiz.lookup_value = "216-034-03-0101"
        with patch.object(type(wiz), "_get_core_api", return_value=self.fake_api):
            wiz.action_search()

        self.assertTrue(wiz.is_vacant)
        self.assertEqual(
            wiz.space_change, "Utrymme ändras från Tvättstuga till Lägenhet"
        )

    def test_preview_announces_the_space_change_for_a_facility_contract(self):
        request = create_maintenance_request(self.env, space_caption="Övrigt")
        self._onecore_returns([FACILITY_LEASE], facility=FACILITY)
        wiz = self._wizard(request, "tenant")
        wiz.lookup_value = "P005468"
        with patch.object(type(wiz), "_get_core_api", return_value=self.fake_api):
            wiz.action_search()
            self.assertEqual(wiz.space_change, "Utrymme ändras från Övrigt till Lokal")
            self._confirm_and_check_preview(wiz)

        self.assertTrue(request.facility_id)

    def test_preview_announces_the_space_change_for_an_unsupported_contract(self):
        # Attached on its own like the vacant case, through the same object route.
        request = create_maintenance_request(self.env, space_caption="Övrigt")
        self._onecore_returns(
            [dict(RES_LEASE, type="Korttidskontrakt")], residence=RESIDENCE
        )
        wiz = self._wizard(request, "rental_object")
        wiz.lookup_value = "216-034-03-0101"
        with patch.object(type(wiz), "_get_core_api", return_value=self.fake_api):
            wiz.action_search()
            self.assertTrue(wiz.has_unsupported_contract)
            self.assertEqual(
                wiz.space_change, "Utrymme ändras från Övrigt till Lägenhet"
            )
            self._confirm_and_check_preview(wiz)

    def test_attach_writes_the_space_the_preview_announced(self):
        # Round trip: whatever the preview says, the attach must do — including
        # saying nothing when Utrymme stays.
        both = [RES_LEASE, PARK_LEASE]
        # (space, entry point, value, leases, object of the contract to switch to)
        cases = [
            ("Övrigt", "rental_object", "216-034-03-0101", [RES_LEASE], None),
            ("Lägenhet", "rental_object", "216-034-03-0101", [RES_LEASE], None),
            ("Tvättstuga", "rental_object", "216-034-03-0101", [], None),
            ("Lägenhet", "tenant", "P005468", both, "parking_space_option_id"),
            ("Bilplats", "tenant", "P005468", both, "rental_property_option_id"),
        ]
        for space, kind, value, leases, pick in cases:
            with self.subTest(space=space, kind=kind, pick=pick):
                request = create_legacy_request_without_place(self.env, space_caption=space)
                self._onecore_returns(leases, residence=RESIDENCE, parking=PARKING)
                wiz = self._wizard(request, kind)
                wiz.lookup_value = value
                with patch.object(
                    type(wiz), "_get_core_api", return_value=self.fake_api
                ):
                    wiz.action_search()
                    if pick:
                        with Form(wiz) as form:
                            form.lease_option_id = self._lease_options().filtered(
                                lambda l: l[pick]
                            )
                    self._confirm_and_check_preview(wiz)

    def _confirm_and_check_preview(self, wiz):
        """Confirm, then assert the ärende got the Utrymme the preview announced
        (or kept its own when the preview said nothing)."""
        request = wiz.maintenance_request_id
        before = request.space_caption
        announced = wiz.space_change
        wiz.action_confirm()
        request.invalidate_recordset()
        expected = announced.rsplit(" till ", 1)[1] if announced else before
        self.assertEqual(request.space_caption, expected)

    def _pens_visible(self, request, user):
        """Evaluate each add pen's own ``invisible`` expression against ``request``
        as seen by ``user``.

        Uses the view's own arch, not get_view(): the rendered one drops nodes by
        the user's groups, and the pens are group-gated. ``user`` matters because
        the expression reads ``user_is_external_contractor``, and the test
        superuser is in that group.
        """
        request = request.with_user(user)
        from lxml import etree

        from odoo import models
        from odoo.tools.safe_eval import safe_eval
        from odoo.tools.view_validation import get_expression_field_names

        view = self.env.ref(
            "onecore_maintenance_extension.hr_equipment_request_view_form_extension"
        )
        tree = etree.fromstring(view.arch_db.encode())
        visible = {}
        for name in ("open_backfill_rental_object_wizard", "open_backfill_tenant_wizard"):
            [button] = tree.xpath(f"//button[@name='{name}']")
            expression = button.get("invisible")
            values = {}
            for field in get_expression_field_names(expression):
                value = request[field]
                # The web client sees a many2one as its id.
                values[field] = value.id if isinstance(value, models.BaseModel) else value
            visible[name] = not safe_eval(expression, values)
        return visible

    def test_add_pens_offered_on_non_rental_space_only_when_request_is_empty(self):
        # MIM-2056: an ärende may lack a customer but should have a location. An
        # ärende with neither (od-29) needs the pens to be repairable. One that
        # has either must not get them on a non-rental space: the attach would
        # re-type it to Lägenhet/Bilplats/Lokal and hide its location.
        def with_building(request):
            request.write({"building_id": create_building(self.env, request.id).id})

        def with_property(request):
            request.write({"property_id": create_property(self.env, request.id).id})

        def with_maintenance_unit(request):
            request.write(
                {"maintenance_unit_id": create_maintenance_unit(self.env, request.id).id}
            )

        def with_rental_property_and_tenant(request):
            # What RentalPropertyHandler leaves on a Tvättstuga/Miljöbod ärende
            # created from a pnr/kundnummer search.
            request.write(
                {
                    "rental_property_id": create_rental_property(self.env, request.id).id,
                    "tenant_id": create_tenant(self.env, request.id).id,
                }
            )

        def with_rental_property(request):
            request.write(
                {"rental_property_id": create_rental_property(self.env, request.id).id}
            )

        # (space, entry point, value, leases, object type of the contract to pick)
        cases = [
            ("Övrigt", None, True),
            ("Tvättstuga", None, True),
            ("Övrigt", with_building, False),
            ("Tvättstuga", with_property, False),
            ("Tvättstuga", with_maintenance_unit, False),
            ("Tvättstuga", with_rental_property_and_tenant, False),
            # Unchanged from MIM-1841: always offered on the rentalId spaces.
            ("Lägenhet", None, True),
            ("Lägenhet", with_rental_property, True),
        ]
        manager = create_internal_user(self.env)
        for space, link, expected in cases:
            label = link.__name__ if link else "empty"
            with self.subTest(space=space, request=label):
                request = create_legacy_request_without_place(self.env, space_caption=space)
                if link:
                    link(request)
                self.assertEqual(
                    self._pens_visible(request, manager),
                    {
                        "open_backfill_rental_object_wizard": expected,
                        "open_backfill_tenant_wizard": expected,
                    },
                )

        with self.subTest("an external contractor never gets the pens"):
            contractor = create_external_contractor_user(self.env)
            team = create_maintenance_team(self.env, member_ids=[(4, contractor.id)])
            request = create_maintenance_request(
                self.env, space_caption="Övrigt", maintenance_team_id=team.id
            )
            self.assertEqual(
                self._pens_visible(request, contractor),
                {
                    "open_backfill_rental_object_wizard": False,
                    "open_backfill_tenant_wizard": False,
                },
            )
