"""Tests for OneCoreFlagSyncService (MIM-1959) — the batch refresh of the two
OneCore safety flags behind the kanban badges.

OneCore is always mocked (patch CoreApi); ``onecore_base_url`` is only set in
tests that expect a call, because the service refuses to construct the client
without it.
"""

import time
from datetime import datetime, timedelta
from unittest.mock import patch

import requests

from odoo import fields
from odoo.addons.onecore_api import core_api
from odoo.tests import tagged
from odoo.tests.common import TransactionCase

from ...utils.test_utils import (
    create_facility,
    create_facility_option,
    create_internal_user,
    create_lease_option,
    create_maintenance_request,
    create_legacy_request_without_place,
    create_parking_space,
    create_parking_space_option,
    create_rental_property,
    create_tenant,
)
from ....models.services import onecore_flag_sync_service as sync_module
from ....models.services.onecore_flag_sync_service import OneCoreFlagSyncService
from .test_record_management_service import _lease_payload, _tenant_payload

CORE_API_PATH = "odoo.addons.onecore_api.core_api.CoreApi"

BLOCKED_RENTAL_ID = "705-022-04-0201"
FREE_RENTAL_ID = "705-022-04-0202"


class FlagSyncTestMixin:
    def setUp(self):
        super().setUp()
        sync_module._pest_set_cache.clear()
        self.service = OneCoreFlagSyncService(self.env)
        # A test may not commit; the lease status sync commits per chunk.
        self.commit_progress = self.startPatcher(
            patch.object(
                type(self.env["ir.cron"]), "_commit_progress", return_value=float("inf")
            )
        )

    def _configure_onecore(self):
        self.env["ir.config_parameter"].sudo().set_param(
            "onecore_base_url", "https://core.test"
        )

    def _apartment_request(self, rental_id=BLOCKED_RENTAL_ID, **kwargs):
        rental_property = create_rental_property(self.env, rental_property_id=rental_id)
        request = create_maintenance_request(
            self.env,
            space_caption="Lägenhet",
            rental_property_id=rental_property.id,
            **kwargs,
        )
        return self.env["maintenance.request"].browse(request.id)

    def _close_request(self, request):
        """Move to the done stage as an internal user: env.user in these tests
        is the superuser, which onecore_maintenance_extension.group_external_contractor
        happens to carry (see security/maintenance.xml), so a plain write()
        here would trip the "external contractor" stage-transition guard."""
        internal_user = create_internal_user(self.env)
        request.with_user(internal_user).write(
            {"stage_id": self.env.ref("maintenance.stage_6").id}
        )

    def _mock_api(self, MockApi, blocked=None, captions=None):
        MockApi.return_value.fetch_block_reason_captions.return_value = (
            captions if captions is not None else ["SKADEDJUR", "RENOVERING"]
        )
        MockApi.return_value.fetch_pest_blocked_rental_ids.return_value = (
            blocked if blocked is not None else []
        )
        return MockApi.return_value

    def _request_with_lease(
        self, lease_ref="216-034-03-0101/01", lease_status=0, last_debit_date=False, **kwargs
    ):
        lease_option = create_lease_option(
            self.env,
            name=lease_ref,
            lease_id=lease_ref,
            lease_status=lease_status,
            last_debit_date=last_debit_date,
        )
        return self._apartment_request(
            rental_id=FREE_RENTAL_ID, lease_option_id=lease_option.id, **kwargs
        )


@tagged("onecore")
class TestRentalIdResolution(FlagSyncTestMixin, TransactionCase):
    def test_rental_id_from_rental_property(self):
        request = self._apartment_request(rental_id=BLOCKED_RENTAL_ID)
        self.assertEqual(self.service.get_rental_id(request), BLOCKED_RENTAL_ID)

    def test_rental_id_from_parking_space(self):
        request = create_legacy_request_without_place(self.env, space_caption="Bilplats")
        parking = create_parking_space(
            self.env,
            maintenance_request_id=request.id,
            rental_property_id="303-001-01-0001",
        )
        request.parking_space_id = parking.id
        self.assertEqual(self.service.get_rental_id(request), "303-001-01-0001")

    def test_rental_id_from_facility(self):
        request = create_legacy_request_without_place(self.env, space_caption="Lokal")
        facility = create_facility(
            self.env,
            maintenance_request_id=request.id,
            rental_property_id="404-001-01-0001",
        )
        request.facility_id = facility.id
        self.assertEqual(self.service.get_rental_id(request), "404-001-01-0001")

    def test_no_rental_object_resolves_to_false(self):
        request = create_legacy_request_without_place(self.env, space_caption="Tvättstuga")
        self.assertFalse(self.service.get_rental_id(request))


@tagged("onecore")
class TestSyncPestControl(FlagSyncTestMixin, TransactionCase):
    def test_blocked_rental_id_sets_the_flag(self):
        request = self._apartment_request(rental_id=BLOCKED_RENTAL_ID)
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi:
            self._mock_api(MockApi, blocked=[BLOCKED_RENTAL_ID])
            self.service.sync_pest_control()

        self.assertTrue(request.requires_pest_control)

    def test_lifted_block_clears_the_flag(self):
        request = self._apartment_request(rental_id=BLOCKED_RENTAL_ID)
        request.sudo().write({"requires_pest_control": True})
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi:
            self._mock_api(MockApi, blocked=[])
            self.service.sync_pest_control()

        self.assertFalse(request.requires_pest_control)

    def test_unrelated_rental_id_is_untouched(self):
        request = self._apartment_request(rental_id=FREE_RENTAL_ID)
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi:
            self._mock_api(MockApi, blocked=[BLOCKED_RENTAL_ID])
            self.service.sync_pest_control()

        self.assertFalse(request.requires_pest_control)

    def test_parking_space_request_gets_the_flag(self):
        """Regression: the old compute only ever called fetch_residence, so
        parking and facility cases silently resolved to False."""
        request = create_legacy_request_without_place(self.env, space_caption="Bilplats")
        parking = create_parking_space(
            self.env,
            maintenance_request_id=request.id,
            rental_property_id="303-001-01-0001",
        )
        request.parking_space_id = parking.id
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi:
            self._mock_api(MockApi, blocked=["303-001-01-0001"])
            self.service.sync_pest_control()

        self.assertTrue(request.requires_pest_control)

    def test_request_without_a_rental_object_is_cleared(self):
        """A property- or building-level case has nothing to block. If it holds
        a stale True it must be cleared, not merely skipped."""
        request = create_legacy_request_without_place(self.env, space_caption="Tvättstuga")
        request.sudo().write({"requires_pest_control": True})
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi:
            self._mock_api(MockApi, blocked=[BLOCKED_RENTAL_ID])
            self.service.sync_pest_control()

        self.assertFalse(request.requires_pest_control)

    def test_fetch_failure_writes_nothing(self):
        request = self._apartment_request(rental_id=BLOCKED_RENTAL_ID)
        request.sudo().write({"requires_pest_control": True})
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi:
            MockApi.return_value.fetch_block_reason_captions.return_value = [
                "SKADEDJUR"
            ]
            MockApi.return_value.fetch_pest_blocked_rental_ids.side_effect = (
                Exception("boom")
            )
            changed = self.service.sync_pest_control()

        self.assertEqual(changed, 0)
        self.assertTrue(request.requires_pest_control)

    def test_missing_caption_aborts_without_clearing(self):
        """A rename in Xpand returns an empty set that looks exactly like
        "nothing is blocked". Refuse the run rather than clear every badge."""
        request = self._apartment_request(rental_id=BLOCKED_RENTAL_ID)
        request.sudo().write({"requires_pest_control": True})
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi:
            api = self._mock_api(MockApi, blocked=[], captions=["RENOVERING"])
            changed = self.service.sync_pest_control()

        self.assertEqual(changed, 0)
        self.assertTrue(request.requires_pest_control)
        api.fetch_pest_blocked_rental_ids.assert_not_called()

    def test_closed_requests_are_excluded(self):
        request = self._apartment_request(rental_id=BLOCKED_RENTAL_ID)
        self._close_request(request)
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi:
            self._mock_api(MockApi, blocked=[BLOCKED_RENTAL_ID])
            self.service.sync_pest_control()

        self.assertFalse(request.requires_pest_control)

    def test_legacy_closed_stage_with_no_closed_date_is_excluded(self):
        """closed_date is stamped only on a stage transition (MaintenanceStageManager),
        so a request closed before that write path existed - or ported data -
        can be in the done stage with closed_date still NULL. It must not be
        treated as open."""
        request = self._apartment_request(rental_id=BLOCKED_RENTAL_ID)
        self._close_request(request)
        request.sudo().write({"closed_date": False})
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi:
            self._mock_api(MockApi, blocked=[BLOCKED_RENTAL_ID])
            self.service.sync_pest_control()

        self.assertFalse(request.requires_pest_control)

    def test_archived_requests_are_excluded(self):
        request = self._apartment_request(rental_id=BLOCKED_RENTAL_ID)
        request.sudo().write({"archive": True})
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi:
            self._mock_api(MockApi, blocked=[BLOCKED_RENTAL_ID])
            self.service.sync_pest_control()

        self.assertFalse(request.requires_pest_control)

    def test_unchanged_run_writes_nothing(self):
        """Steady state must cost zero UPDATEs — that is what makes a
        15-minute cadence affordable."""
        request = self._apartment_request(rental_id=BLOCKED_RENTAL_ID)
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi:
            self._mock_api(MockApi, blocked=[BLOCKED_RENTAL_ID])
            self.assertEqual(self.service.sync_pest_control(), 1)
            self.assertEqual(self.service.sync_pest_control(), 0)

        self.assertTrue(request.requires_pest_control)

    def test_unconfigured_onecore_is_a_no_op(self):
        request = self._apartment_request(rental_id=BLOCKED_RENTAL_ID)

        with patch(CORE_API_PATH) as MockApi:
            changed = self.service.sync_pest_control()

        self.assertEqual(changed, 0)
        self.assertFalse(request.requires_pest_control)
        MockApi.assert_not_called()

    def test_flag_change_posts_no_chatter(self):
        """Spec decision 3: the badge changes silently."""
        request = self._apartment_request(rental_id=BLOCKED_RENTAL_ID)
        before = len(request.message_ids)
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi:
            self._mock_api(MockApi, blocked=[BLOCKED_RENTAL_ID])
            self.service.sync_pest_control()

        self.assertEqual(len(request.message_ids), before)


@tagged("onecore")
class TestFetchPestBlockedRentalIds(FlagSyncTestMixin, TransactionCase):
    """Fix 2: the all-or-nothing contract must be explicit, not a falsy
    coercion. ``CoreApi._get_json`` returns ``None`` for a 200 whose body
    lacks "content" - that must raise, never be read as "nothing is
    blocked". A genuinely empty list must still mean a genuinely empty set.
    """

    def test_none_payload_raises(self):
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi:
            MockApi.return_value.fetch_block_reason_captions.return_value = [
                "SKADEDJUR"
            ]
            MockApi.return_value.fetch_pest_blocked_rental_ids.return_value = None
            with self.assertRaises(ValueError):
                self.service.fetch_pest_blocked_rental_ids()

    def test_empty_list_is_a_valid_empty_set(self):
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi:
            self._mock_api(MockApi, blocked=[])
            result = self.service.fetch_pest_blocked_rental_ids()

        self.assertEqual(result, set())


def _contact(code, special_attention):
    """Shape of one item in GET /v1/contacts/batch ``content``."""
    return {
        "contactCode": code,
        "communication": {
            "phoneNumbers": [],
            "emailAddresses": [],
            "specialAttention": special_attention,
        },
    }


@tagged("onecore")
class TestSyncSpecialAttention(FlagSyncTestMixin, TransactionCase):
    def _request_with_tenant(self, contact_code="P123456", **tenant_vals):
        request = self._apartment_request(rental_id=FREE_RENTAL_ID)
        tenant = create_tenant(
            self.env,
            maintenance_request_id=request.id,
            contact_code=contact_code,
            **tenant_vals,
        )
        request.sudo().write({"tenant_id": tenant.id})
        return request, tenant

    def test_flag_set_in_xpand_after_creation_reaches_the_tenant(self):
        request, tenant = self._request_with_tenant("P123456")
        self.assertFalse(tenant.special_attention)
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi:
            MockApi.return_value.fetch_contacts_batch.return_value = [
                _contact("P123456", True)
            ]
            self.service.sync_special_attention()

        self.assertTrue(tenant.special_attention)
        self.assertTrue(request.special_attention)

    def test_cleared_flag_is_cleared_locally(self):
        _request, tenant = self._request_with_tenant("P123456")
        tenant.sudo().write({"special_attention": True})
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi:
            MockApi.return_value.fetch_contacts_batch.return_value = [
                _contact("P123456", False)
            ]
            self.service.sync_special_attention()

        self.assertFalse(tenant.special_attention)

    def test_code_missing_from_the_answer_is_left_alone(self):
        """Absent means unknown, not False."""
        _request, tenant = self._request_with_tenant("P123456")
        tenant.sudo().write({"special_attention": True})
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi:
            MockApi.return_value.fetch_contacts_batch.return_value = []
            self.service.sync_special_attention()

        self.assertTrue(tenant.special_attention)

    def test_codes_are_chunked(self):
        """Patch the size rather than create 200 records — the boundary logic
        is what matters, not the constant's value."""
        self._request_with_tenant("P000001")
        self._request_with_tenant("P000002")
        self._request_with_tenant("P000003")
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi, patch.object(
            sync_module, "CONTACT_BATCH_SIZE", 2
        ):
            MockApi.return_value.fetch_contacts_batch.return_value = []
            self.service.sync_special_attention()

        calls = MockApi.return_value.fetch_contacts_batch.call_args_list
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][0][0], ["P000001", "P000002"])
        self.assertEqual(calls[1][0][0], ["P000003"])

    def test_api_construction_failure_does_not_escape_the_cron(self):
        """_api() builds a fresh CoreApi when no client is passed in, and
        CoreApi.__init__ POSTs for an auth token when none is persisted - so
        this can fail on the network, same as fetch_contacts_batch already
        does, and must not escape sync_special_attention uncaught."""
        self._request_with_tenant("P123456")
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi:
            MockApi.side_effect = Exception("boom")
            changed = self.service.sync_special_attention()

        self.assertEqual(changed, 0)

    def test_a_failing_chunk_does_not_lose_the_others(self):
        _r1, tenant_one = self._request_with_tenant("P000001")
        _r2, tenant_two = self._request_with_tenant("P000002")
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi, patch.object(
            sync_module, "CONTACT_BATCH_SIZE", 1
        ):
            MockApi.return_value.fetch_contacts_batch.side_effect = [
                [_contact("P000001", True)],
                Exception("boom"),
            ]
            self.service.sync_special_attention()

        self.assertTrue(tenant_one.special_attention)
        self.assertFalse(tenant_two.special_attention)

    def test_closed_requests_are_excluded(self):
        request, tenant = self._request_with_tenant("P123456")
        self._close_request(request)
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi:
            MockApi.return_value.fetch_contacts_batch.return_value = [
                _contact("P123456", True)
            ]
            self.service.sync_special_attention()

        self.assertFalse(tenant.special_attention)

    def test_legacy_closed_stage_with_no_closed_date_is_excluded(self):
        """Same legacy-data gap as pest control's equivalent test: closed_date
        is only stamped on a stage transition, so a request already in the
        done stage before that write path existed can have closed_date still
        NULL."""
        request, tenant = self._request_with_tenant("P123456")
        self._close_request(request)
        request.sudo().write({"closed_date": False})
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi:
            MockApi.return_value.fetch_contacts_batch.return_value = [
                _contact("P123456", True)
            ]
            self.service.sync_special_attention()

        self.assertFalse(tenant.special_attention)

    def test_unchanged_run_writes_nothing(self):
        self._request_with_tenant("P123456")
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi:
            MockApi.return_value.fetch_contacts_batch.return_value = [
                _contact("P123456", True)
            ]
            self.assertEqual(self.service.sync_special_attention(), 1)
            self.assertEqual(self.service.sync_special_attention(), 0)

    def test_unconfigured_onecore_is_a_no_op(self):
        self._request_with_tenant("P123456")

        with patch(CORE_API_PATH) as MockApi:
            self.assertEqual(self.service.sync_special_attention(), 0)

        MockApi.assert_not_called()


def _fresh_lease(lease_id, status="Current", last_debit_date=False):
    """Shape of one item in POST /leases/batch ``content``."""
    return {"leaseId": lease_id, "status": status, "lastDebitDate": last_debit_date}


@tagged("onecore")
class TestSyncLeaseStatus(FlagSyncTestMixin, TransactionCase):
    def test_status_change_updates_the_lease_and_posts_chatter(self):
        request = self._request_with_lease(lease_status=0)
        before = len(request.message_ids)
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi:
            MockApi.return_value.fetch_leases_batch.return_value = [
                _fresh_lease("216-034-03-0101/01", status="AboutToEnd")
            ]
            changed = self.service.sync_lease_status()

        self.assertEqual(changed, 1)
        self.assertEqual(request.lease_id.lease_status, 2)
        self.assertGreater(len(request.message_ids), before)
        # MIM-1954: name must not drift from the freshly-written status - the
        # screenshot regression where Kontrakt still showed "(Gällande)"
        # after Kontraktsstatus had already moved on to "Uppsagt".
        self.assertEqual(request.lease_id.name, "216-034-03-0101/01 (Uppsagt)")

    def test_tenfast_status_gets_its_own_label(self):
        """A Tenfast status is stored and posted as itself, not as Okänd."""
        request = self._request_with_lease(lease_status=0)
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi:
            MockApi.return_value.fetch_leases_batch.return_value = [
                _fresh_lease("216-034-03-0101/01", status="PendingSignature")
            ]
            changed = self.service.sync_lease_status()

        self.assertEqual(changed, 1)
        self.assertEqual(request.lease_id.lease_status, 6)
        self.assertEqual(
            request.lease_id.name, "216-034-03-0101/01 (Väntar på signering)"
        )
        notes = request.message_ids.filtered(
            lambda m: "Kontraktsstatus" in (m.body or "")
        )
        self.assertEqual(len(notes), 1)
        self.assertIn("Gällande → Väntar på signering", notes.body)

    def test_last_debit_date_change_alone_updates_without_chatter(self):
        request = self._request_with_lease(
            lease_status=0, last_debit_date="2027-01-01"
        )
        before = len(request.message_ids)
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi:
            MockApi.return_value.fetch_leases_batch.return_value = [
                _fresh_lease(
                    "216-034-03-0101/01", status="Current", last_debit_date="2027-06-01"
                )
            ]
            changed = self.service.sync_lease_status()

        self.assertEqual(changed, 1)
        self.assertEqual(str(request.lease_id.last_debit_date), "2027-06-01")
        self.assertEqual(len(request.message_ids), before)

    def test_unchanged_run_writes_nothing(self):
        self._request_with_lease(lease_status=0, last_debit_date="2027-01-01")
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi:
            MockApi.return_value.fetch_leases_batch.return_value = [
                _fresh_lease(
                    "216-034-03-0101/01", status="Current", last_debit_date="2027-01-01"
                )
            ]
            changed = self.service.sync_lease_status()

        self.assertEqual(changed, 0)

    def test_unchanged_run_with_no_debit_date_on_either_side_writes_nothing(self):
        """The normal state of a Gällande contract: Xpand has no
        lastDebitDate yet, so the stored Date reads as False while the
        freshly-parsed one is None. The two are not equal in Python, so
        without normalising the parsed value the "nothing moved" guard never
        short-circuits and every open ärende with a running contract takes an
        UPDATE (write_uid/write_date) on every single cron run - exactly what
        this module's no-per-record-timestamp design exists to avoid."""
        self._request_with_lease(lease_status=0)
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi:
            MockApi.return_value.fetch_leases_batch.return_value = [
                _fresh_lease("216-034-03-0101/01", status="Current")
            ]
            changed = self.service.sync_lease_status()

        self.assertEqual(changed, 0)

    def test_request_without_a_lease_is_skipped(self):
        create_legacy_request_without_place(self.env, space_caption="Tvättstuga")
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi:
            changed = self.service.sync_lease_status()

        self.assertEqual(changed, 0)
        MockApi.return_value.fetch_leases_batch.assert_not_called()

    def test_closed_requests_are_excluded(self):
        request = self._request_with_lease(lease_status=0)
        self._close_request(request)
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi:
            changed = self.service.sync_lease_status()

        self.assertEqual(changed, 0)
        MockApi.return_value.fetch_leases_batch.assert_not_called()

    def test_unconfigured_onecore_is_a_no_op(self):
        self._request_with_lease(lease_status=0)

        with patch(CORE_API_PATH) as MockApi:
            changed = self.service.sync_lease_status()

        self.assertEqual(changed, 0)
        MockApi.assert_not_called()

    def test_lease_ids_are_chunked(self):
        """Patch the size rather than create a full batch of leases - the
        boundary logic is what matters, not the constant's value."""
        self._request_with_lease(lease_ref="1/01", lease_status=0)
        self._request_with_lease(lease_ref="2/01", lease_status=0)
        self._request_with_lease(lease_ref="3/01", lease_status=0)
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi, patch.object(
            sync_module, "LEASE_BATCH_SIZE", 2
        ):
            MockApi.return_value.fetch_leases_batch.return_value = []
            self.service.sync_lease_status()

        calls = MockApi.return_value.fetch_leases_batch.call_args_list
        chunks = [call[0][0] for call in calls]
        self.assertEqual([len(chunk) for chunk in chunks], [2, 1])
        self.assertEqual(sorted(sum(chunks, [])), ["1/01", "2/01", "3/01"])

    def test_lease_ids_are_shuffled(self):
        """A run stopped at the time limit must not leave the same leases
        for the next run every time."""
        self._request_with_lease(lease_ref="1/01", lease_status=0)
        self._request_with_lease(lease_ref="2/01", lease_status=0)
        self._request_with_lease(lease_ref="3/01", lease_status=0)
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi, patch.object(
            sync_module, "LEASE_BATCH_SIZE", 1
        ), patch.object(sync_module, "random") as mock_random:
            mock_random.shuffle.side_effect = lambda ids: ids.sort(reverse=True)
            MockApi.return_value.fetch_leases_batch.return_value = []
            self.service.sync_lease_status()

        calls = MockApi.return_value.fetch_leases_batch.call_args_list
        self.assertEqual(
            [call[0][0] for call in calls], [["3/01"], ["2/01"], ["1/01"]]
        )

    def test_batch_call_gets_more_time_than_the_other_lookups(self):
        """Leasing fetches every lease in the batch from Tenfast, so the call
        must not be cut off at the single-lookup timeout."""
        self._request_with_lease(lease_status=0)
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi:
            MockApi.return_value.fetch_leases_batch.return_value = []
            self.service.sync_lease_status()

        call = MockApi.return_value.fetch_leases_batch.call_args
        self.assertGreater(call.kwargs["timeout"], sync_module.LOOKUP_TIMEOUT)

    def test_each_chunk_is_committed(self):
        """A worker killed mid-run keeps the chunks it already wrote."""
        self._request_with_lease(lease_ref="1/01", lease_status=0)
        self._request_with_lease(lease_ref="2/01", lease_status=0)
        self._request_with_lease(lease_ref="3/01", lease_status=0)
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi, patch.object(
            sync_module, "LEASE_BATCH_SIZE", 1
        ):
            MockApi.return_value.fetch_leases_batch.return_value = []
            self.service.sync_lease_status()

        self.assertEqual(self.commit_progress.call_count, 3)
        for call in self.commit_progress.call_args_list:
            self.assertEqual(call.kwargs["remaining"], 0)

    def test_no_chunk_is_started_that_could_pass_the_cron_time_limit(self):
        """The run stops cleanly instead of being killed by the server."""
        self._request_with_lease(lease_ref="1/01", lease_status=0)
        self._request_with_lease(lease_ref="2/01", lease_status=0)
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi, patch.object(
            sync_module, "LEASE_BATCH_SIZE", 1
        ), patch.object(sync_module, "_cron_time_limit", return_value=1):
            MockApi.return_value.fetch_leases_batch.return_value = []
            with self.assertLogs(sync_module.__name__, level="WARNING"):
                self.service.sync_lease_status()

        self.assertEqual(MockApi.return_value.fetch_leases_batch.call_count, 1)

    def test_status_note_does_not_notify_followers(self):
        """The note is a record for the chatter, not a message to the
        followers: the first run after a status mapping change touches almost
        every open ärende."""
        request = self._request_with_lease(lease_status=0)
        follower = create_internal_user(self.env)
        request.message_subscribe(
            partner_ids=[follower.partner_id.id],
            subtype_ids=[self.env.ref("mail.mt_note").id],
        )
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi:
            MockApi.return_value.fetch_leases_batch.return_value = [
                _fresh_lease("216-034-03-0101/01", status="AboutToEnd")
            ]
            self.service.sync_lease_status()

        notes = request.message_ids.filtered(
            lambda m: "Kontraktsstatus" in (m.body or "")
        )
        self.assertEqual(len(notes), 1)
        self.assertFalse(
            self.env["mail.notification"].search_count(
                [("mail_message_id", "in", notes.ids)]
            )
        )

    def test_a_failing_chunk_does_not_lose_the_others(self):
        request_one = self._request_with_lease(lease_ref="1/01", lease_status=0)
        request_two = self._request_with_lease(lease_ref="2/01", lease_status=0)
        self._configure_onecore()

        def answer(chunk, **kwargs):
            if chunk == ["2/01"]:
                raise Exception("boom")
            return [_fresh_lease(lease_id, status="AboutToEnd") for lease_id in chunk]

        with patch(CORE_API_PATH) as MockApi, patch.object(
            sync_module, "LEASE_BATCH_SIZE", 1
        ):
            MockApi.return_value.fetch_leases_batch.side_effect = answer
            self.service.sync_lease_status()

        self.assertEqual(request_one.lease_id.lease_status, 2)
        self.assertEqual(request_two.lease_id.lease_status, 0)

    def test_api_construction_failure_does_not_escape_the_cron(self):
        self._request_with_lease(lease_status=0)
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi:
            MockApi.side_effect = Exception("boom")
            changed = self.service.sync_lease_status()

        self.assertEqual(changed, 0)


@tagged("onecore")
class TestPopulateOnCreate(FlagSyncTestMixin, TransactionCase):
    def test_new_case_on_a_blocked_object_is_flagged_immediately(self):
        """Waiting up to a cron interval is exactly the window where the badge
        would have protected whoever is sent to the flat."""
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi:
            self._mock_api(MockApi, blocked=[BLOCKED_RENTAL_ID])
            request = self._apartment_request(rental_id=BLOCKED_RENTAL_ID)
            self.service.populate_pest_control(request)

        self.assertTrue(request.requires_pest_control)

    def test_new_case_on_a_free_object_is_not_flagged(self):
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi:
            self._mock_api(MockApi, blocked=[BLOCKED_RENTAL_ID])
            request = self._apartment_request(rental_id=FREE_RENTAL_ID)
            self.service.populate_pest_control(request)

        self.assertFalse(request.requires_pest_control)

    def test_onecore_failure_never_blocks_creation(self):
        """The create path skips the caption guard (verify_reason=False), so
        fetch_block_reason_captions is never called here - the failure has to
        come from the lookup the create path actually makes."""
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi:
            MockApi.return_value.fetch_pest_blocked_rental_ids.side_effect = Exception(
                "boom"
            )
            request = self._apartment_request(rental_id=BLOCKED_RENTAL_ID)
            self.assertFalse(self.service.populate_pest_control(request))

        self.assertFalse(request.requires_pest_control)

    def test_a_burst_of_creations_shares_one_call(self):
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi:
            api = self._mock_api(MockApi, blocked=[BLOCKED_RENTAL_ID])
            for _ in range(3):
                request = self._apartment_request(rental_id=BLOCKED_RENTAL_ID)
                self.service.populate_pest_control(request)

        self.assertEqual(api.fetch_pest_blocked_rental_ids.call_count, 1)

    def test_the_cron_never_reads_the_create_cache(self):
        """A stale set is fine for one new case; it is not fine for a run that
        clears badges across the estate."""
        request = self._apartment_request(rental_id=BLOCKED_RENTAL_ID)
        self._configure_onecore()
        sync_module._pest_set_cache[self.env.cr.dbname] = (
            time.monotonic() + 300,
            frozenset({BLOCKED_RENTAL_ID}),
        )

        with patch(CORE_API_PATH) as MockApi:
            api = self._mock_api(MockApi, blocked=[])
            self.service.sync_pest_control()

        api.fetch_pest_blocked_rental_ids.assert_called_once()
        self.assertFalse(request.requires_pest_control)

    def test_create_path_skips_the_caption_guard(self):
        """Fix 1a: a single create can only ever SET the flag, never clear
        one, so the caption guard buys it nothing and would cost a whole
        extra 15-second call. The cron must keep the guard."""
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi:
            api = self._mock_api(MockApi, blocked=[BLOCKED_RENTAL_ID])
            request = self._apartment_request(rental_id=BLOCKED_RENTAL_ID)
            self.service.populate_pest_control(request)
            api.fetch_block_reason_captions.assert_not_called()

            self.service.sync_pest_control()
            api.fetch_block_reason_captions.assert_called_once()

    def test_a_failed_fetch_is_negative_cached(self):
        """Fix 1b: a burst of creations during an outage should pay the
        timeout once, not once per case - and stop believing "down" much
        sooner than it would have believed a real answer."""
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi:
            api = self._mock_api(MockApi, blocked=[BLOCKED_RENTAL_ID])
            api.fetch_pest_blocked_rental_ids.side_effect = Exception("boom")

            request_one = self._apartment_request(rental_id=BLOCKED_RENTAL_ID)
            request_two = self._apartment_request(rental_id=BLOCKED_RENTAL_ID)

        self.assertEqual(api.fetch_pest_blocked_rental_ids.call_count, 1)
        self.assertFalse(request_one.requires_pest_control)
        self.assertFalse(request_two.requires_pest_control)

    def test_create_populates_without_an_explicit_call(self):
        """The hook in create() is what makes this work in production."""
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi:
            self._mock_api(MockApi, blocked=[BLOCKED_RENTAL_ID])
            rental_property = create_rental_property(
                self.env, rental_property_id=BLOCKED_RENTAL_ID
            )
            request = create_maintenance_request(
                self.env,
                space_caption="Lägenhet",
                rental_property_id=rental_property.id,
            )

        self.assertTrue(request.requires_pest_control)

    def test_create_through_the_parking_option_path_is_flagged(self):
        """The production create path goes through the option records, not the
        persisted ones - so this is the path that has to resolve a rental id."""
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi:
            self._mock_api(MockApi, blocked=[BLOCKED_RENTAL_ID])
            parking_space_option = create_parking_space_option(
                self.env, rental_id=BLOCKED_RENTAL_ID
            )
            request = create_maintenance_request(
                self.env,
                space_caption="Bilplats",
                parking_space_option_id=parking_space_option.id,
            )

        self.assertTrue(request.requires_pest_control)

    def test_create_through_the_facility_option_path_is_flagged(self):
        """See test_create_through_the_parking_option_path_is_flagged."""
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi:
            self._mock_api(MockApi, blocked=[BLOCKED_RENTAL_ID])
            facility_option = create_facility_option(
                self.env, rental_id=BLOCKED_RENTAL_ID
            )
            request = create_maintenance_request(
                self.env,
                space_caption="Lokal",
                facility_option_id=facility_option.id,
            )

        self.assertTrue(request.requires_pest_control)


@tagged("onecore")
class TestFlagSyncCrons(FlagSyncTestMixin, TransactionCase):
    def test_pest_cron_delegates_to_the_service(self):
        request = self._apartment_request(rental_id=BLOCKED_RENTAL_ID)
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi:
            self._mock_api(MockApi, blocked=[BLOCKED_RENTAL_ID])
            self.env["maintenance.request"]._cron_sync_pest_control()

        self.assertTrue(request.requires_pest_control)

    def test_special_attention_cron_delegates_to_the_service(self):
        request = self._apartment_request(rental_id=FREE_RENTAL_ID)
        tenant = create_tenant(
            self.env,
            maintenance_request_id=request.id,
            contact_code="P123456",
        )
        request.sudo().write({"tenant_id": tenant.id})
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi:
            MockApi.return_value.fetch_contacts_batch.return_value = [
                {
                    "contactCode": "P123456",
                    "communication": {"specialAttention": True},
                }
            ]
            self.env["maintenance.request"]._cron_sync_special_attention()

        self.assertTrue(tenant.special_attention)

    def test_lease_status_cron_delegates_to_the_service(self):
        request = self._request_with_lease(lease_status=0)
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi:
            MockApi.return_value.fetch_leases_batch.return_value = [
                _fresh_lease("216-034-03-0101/01", status="Ended")
            ]
            self.env["maintenance.request"]._cron_sync_lease_status()

        self.assertEqual(request.lease_id.lease_status, 3)

    def test_cron_records_exist_and_are_active(self):
        pest = self.env.ref("onecore_maintenance_extension.ir_cron_sync_pest_control")
        kundinfo = self.env.ref(
            "onecore_maintenance_extension.ir_cron_sync_special_attention"
        )
        kontraktsstatus = self.env.ref(
            "onecore_maintenance_extension.ir_cron_sync_lease_status"
        )

        self.assertTrue(pest.active)
        self.assertEqual(pest.interval_number, 15)
        self.assertEqual(pest.interval_type, "minutes")

        self.assertTrue(kundinfo.active)
        self.assertEqual(kundinfo.interval_number, 1)
        self.assertEqual(kundinfo.interval_type, "hours")

        self.assertTrue(kontraktsstatus.active)
        self.assertEqual(kontraktsstatus.interval_number, 1)
        self.assertEqual(kontraktsstatus.interval_type, "hours")


def _response(status_code):
    response = requests.Response()
    response.status_code = status_code
    return response


def _signed_lease_answer(contact_code="P005468"):
    """CoreApi.fetch_leases for an object with one signed lease."""
    return [_lease_payload([_tenant_payload(contact_code)])]


@tagged("onecore")
class TestRefetchMissingTenants(FlagSyncTestMixin, TransactionCase):
    def _run_expecting_no_lookup(self):
        self._configure_onecore()
        with patch(CORE_API_PATH) as MockApi:
            MockApi.return_value.fetch_leases.return_value = _signed_lease_answer()
            changed = self.service.refetch_missing_tenants()

        self.assertEqual(changed, 0)
        MockApi.return_value.fetch_leases.assert_not_called()

    def test_open_arende_without_a_lease_gets_the_tenant(self):
        request = self._apartment_request()
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi:
            MockApi.return_value.fetch_leases.return_value = _signed_lease_answer()
            changed = self.service.refetch_missing_tenants()

        self.assertEqual(changed, 1)
        self.assertEqual(request.tenant_id.contact_code, "P005468")
        self.assertTrue(request.recently_added_tenant)
        self.assertTrue(request.hidden_from_my_pages)

    def test_manually_vacated_arende_is_not_looked_up(self):
        request = self._apartment_request()
        request.sudo().write({"manually_vacated": True})
        self._run_expecting_no_lookup()

    def test_closed_arende_is_not_looked_up(self):
        self._close_request(self._apartment_request())
        self._run_expecting_no_lookup()

    def test_archived_arende_is_not_looked_up(self):
        self._apartment_request().sudo().write({"archive": True})
        self._run_expecting_no_lookup()

    def test_arende_with_a_lease_is_not_looked_up(self):
        self._request_with_lease()
        self._run_expecting_no_lookup()

    def test_arende_with_a_tenant_but_no_lease_is_not_looked_up(self):
        request = self._apartment_request()
        tenant = create_tenant(self.env, maintenance_request_id=request.id)
        request.sudo().write({"tenant_id": tenant.id})

        self._run_expecting_no_lookup()

        self.assertEqual(request.tenant_id, tenant)
        self.assertFalse(request.recently_added_tenant)

    def test_inspection_arende_is_not_looked_up(self):
        category = self.env["maintenance.request.category"].create(
            {"name": "Besiktning"}
        )
        self._apartment_request(maintenance_request_category_id=category.id)
        self._run_expecting_no_lookup()

    def test_inspection_arende_in_an_archived_category_is_not_looked_up(self):
        category = self.env["maintenance.request.category"].create(
            {"name": "Besiktning"}
        )
        self._apartment_request(maintenance_request_category_id=category.id)
        category.active = False
        self._run_expecting_no_lookup()

    def test_arende_in_another_category_gets_the_tenant(self):
        category = self.env["maintenance.request.category"].create({"name": "VVS"})
        request = self._apartment_request(maintenance_request_category_id=category.id)
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi:
            MockApi.return_value.fetch_leases.return_value = _signed_lease_answer()
            changed = self.service.refetch_missing_tenants()

        self.assertEqual(changed, 1)
        self.assertTrue(request.tenant_id)

    def test_parking_space_and_facility_arenden_are_left_alone(self):
        parking = create_maintenance_request(
            self.env,
            space_caption="Bilplats",
            parking_space_option_id=create_parking_space_option(self.env).id,
        )
        facility = create_maintenance_request(
            self.env,
            space_caption="Lokal",
            facility_option_id=create_facility_option(self.env).id,
        )

        self._run_expecting_no_lookup()

        self.assertFalse(parking.lease_id)
        self.assertFalse(facility.lease_id)

    def test_only_the_leases_are_asked_for(self):
        self._apartment_request()
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi:
            MockApi.return_value.fetch_leases.return_value = []
            self.service.refetch_missing_tenants()

        MockApi.return_value.fetch_leases.assert_called_once_with(
            "rentalObjectId", BLOCKED_RENTAL_ID, "Lägenhet"
        )
        MockApi.return_value.fetch_form_data.assert_not_called()

    def test_unconfigured_onecore_is_a_no_op(self):
        self._apartment_request()

        with patch(CORE_API_PATH) as MockApi:
            changed = self.service.refetch_missing_tenants()

        self.assertEqual(changed, 0)
        MockApi.assert_not_called()

    def test_failed_lookup_on_one_arende_does_not_stop_the_others(self):
        failing = self._apartment_request(rental_id=BLOCKED_RENTAL_ID)
        working = self._apartment_request(rental_id=FREE_RENTAL_ID)
        self._configure_onecore()

        def answer(identifier_type, rental_id, space_caption, *args, **kwargs):
            if rental_id == BLOCKED_RENTAL_ID:
                raise requests.HTTPError(response=_response(500))
            return _signed_lease_answer()

        with patch(CORE_API_PATH) as MockApi, patch.object(
            sync_module, "random"
        ) as mock_random:
            # The failing ärende goes first.
            mock_random.shuffle.side_effect = lambda ids: ids.sort()
            MockApi.return_value.fetch_leases.side_effect = answer
            changed = self.service.refetch_missing_tenants()

        self.assertEqual(changed, 1)
        self.assertEqual(working.tenant_id.contact_code, "P005468")
        self.assertFalse(failing.tenant_id)

    def test_unexpected_error_on_one_arende_does_not_stop_the_others(self):
        failing = self._apartment_request(rental_id=BLOCKED_RENTAL_ID)
        working = self._apartment_request(rental_id=FREE_RENTAL_ID)
        self._configure_onecore()

        def answer(identifier_type, rental_id, space_caption, *args, **kwargs):
            if rental_id != BLOCKED_RENTAL_ID:
                return _signed_lease_answer()
            # The lease is attached before the tenant's missing key is read.
            tenant = _tenant_payload("P000009")
            del tenant["contactKey"]
            return [_lease_payload([tenant])]

        with patch(CORE_API_PATH) as MockApi, patch.object(
            sync_module, "random"
        ) as mock_random:
            mock_random.shuffle.side_effect = lambda ids: ids.sort()
            MockApi.return_value.fetch_leases.side_effect = answer
            changed = self.service.refetch_missing_tenants()

        self.assertEqual(changed, 1)
        self.assertEqual(working.tenant_id.contact_code, "P005468")
        self.assertFalse(failing.lease_id)
        self.assertFalse(failing.tenant_id)

    def test_no_arende_is_started_that_could_pass_the_cron_time_limit(self):
        self._apartment_request(rental_id=BLOCKED_RENTAL_ID)
        self._apartment_request(rental_id=FREE_RENTAL_ID)
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi, patch.object(
            sync_module, "_cron_time_limit", return_value=1
        ):
            MockApi.return_value.fetch_leases.return_value = []
            self.service.refetch_missing_tenants()

        self.assertEqual(MockApi.return_value.fetch_leases.call_count, 1)

    def test_connection_error_stops_the_run(self):
        self._apartment_request(rental_id=BLOCKED_RENTAL_ID)
        self._apartment_request(rental_id=FREE_RENTAL_ID)
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi:
            MockApi.return_value.fetch_leases.side_effect = (
                requests.ConnectionError("down")
            )
            changed = self.service.refetch_missing_tenants()

        self.assertEqual(changed, 0)
        self.assertEqual(MockApi.return_value.fetch_leases.call_count, 1)

    def _assert_first_lookup_stops_the_run(self, error):
        self._apartment_request(rental_id=BLOCKED_RENTAL_ID)
        self._apartment_request(rental_id=FREE_RENTAL_ID)
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi:
            MockApi.return_value.fetch_leases.side_effect = error
            changed = self.service.refetch_missing_tenants()

        self.assertEqual(changed, 0)
        self.assertEqual(MockApi.return_value.fetch_leases.call_count, 1)

    def test_timeout_stops_the_run(self):
        self._assert_first_lookup_stops_the_run(requests.ReadTimeout("slow"))

    def test_failed_token_refresh_stops_the_run(self):
        self._assert_first_lookup_stops_the_run(
            core_api.TokenFetchError(response=_response(500))
        )

    def test_failed_token_fetch_before_the_run_looks_nothing_up(self):
        self._apartment_request()
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi:
            MockApi.side_effect = core_api.TokenFetchError(response=_response(500))
            changed = self.service.refetch_missing_tenants()

        self.assertEqual(changed, 0)
        MockApi.return_value.fetch_leases.assert_not_called()

    def test_each_arende_is_committed(self):
        self._apartment_request(rental_id=BLOCKED_RENTAL_ID)
        self._apartment_request(rental_id=FREE_RENTAL_ID)
        self._configure_onecore()

        with patch(CORE_API_PATH) as MockApi:
            MockApi.return_value.fetch_leases.return_value = []
            self.service.refetch_missing_tenants()

        self.assertEqual(self.commit_progress.call_count, 2)

    def test_cron_record_calls_the_wrapper_that_fetches_the_tenant(self):
        cron = self.env.ref(
            "onecore_maintenance_extension.ir_cron_refetch_missing_tenants"
        )
        self.assertEqual(cron.name, "Ärenden: hämta saknad hyresgäst från OneCore")
        self.assertEqual(cron.code, "model._cron_refetch_missing_tenants()")
        self.assertEqual(cron.user_id, self.env.ref("base.user_root"))
        self.assertEqual((cron.interval_number, cron.interval_type), (1, "hours"))
        self.assertTrue(cron.active)

        request = self._apartment_request()
        self._configure_onecore()
        with patch(CORE_API_PATH) as MockApi:
            MockApi.return_value.fetch_leases.return_value = _signed_lease_answer()
            self.env["maintenance.request"]._cron_refetch_missing_tenants()

        self.assertEqual(request.tenant_id.contact_code, "P005468")


@tagged("onecore")
class TestExpireRecentlyAddedTenants(FlagSyncTestMixin, TransactionCase):
    NOW = datetime(2026, 6, 15, 12, 0, 0)

    def _flagged_request(self, tenant_age=None, now=None):
        """An ärende flagged "Ny hyresgäst" whose tenant row is ``tenant_age``
        old, or one without a tenant when no age is given."""
        request = self._apartment_request(rental_id=FREE_RENTAL_ID)
        vals = {"recently_added_tenant": True}
        if tenant_age is not None:
            tenant = create_tenant(self.env, maintenance_request_id=request.id)
            vals["tenant_id"] = tenant.id
        request.sudo().write(vals)
        self.env.flush_all()
        if tenant_age is not None:
            self.env.cr.execute(
                "UPDATE maintenance_tenant SET create_date = %s WHERE id = %s",
                ((now or self.NOW) - tenant_age, tenant.id),
            )
            self.env.invalidate_all()
        return request

    def test_expiry_clears_the_flag_and_keeps_the_write_stamps(self):
        request = self._flagged_request(timedelta(days=15, minutes=1))
        last_editor = create_internal_user(self.env)
        old_write = (datetime(2020, 1, 1, 12, 0, 0), last_editor.id)
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE maintenance_request SET write_date = %s, write_uid = %s "
            "WHERE id = %s",
            (*old_write, request.id),
        )
        self.env.invalidate_all()
        self.assertTrue(request.recently_added_tenant)

        changed = self.service.expire_recently_added_tenants(now=self.NOW)

        self.assertEqual(changed, 1)
        self.assertFalse(request.recently_added_tenant)
        self.env.flush_all()
        self.env.cr.execute(
            "SELECT write_date, write_uid FROM maintenance_request WHERE id = %s",
            (request.id,),
        )
        self.assertEqual(self.env.cr.fetchone(), old_write)

    def test_makulerat_arende_is_cleared(self):
        request = self._flagged_request(timedelta(days=20))
        request.sudo().write({"archive": True})

        changed = self.service.expire_recently_added_tenants(now=self.NOW)

        self.assertEqual(changed, 1)
        self.assertFalse(request.recently_added_tenant)

    def test_a_fourteen_day_old_tenant_stays_new(self):
        request = self._flagged_request(timedelta(days=14))

        changed = self.service.expire_recently_added_tenants(now=self.NOW)

        self.assertEqual(changed, 0)
        self.assertTrue(request.recently_added_tenant)

    def test_flag_without_a_tenant_is_cleared(self):
        request = self._flagged_request()

        changed = self.service.expire_recently_added_tenants(now=self.NOW)

        self.assertEqual(changed, 1)
        self.assertFalse(request.recently_added_tenant)

    def test_closed_arende_is_cleared(self):
        request = self._flagged_request(timedelta(days=20))
        self._close_request(request)

        changed = self.service.expire_recently_added_tenants(now=self.NOW)

        self.assertEqual(changed, 1)
        self.assertFalse(request.recently_added_tenant)

    def test_no_flagged_arende_clears_nothing(self):
        self._apartment_request(rental_id=FREE_RENTAL_ID)

        self.assertEqual(self.service.expire_recently_added_tenants(now=self.NOW), 0)

    def test_expiry_posts_no_message(self):
        request = self._flagged_request(timedelta(days=20))
        self.env.flush_all()
        before = self.env["mail.message"].search_count([])

        changed = self.service.expire_recently_added_tenants(now=self.NOW)
        self.env.flush_all()

        self.assertEqual(changed, 1)
        self.assertFalse(request.recently_added_tenant)
        self.assertEqual(self.env["mail.message"].search_count([]), before)

    def test_cron_record_calls_the_wrapper_that_expires_the_flag(self):
        cron = self.env.ref(
            "onecore_maintenance_extension.ir_cron_expire_recently_added_tenants"
        )
        self.assertEqual(cron.name, "Ärenden: släck Ny hyresgäst efter 14 dagar")
        self.assertEqual(cron.code, "model._cron_expire_recently_added_tenants()")
        self.assertEqual(cron.user_id, self.env.ref("base.user_root"))
        self.assertEqual((cron.interval_number, cron.interval_type), (1, "days"))
        self.assertEqual((cron.nextcall.hour, cron.nextcall.minute), (3, 30))
        self.assertTrue(cron.active)

        request = self._flagged_request(timedelta(days=20), now=fields.Datetime.now())
        self.env["maintenance.request"]._cron_expire_recently_added_tenants()

        self.assertFalse(request.recently_added_tenant)
