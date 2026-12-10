from unittest.mock import patch

from odoo.tests.common import TransactionCase
from odoo.tests import tagged
from odoo.exceptions import AccessError

from ...models.services.record_management_service import RecordManagementService
from ..utils.test_utils import (
    create_maintenance_request,
    create_legacy_request_without_place,
    create_building,
    create_rental_property,
    create_parking_space,
    create_facility,
    create_lease,
    create_tenant,
    create_external_contractor_user,
    create_internal_user,
)

SOFT_RELOAD = {"type": "ir.actions.client", "tag": "soft_reload"}


@tagged("onecore")
class TestRemoveUnlinkRecord(TransactionCase):
    """The shared best-effort delete both removal paths lean on."""

    def _rental_property(self):
        request = create_legacy_request_without_place(self.env, space_caption="Lägenhet")
        return create_rental_property(self.env, maintenance_request_id=request.id)

    def test_unlink_record_deletes_permanent_record(self):
        rp = self._rental_property()
        rp_id = rp.id
        RecordManagementService(self.env).unlink_record(rp)
        self.assertFalse(self.env["maintenance.rental.property"].browse(rp_id).exists())

    def test_unlink_record_best_effort_on_blocked_delete(self):
        rp = self._rental_property()
        rp_id = rp.id
        with patch.object(type(rp), "unlink", side_effect=Exception("blocked")):
            # Must not raise.
            RecordManagementService(self.env).unlink_record(rp)
        self.assertTrue(self.env["maintenance.rental.property"].browse(rp_id).exists())

    def test_unlink_record_keeps_transaction_usable_after_blocked_delete(self):
        """A blocked delete is a foreign-key violation, which aborts the whole
        transaction. The savepoint inside unlink_record is what lets the caller
        carry on afterwards — without it the caller's remaining work (further
        unlinks, the chatter note) dies on InFailedSqlTransaction and the change
        the user just confirmed is rolled back."""
        rp = self._rental_property()

        def abort_transaction(*args, **kwargs):
            # Any failing statement puts the transaction in the aborted state a
            # real FK violation would.
            self.env.cr.execute("SELECT 1 / 0")

        with patch.object(type(rp), "unlink", side_effect=abort_transaction):
            RecordManagementService(self.env).unlink_record(rp)

        # The caller must still be able to touch the database.
        follow_up = self._rental_property()
        self.assertTrue(follow_up.exists())

    def test_unlink_record_noop_on_empty(self):
        empty = self.env["maintenance.rental.property"].browse(False)
        RecordManagementService(self.env).unlink_record(empty)  # must not raise

    def _two_requests_sharing_a_rental_property(self):
        """Two ärenden on one rental property, each with its own building."""
        first = create_legacy_request_without_place(self.env, space_caption="Lägenhet")
        second = create_legacy_request_without_place(self.env, space_caption="Lägenhet")
        rp = create_rental_property(self.env, maintenance_request_id=first.id)
        for request in (first, second):
            building = create_building(self.env, maintenance_request_id=request.id)
            request.write({"rental_property_id": rp.id, "building_id": building.id})
        return first, second, rp

    def test_rental_property_another_request_links_is_kept(self):
        first, second, rp = self._two_requests_sharing_a_rental_property()

        RecordManagementService(self.env).remove_rental_object(first)

        self.assertFalse(first.rental_property_id)
        self.assertTrue(rp.exists())
        self.assertEqual(second.rental_property_id, rp)

    def test_lease_and_tenant_another_request_links_are_kept(self):
        first = create_legacy_request_without_place(self.env, space_caption="Lägenhet")
        second = create_legacy_request_without_place(self.env, space_caption="Lägenhet")
        lease = create_lease(self.env, maintenance_request_id=first.id)
        tenant = create_tenant(self.env, maintenance_request_id=first.id)
        (first | second).write({"lease_id": lease.id, "tenant_id": tenant.id})

        RecordManagementService(self.env).remove_tenant(first)

        self.assertFalse(first.lease_id)
        self.assertFalse(first.tenant_id)
        self.assertTrue(lease.exists())
        self.assertTrue(tenant.exists())
        self.assertEqual(second.lease_id, lease)
        self.assertEqual(second.tenant_id, tenant)

    def test_record_an_archived_request_links_is_kept(self):
        first, second, rp = self._two_requests_sharing_a_rental_property()
        second.write({"archive": True})

        RecordManagementService(self.env).remove_rental_object(first)

        self.assertTrue(rp.exists())
        self.assertEqual(second.rental_property_id, rp)


@tagged("onecore")
class TestRemoveRentalObject(TransactionCase):
    """MIM-1840: the Objektsinformation trashcan. Object-only — the contract and
    tenant are deliberately left alone."""

    def setUp(self):
        super().setUp()
        self.service = RecordManagementService(self.env)

    def _request_with_tenant(self, **kwargs):
        request = create_legacy_request_without_place(self.env, **kwargs)
        lease = create_lease(self.env, maintenance_request_id=request.id)
        tenant = create_tenant(self.env, maintenance_request_id=request.id)
        request.write({"lease_id": lease.id, "tenant_id": tenant.id})
        return request

    def _add_building(self, request):
        """A second place, so the rental object is not the ärende's last one."""
        building = create_building(self.env, maintenance_request_id=request.id)
        request.write({"building_id": building.id})
        return building

    def test_removes_rental_property_and_unlinks_it(self):
        request = self._request_with_tenant(space_caption="Lägenhet")
        self._add_building(request)
        rp = create_rental_property(self.env, maintenance_request_id=request.id)
        request.write({"rental_property_id": rp.id})
        rp_id = rp.id

        self.service.remove_rental_object(request)

        self.assertFalse(request.rental_property_id)
        self.assertFalse(self.env["maintenance.rental.property"].browse(rp_id).exists())

    def test_removes_parking_space(self):
        request = self._request_with_tenant(space_caption="Bilplats")
        self._add_building(request)
        ps = create_parking_space(self.env, maintenance_request_id=request.id)
        request.write({"parking_space_id": ps.id})
        ps_id = ps.id

        self.service.remove_rental_object(request)

        self.assertFalse(request.parking_space_id)
        self.assertFalse(self.env["maintenance.parking.space"].browse(ps_id).exists())

    def test_removes_facility(self):
        request = self._request_with_tenant(space_caption="Lokal")
        self._add_building(request)
        facility = create_facility(self.env, maintenance_request_id=request.id)
        request.write({"facility_id": facility.id})
        facility_id = facility.id

        self.service.remove_rental_object(request)

        self.assertFalse(request.facility_id)
        self.assertFalse(self.env["maintenance.facility"].browse(facility_id).exists())

    def test_leaves_lease_and_tenant_untouched(self):
        """Explicit product decision: the object trash is object-only, even though
        that leaves a contract/tenant with no object."""
        request = self._request_with_tenant(space_caption="Lägenhet")
        self._add_building(request)
        rp = create_rental_property(self.env, maintenance_request_id=request.id)
        request.write({"rental_property_id": rp.id})
        lease_id, tenant_id = request.lease_id.id, request.tenant_id.id

        self.service.remove_rental_object(request)

        self.assertEqual(request.lease_id.id, lease_id)
        self.assertEqual(request.tenant_id.id, tenant_id)
        self.assertTrue(self.env["maintenance.lease"].browse(lease_id).exists())
        self.assertTrue(self.env["maintenance.tenant"].browse(tenant_id).exists())

    def test_clears_field_even_when_unlink_is_blocked(self):
        request = self._request_with_tenant(space_caption="Lägenhet")
        self._add_building(request)
        rp = create_rental_property(self.env, maintenance_request_id=request.id)
        request.write({"rental_property_id": rp.id})

        with patch.object(type(rp), "unlink", side_effect=Exception("blocked")):
            self.service.remove_rental_object(request)

        self.assertFalse(request.rental_property_id)

    def test_noop_when_no_object_attached(self):
        request = self._request_with_tenant(space_caption="Lägenhet")
        self.service.remove_rental_object(request)  # must not raise
        self.assertFalse(request.rental_property_id)


@tagged("onecore")
class TestRemoveTenant(TransactionCase):
    """MIM-1840: the Hyresgäst trashcan. Tenant and contract are one unit — the
    section header sits above both, so its trash vacates the whole section."""

    def setUp(self):
        super().setUp()
        self.service = RecordManagementService(self.env)

    def _request_with_everything(self):
        request = create_legacy_request_without_place(self.env, space_caption="Lägenhet")
        rp = create_rental_property(self.env, maintenance_request_id=request.id)
        lease = create_lease(self.env, maintenance_request_id=request.id)
        tenant = create_tenant(self.env, maintenance_request_id=request.id)
        request.write(
            {
                "rental_property_id": rp.id,
                "lease_id": lease.id,
                "tenant_id": tenant.id,
            }
        )
        return request

    def test_clears_and_unlinks_both_tenant_and_lease(self):
        request = self._request_with_everything()
        lease_id, tenant_id = request.lease_id.id, request.tenant_id.id

        self.service.remove_tenant(request)

        self.assertFalse(request.lease_id)
        self.assertFalse(request.tenant_id)
        self.assertFalse(self.env["maintenance.lease"].browse(lease_id).exists())
        self.assertFalse(self.env["maintenance.tenant"].browse(tenant_id).exists())

    def test_marks_request_manually_vacated(self):
        request = self._request_with_everything()
        self.service.remove_tenant(request)
        self.assertTrue(request.manually_vacated)

    def test_leaves_rental_object_untouched(self):
        request = self._request_with_everything()
        rp_id = request.rental_property_id.id

        self.service.remove_tenant(request)

        self.assertEqual(request.rental_property_id.id, rp_id)
        self.assertTrue(self.env["maintenance.rental.property"].browse(rp_id).exists())

    def test_vacated_request_is_not_auto_refetched(self):
        """manually_vacated is what stops the empty-tenant auto-refetch from
        silently re-populating the tenant we just removed."""
        request = self._request_with_everything()
        self.service.remove_tenant(request)

        with patch("odoo.addons.onecore_api.core_api.CoreApi") as MockApi:
            attached = self.service.refetch_missing_tenant(request)

        self.assertIs(attached, False)
        MockApi.return_value.fetch_form_data.assert_not_called()

    def test_clears_the_new_tenant_flag(self):
        request = self._request_with_everything()
        request.write({"recently_added_tenant": True})

        self.service.remove_tenant(request)

        self.assertFalse(request.recently_added_tenant)

    def test_clears_fields_even_when_unlink_is_blocked(self):
        request = self._request_with_everything()
        lease = request.lease_id

        with patch.object(type(lease), "unlink", side_effect=Exception("blocked")):
            self.service.remove_tenant(request)

        self.assertFalse(request.lease_id)
        self.assertFalse(request.tenant_id)

    def test_noop_when_nothing_attached(self):
        request = create_legacy_request_without_place(self.env, space_caption="Lägenhet")
        self.service.remove_tenant(request)  # must not raise
        self.assertFalse(request.tenant_id)


@tagged("onecore")
class TestRemoveActionPermissions(TransactionCase):
    """A button's groups/invisible only hides the control — a crafted RPC still
    reaches the method, and the method unlinks. So the guard is server-side."""

    def _request(self):
        request = create_legacy_request_without_place(self.env, space_caption="Lägenhet")
        rp = create_rental_property(self.env, maintenance_request_id=request.id)
        lease = create_lease(self.env, maintenance_request_id=request.id)
        tenant = create_tenant(self.env, maintenance_request_id=request.id)
        request.write(
            {
                "rental_property_id": rp.id,
                "lease_id": lease.id,
                "tenant_id": tenant.id,
            }
        )
        return request

    def test_manager_may_remove_rental_object(self):
        request = self._request()
        building = create_building(self.env, maintenance_request_id=request.id)
        request.write({"building_id": building.id})
        manager = create_internal_user(self.env)

        action = request.with_user(manager).action_remove_rental_object()

        self.assertEqual(action, SOFT_RELOAD)
        self.assertFalse(request.rental_property_id)

    def test_manager_may_remove_tenant(self):
        request = self._request()
        manager = create_internal_user(self.env)

        action = request.with_user(manager).action_remove_tenant()

        self.assertEqual(action, SOFT_RELOAD)
        self.assertFalse(request.tenant_id)
        self.assertFalse(request.lease_id)

    def test_external_contractor_may_not_remove_rental_object(self):
        request = self._request()
        contractor = create_external_contractor_user(self.env)

        with self.assertRaises(AccessError):
            request.with_user(contractor).action_remove_rental_object()

        self.assertTrue(request.rental_property_id)

    def test_external_contractor_may_not_remove_tenant(self):
        request = self._request()
        contractor = create_external_contractor_user(self.env)

        with self.assertRaises(AccessError):
            request.with_user(contractor).action_remove_tenant()

        self.assertTrue(request.tenant_id)
        self.assertTrue(request.lease_id)

    def test_non_manager_may_not_remove_rental_object(self):
        request = self._request()
        plain = create_internal_user(self.env)
        plain.group_ids = [(3, self.env.ref("maintenance.group_equipment_manager").id)]

        with self.assertRaises(AccessError):
            request.with_user(plain).action_remove_rental_object()

        self.assertTrue(request.rental_property_id)


@tagged("onecore")
class TestRemoveIsLogged(TransactionCase):
    """MIM-1840 requires the removals to show up in the ärende's log.

    Nothing here posts a note explicitly — the removals go through a plain
    ``write``, so the existing FieldChangeTracker picks them up. These tests lock
    that in: passing ``skip_change_tracking`` (as the backfill wizard does) would
    silently drop the audit trail for a destructive action.

    The request has to be re-browsed before acting on it: ``create`` returns a
    recordset carrying ``creating_records=True`` (maintenance.py, so that the
    field-by-field notes are suppressed while a request is being built), and that
    context sticks to the recordset. Writing through it would skip tracking and
    make these tests pass vacuously. The form loads the record fresh over RPC, so
    re-browsing is what actually matches the UI.
    """

    def _request_and_user(self):
        request = create_legacy_request_without_place(self.env, space_caption="Lägenhet")
        rp = create_rental_property(self.env, maintenance_request_id=request.id)
        lease = create_lease(self.env, maintenance_request_id=request.id)
        tenant = create_tenant(self.env, maintenance_request_id=request.id)
        request.write(
            {
                "rental_property_id": rp.id,
                "lease_id": lease.id,
                "tenant_id": tenant.id,
            }
        )
        fresh = self.env["maintenance.request"].browse(request.id)
        return fresh, create_internal_user(self.env)

    def _message_ids(self, request):
        """Read the chatter straight from mail.message.

        The note is posted in the acting user's environment, so ``request``'s own
        ``message_ids`` cache here is stale — searching sidesteps that.
        """
        return self.env["mail.message"].search(
            [("model", "=", "maintenance.request"), ("res_id", "=", request.id)]
        )

    def _bodies_after(self, request, before_ids):
        new_messages = self._message_ids(request).filtered(
            lambda m: m.id not in before_ids
        )
        return " ".join(new_messages.mapped("body"))

    def test_removing_rental_object_is_logged(self):
        request, manager = self._request_and_user()
        building = create_building(self.env, maintenance_request_id=request.id)
        request.write({"building_id": building.id})
        before = set(self._message_ids(request).ids)

        request.with_user(manager).action_remove_rental_object()

        self.assertIn("Hyresobjekt", self._bodies_after(request, before))

    def test_removing_tenant_logs_tenant_lease_and_vacated_flag(self):
        request, manager = self._request_and_user()
        before = set(self._message_ids(request).ids)

        request.with_user(manager).action_remove_tenant()

        body = self._bodies_after(request, before)
        self.assertIn("Hyresgäst", body)
        self.assertIn("Lease", body)
        self.assertIn("Manuellt tomställd", body)
