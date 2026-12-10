"""OneCore snapshots on maintenance requests kept fresh by cron: viktig
kundinfo + spärr skadedjur (the two kanban badges), kontraktsstatus +
sista debiteringsdatum (MIM-1954), and the lease and tenant of a request that
has none, with the expiry of its "Ny hyresgäst" flag.

The badges have to render in the kanban overview (MIM-1959), so neither may be
computed on read - that would fire one OneCore call per card. Kontraktsstatus
is snapshotted at creation time too, for the same reason, but a contract's
status can change afterwards and the ärende must not go on showing a stale
value forever. All three are snapshotted (on the request, its tenant, or its
lease) by the write path and their own cron, the same shape as
ManagementAreaService (MIM-1869).

Only records whose value actually changed are written. A run where nothing moved
issues no UPDATE at all, which is what keeps a 15-minute cadence cheap - and is
why there is no per-record "synced at" stamp: writing one would touch every open
request every run. Expiring "Ny hyresgäst" is done in SQL, so that it leaves
write_uid/write_date as they were.
"""

import logging
import random
import time
from datetime import timedelta

import requests
from markupsafe import Markup, escape

from odoo import _, fields
from odoo.tools import config

from ..constants import LEASE_STATUS_LABELS
from ..utils.helpers import normalize_lease_status
from .record_management_service import RecordManagementService
from ....onecore_api import core_api

_logger = logging.getLogger(__name__)

# Seconds. A slow OneCore must not stall a cron run or a case creation.
LOOKUP_TIMEOUT = 15

# The caption Xpand uses. Matches the comparison in property-tree's residence
# view (ResidenceBasicInfo.tsx) - the block reason is a caption everywhere.
PEST_BLOCK_REASON = "SKADEDJUR"

# Per-worker cache of the blocked-rental-id set so a burst of case creations
# shares one OneCore call. Only the create path reads it; the cron always
# fetches fresh. Keyed on database: onecore_base_url is a per-database setting,
# so a worker serving several databases must not hand a staging answer to a
# production request.
PEST_SET_CACHE_TTL = 300  # seconds

# A failure must stop being believed sooner than a success: while OneCore is
# down, a burst of case creations should pay the timeout once per minute, not
# once per case - but it must not go on believing "down" for as long as it
# would have believed a real answer.
PEST_SET_FAILURE_TTL = 60  # seconds

_PEST_SET_FAILURE = object()  # sentinel: "recently failed", distinct from a set

_pest_set_cache = {}  # dbname -> (expires_at_monotonic, frozenset | _PEST_SET_FAILURE)

# Codes per /v1/contacts/batch call. The endpoint takes a repeated ?code=
# param, so the practical ceiling is URL length, not a documented limit.
CONTACT_BATCH_SIZE = 200

# Lease ids per POST /leases/batch call, and the seconds the call may take.
# The leasing service fetches each id from Tenfast separately, ten at a time,
# so a call can take longer than LOOKUP_TIMEOUT.
LEASE_BATCH_SIZE = 100
LEASE_BATCH_TIMEOUT = 60

# Full days a tenant stays "Ny hyresgäst" after being attached.
RECENTLY_ADDED_TENANT_DAYS = 14


def _cron_time_limit():
    """Seconds a cron thread may run before the server restarts it, or None.

    The threaded server checks limit_time_real_cron when it is set above 0,
    else limit_time_real (odoo/service/server.py, process_limit).
    """
    limit = config["limit_time_real_cron"]
    if not limit or limit < 0:
        limit = config["limit_time_real"]
    return limit or None


class OneCoreFlagSyncService:
    """Batch refresh of OneCore-sourced snapshots: the two kanban badge flags,
    kontraktsstatus/sista debiteringsdatum and missing tenants."""

    def __init__(self, env):
        self.env = env

    # ------------------------------------------------------------------
    # Shared
    # ------------------------------------------------------------------
    def is_configured(self):
        """Is OneCore reachable at all? Checked BEFORE constructing CoreApi:
        its __init__ POSTs for a token when none is persisted."""
        return bool(
            self.env["ir.config_parameter"].sudo().get_param("onecore_base_url")
        )

    def _api(self, api=None):
        return api or self.env["maintenance.request"].get_core_api()

    @staticmethod
    def get_rental_id(request):
        """OneCore's rentalId for the request's object, whatever its kind.

        Property- and building-level requests have no rental object and return
        False - they can never carry a rental block.
        """
        return (
            request.rental_property_id.rental_property_id
            or request.parking_space_id.rental_property_id
            or request.facility_id.rental_property_id
            or False
        )

    def open_requests(self):
        """Requests the badges are still shown on. Closed ones keep their last
        known value: the badge is about the object's current state, which stops
        being interesting once the case is done.

        Filters on stage_id.done, not closed_date: closed_date is stamped only
        by MaintenanceStageManager on a stage transition, so a request already
        in the done stage before that write path existed - or ported data -
        can have closed_date still NULL and would otherwise be treated as open
        forever.
        """
        return (
            self.env["maintenance.request"]
            .sudo()
            .search([("stage_id.done", "=", False), ("archive", "=", False)])
        )

    @staticmethod
    def _apply(records, field, to_set, to_clear):
        """Two grouped writes, and none at all when nothing changed.

        skip_change_tracking: a flag flip must not post a chatter note
        (MIM-1959 decision 3) and one message_post per record would be slow.
        """
        model = records.browse([])
        if to_set:
            model.browse(to_set).with_context(skip_change_tracking=True).write(
                {field: True}
            )
        if to_clear:
            model.browse(to_clear).with_context(skip_change_tracking=True).write(
                {field: False}
            )
        return len(to_set) + len(to_clear)

    # ------------------------------------------------------------------
    # Spärr skadedjur
    # ------------------------------------------------------------------
    def fetch_pest_blocked_rental_ids(self, api=None, verify_reason=True):
        """Every rental id with an active SKADEDJUR block, as a set.

        Raises on failure, on a ``None`` payload, and (when ``verify_reason``)
        on a missing SKADEDJUR caption. All-or-nothing, like
        ManagementAreaService.build_location_map: a genuinely empty list is a
        valid "nothing is blocked" answer and must NOT raise, but ``None`` -
        which ``CoreApi._get_json`` returns for a 200 whose body lacks
        ``content`` - must never be silently coerced into "nothing is
        blocked", or it would clear the badge on every request.

        ``verify_reason=False`` skips the block-reason-captions call. That
        guard exists only to stop an estate-wide clear when SKADEDJUR has been
        renamed upstream in Xpand; a caller that can only ever SET the flag on
        one record (the create path) can never clear anything, so the guard
        buys it nothing and would cost a second 15-second call. The cron must
        keep the guard and therefore never passes this.
        """
        api = self._api(api)
        if verify_reason:
            captions = api.fetch_block_reason_captions(timeout=LOOKUP_TIMEOUT)
            if PEST_BLOCK_REASON not in captions:
                raise ValueError(
                    "OneCore does not know the block reason %s (got %s); "
                    "refusing to clear the pest flag on every request"
                    % (PEST_BLOCK_REASON, captions)
                )
        rental_ids = api.fetch_pest_blocked_rental_ids(
            block_reason=PEST_BLOCK_REASON, timeout=LOOKUP_TIMEOUT
        )
        if rental_ids is None:
            raise ValueError(
                "OneCore returned no content for the pest-blocked rental ids "
                "lookup; refusing to treat that as an empty set"
            )
        return {rental_id for rental_id in rental_ids if rental_id}

    def cached_pest_blocked_rental_ids(self, api=None):
        """TTL-cached blocked set, for the create path only.

        A burst of case creations shares one OneCore call. The cron must never
        use this: a stale set is harmless for one new case, but a run that
        clears badges across the estate has to see current truth.

        Skips the caption guard (``verify_reason=False``) since a single
        create can only ever set the flag, never clear one - see
        ``fetch_pest_blocked_rental_ids``.

        A failure is cached too, for the much shorter ``PEST_SET_FAILURE_TTL``:
        while OneCore is down, a burst of creations should pay the timeout
        once, not once per case. Raises ``LookupError`` when a recent failure
        is still within its TTL, and re-raises the original error on a fresh
        failure - callers (``populate_pest_control``) are expected to catch
        both and never let them reach the caller of ``create()``.
        """
        key = self.env.cr.dbname
        cached = _pest_set_cache.get(key)
        if cached and time.monotonic() < cached[0]:
            if cached[1] is _PEST_SET_FAILURE:
                raise LookupError(
                    "Pest-blocked lookup failed recently; not retrying yet"
                )
            return cached[1]

        try:
            blocked = frozenset(
                self.fetch_pest_blocked_rental_ids(api=api, verify_reason=False)
            )
        except Exception:
            _pest_set_cache[key] = (
                time.monotonic() + PEST_SET_FAILURE_TTL,
                _PEST_SET_FAILURE,
            )
            raise

        _pest_set_cache[key] = (time.monotonic() + PEST_SET_CACHE_TTL, blocked)
        return blocked

    def populate_pest_control(self, request):
        """Stamp the pest flag on a freshly created request.

        Best effort, and never raises: OneCore being unreachable must not stop
        a handläggare - or an inbound mimer.nu request - from creating a case.
        The flag stays False and the next cron run heals it.
        """
        if not self.is_configured():
            return False
        rental_id = self.get_rental_id(request)
        if not rental_id:
            return False

        try:
            blocked = self.cached_pest_blocked_rental_ids()
        except Exception as err:
            _logger.warning(
                "Could not fetch pest blocks for new request %s: %s",
                request.id,
                err,
            )
            return False

        if rental_id not in blocked:
            return False

        request.sudo().with_context(skip_change_tracking=True).write(
            {"requires_pest_control": True}
        )
        return True

    def sync_pest_control(self, api=None):
        """Refresh requires_pest_control on every open request.

        Returns the number of requests whose value changed, or 0 when OneCore
        could not be asked - in which case nothing is written and the last
        known values stand.
        """
        if not self.is_configured():
            _logger.info("Pest-control sync skipped: onecore_base_url is not set")
            return 0

        try:
            blocked = self.fetch_pest_blocked_rental_ids(api=api)
        except Exception as err:  # network, auth, caption rename
            _logger.warning("Pest-control sync skipped: %s", err)
            return 0

        requests = self.open_requests()
        to_set, to_clear = [], []
        for record in requests:
            rental_id = self.get_rental_id(record)
            desired = bool(rental_id) and rental_id in blocked
            if desired and not record.requires_pest_control:
                to_set.append(record.id)
            elif not desired and record.requires_pest_control:
                to_clear.append(record.id)

        changed = self._apply(requests, "requires_pest_control", to_set, to_clear)
        _logger.info(
            "Pest-control sync: %s blocked rental ids, %s open requests, "
            "%s set, %s cleared",
            len(blocked),
            len(requests),
            len(to_set),
            len(to_clear),
        )
        return changed

    # ------------------------------------------------------------------
    # Viktig kundinfo
    # ------------------------------------------------------------------
    def fetch_special_attention(self, contact_codes, api=None):
        """contact_code -> specialAttention, for the codes OneCore answered for.

        Codes missing from the result are missing on purpose: "unknown" must
        never be written as False. A chunk that fails is logged and skipped -
        unlike the pest set, each code stands on its own, so a partial answer
        is correct rather than dangerous.
        """
        codes = list(contact_codes)
        if not codes:
            return {}

        try:
            api = self._api(api)
        except Exception as err:  # e.g. the token POST in CoreApi.__init__
            _logger.warning("Viktig kundinfo: could not reach OneCore: %s", err)
            return {}

        flags = {}
        for start in range(0, len(codes), CONTACT_BATCH_SIZE):
            chunk = codes[start : start + CONTACT_BATCH_SIZE]
            try:
                content = api.fetch_contacts_batch(chunk, timeout=LOOKUP_TIMEOUT)
            except Exception as err:
                _logger.warning(
                    "Viktig kundinfo: could not fetch %s contacts (from %s): %s",
                    len(chunk),
                    chunk[0],
                    err,
                )
                continue
            for contact in content or []:
                code = contact.get("contactCode")
                if not code:
                    continue
                communication = contact.get("communication") or {}
                flags[code] = bool(communication.get("specialAttention"))
        return flags

    def sync_special_attention(self, api=None):
        """Refresh special_attention on the tenants of every open request.

        The flag is snapshotted from the tenant payload when the case is
        created; without this it would never pick up a change made in Xpand
        afterwards. Returns the number of tenant records changed.
        """
        if not self.is_configured():
            _logger.info("Viktig kundinfo-sync skipped: onecore_base_url is not set")
            return 0

        tenants = self.open_requests().mapped("tenant_id")
        codes = sorted({t.contact_code for t in tenants if t.contact_code})
        if not codes:
            return 0

        flags = self.fetch_special_attention(codes, api=api)

        to_set, to_clear = [], []
        for tenant in tenants:
            desired = flags.get(tenant.contact_code)
            if desired is None:
                continue
            if desired and not tenant.special_attention:
                to_set.append(tenant.id)
            elif not desired and tenant.special_attention:
                to_clear.append(tenant.id)

        changed = self._apply(tenants, "special_attention", to_set, to_clear)
        _logger.info(
            "Viktig kundinfo-sync: %s codes asked, %s answered, %s set, " "%s cleared",
            len(codes),
            len(flags),
            len(to_set),
            len(to_clear),
        )
        return changed

    # ------------------------------------------------------------------
    # Kontraktsstatus (MIM-1954)
    # ------------------------------------------------------------------
    def fetch_lease_statuses(self, lease_ids, api=None):
        """leaseId -> raw lease dict, for the ids OneCore answered for.

        A chunk that fails is logged and skipped - like special attention's
        contact codes, each lease id stands on its own, so a partial answer
        is correct rather than dangerous.
        """
        ids = list(lease_ids)
        if not ids:
            return {}

        try:
            api = self._api(api)
        except Exception as err:  # e.g. the token POST in CoreApi.__init__
            _logger.warning("Kontraktsstatus: could not reach OneCore: %s", err)
            return {}

        leases = {}
        for start in range(0, len(ids), LEASE_BATCH_SIZE):
            chunk = ids[start : start + LEASE_BATCH_SIZE]
            try:
                content = api.fetch_leases_batch(chunk, timeout=LEASE_BATCH_TIMEOUT)
            except Exception as err:
                _logger.warning(
                    "Kontraktsstatus: could not fetch %s leases (from %s): %s",
                    len(chunk),
                    chunk[0],
                    err,
                )
                continue
            for lease in content or []:
                lease_id = lease.get("leaseId")
                if not lease_id:
                    continue
                leases[lease_id] = lease
        return leases

    def sync_lease_status(self, api=None):
        """Refresh kontraktsstatus and sista debiteringsdatum on the lease of
        every open request.

        A contract snapshotted as "Gällande" when the case was created can
        become "Uppsagt" or "Upphört" afterwards; without this the ärende
        keeps showing the stale status forever (MIM-1954). Unlike the two
        silent flag syncs above, a status change is logged in the ärende's
        chatter - a contract's status flipping while a case is open is worth
        a record, not just a quiet snapshot update. It is logged, not posted:
        a cron must not notify the followers. A last-debit-date-only change is
        not chatter-worthy on its own and is written silently.

        Each chunk is committed before the next is fetched, and no chunk is
        started that could run past the cron time limit: one transaction
        across every chunk's call would lose the whole run when the worker
        is killed. Returns the number of leases changed.
        """
        if not self.is_configured():
            _logger.info("Kontraktsstatus-sync skipped: onecore_base_url is not set")
            return 0

        requests = self.open_requests().filtered(
            lambda r: r.lease_id and r.lease_id.lease_id
        )
        requests_by_lease_id = {}
        for request in requests:
            requests_by_lease_id.setdefault(request.lease_id.lease_id, []).append(
                request
            )
        # Shuffled so that a run stopped at the time limit leaves different
        # leases for the next run, not always the same tail.
        lease_ids = list(requests_by_lease_id)
        random.shuffle(lease_ids)
        if not lease_ids:
            return 0

        try:
            api = self._api(api)
        except Exception as err:  # e.g. the token POST in CoreApi.__init__
            _logger.warning("Kontraktsstatus: could not reach OneCore: %s", err)
            return 0

        time_limit = _cron_time_limit()
        started = time.monotonic()
        changed = answered = 0
        for start in range(0, len(lease_ids), LEASE_BATCH_SIZE):
            if (
                start
                and time_limit
                and time.monotonic() - started + LEASE_BATCH_TIMEOUT > time_limit
            ):
                _logger.warning(
                    "Kontraktsstatus-sync stopped after %s of %s lease ids to stay "
                    "within the cron time limit (%ss); the rest wait for the next run",
                    start,
                    len(lease_ids),
                    time_limit,
                )
                break

            chunk = lease_ids[start : start + LEASE_BATCH_SIZE]
            fresh_by_id = self.fetch_lease_statuses(chunk, api=api)
            answered += len(fresh_by_id)
            for lease_id, fresh in fresh_by_id.items():
                for request in requests_by_lease_id.get(lease_id, []):
                    changed += self._apply_lease_status(request, fresh)
            # remaining=0: a re-run would start over from the first lease id,
            # so the cron must not loop this job when a run stops early.
            self.env["ir.cron"]._commit_progress(len(chunk), remaining=0)

        _logger.info(
            "Kontraktsstatus-sync: %s distinct lease ids, %s answered, %s changed",
            len(lease_ids),
            answered,
            changed,
        )
        return changed

    def _apply_lease_status(self, request, fresh):
        """Write a lease's fresh status and last debit date when they moved.
        Returns 1 when the lease changed, else 0."""
        lease = request.lease_id
        new_status = normalize_lease_status(fresh.get("status"))
        # "or False", not the bare parse: to_date returns None for a missing
        # lastDebitDate (the normal state of a Gällande contract), while an
        # empty stored Date reads back as False - and None != False, so without
        # this the guard below never short-circuits and every running contract
        # takes a no-op write() (which still bumps write_uid/write_date) on
        # every run.
        new_last_debit_date = fields.Date.to_date(fresh.get("lastDebitDate")) or False
        status_changed = new_status != lease.lease_status
        if not status_changed and new_last_debit_date == lease.last_debit_date:
            return 0

        old_label = LEASE_STATUS_LABELS.get(lease.lease_status)
        new_label = LEASE_STATUS_LABELS.get(new_status)

        lease.write({"lease_status": new_status, "last_debit_date": new_last_debit_date})
        if status_changed:
            request._message_log(
                body=Markup("%s: %s → %s")
                % (_("Kontraktsstatus"), escape(old_label), escape(new_label)),
            )
        return 1

    # ------------------------------------------------------------------
    # Missing tenant and "Ny hyresgäst"
    # ------------------------------------------------------------------
    def missing_tenant_requests(self):
        """Open requests on a rental property that have no lease and were not
        deliberately left vacant."""
        return (
            self.env["maintenance.request"]
            .sudo()
            .search(
                [
                    ("stage_id.done", "=", False),
                    ("archive", "=", False),
                    ("rental_property_id", "!=", False),
                    ("lease_id", "=", False),
                    ("manually_vacated", "=", False),
                ]
            )
        )

    def refetch_missing_tenants(self, api=None):
        """Ask OneCore for the lease and tenant of every request that lacks one.

        Each request is committed before the next is looked up, and none is
        started that could run past the cron time limit. An unreachable
        OneCore stops the run; any other failed lookup skips that request.
        Returns the number of requests that got a lease.
        """
        if not self.is_configured():
            _logger.info("Missing-tenant refetch skipped: onecore_base_url is not set")
            return 0

        candidates = self.missing_tenant_requests()
        # Shuffled so that a run stopped at the time limit leaves different
        # requests for the next run, not always the same tail.
        request_ids = list(candidates.ids)
        random.shuffle(request_ids)
        if not request_ids:
            return 0

        try:
            api = self._api(api)
        except requests.RequestException as err:  # the token POST
            _logger.warning("Missing-tenant refetch: could not reach OneCore: %s", err)
            return 0

        record_service = RecordManagementService(self.env)
        time_limit = _cron_time_limit()
        started = time.monotonic()
        attached = 0
        for index, record in enumerate(candidates.browse(request_ids)):
            # Two timeouts: one request takes several calls to OneCore.
            if (
                index
                and time_limit
                and time.monotonic() - started + 2 * core_api.DEFAULT_TIMEOUT
                > time_limit
            ):
                _logger.warning(
                    "Missing-tenant refetch stopped after %s of %s requests to stay "
                    "within the cron time limit (%ss); the rest wait for the next run",
                    index,
                    len(request_ids),
                    time_limit,
                )
                break

            try:
                with self.env.cr.savepoint():
                    attached += record_service.refetch_missing_tenant(record, api=api)
            except (requests.ConnectionError, requests.Timeout) as err:
                _logger.warning("Missing-tenant refetch stopped: %s", err)
                break
            # CoreApi raises OneCoreException when the lease search answers
            # with an HTTP error status.
            except (requests.RequestException, core_api.OneCoreException) as err:
                _logger.warning(
                    "Missing-tenant refetch failed for od-%s: %s", record.id, err
                )
            # Anything else, such as an unexpected payload or a user saving the
            # same request. Let through, it would fail the whole run, and Odoo
            # deactivates a cron that keeps failing.
            except Exception:
                _logger.exception("Missing-tenant refetch failed for od-%s", record.id)
            # remaining=0: a request OneCore has no lease for stays a
            # candidate, so the cron must not loop this job.
            self.env["ir.cron"]._commit_progress(1, remaining=0)

        _logger.info(
            "Missing-tenant refetch: %s candidates, %s got a lease",
            len(request_ids),
            attached,
        )
        return attached

    def expire_recently_added_tenants(self, now=None):
        """Clear "Ny hyresgäst" where the tenant has been attached for more than
        RECENTLY_ADDED_TENANT_DAYS full days, or is gone. Any stage, archived
        requests included. Returns the number cleared.

        Plain SQL on purpose: an ORM write would stamp write_uid/write_date,
        and "senast ändrad" must not move when a flag runs out.
        """
        now = now or fields.Datetime.now()
        cutoff = now - timedelta(days=RECENTLY_ADDED_TENANT_DAYS + 1)
        expired = (
            self.env["maintenance.request"]
            .sudo()
            .search(
                [
                    ("recently_added_tenant", "=", True),
                    "|",
                    ("tenant_id", "=", False),
                    ("tenant_id.create_date", "<=", cutoff),
                ]
            )
        )
        if not expired:
            return 0

        self.env.cr.execute(
            "UPDATE maintenance_request SET recently_added_tenant = false "
            "WHERE id IN %s",
            (tuple(expired.ids),),
        )
        self.env["maintenance.request"].invalidate_model(["recently_added_tenant"])
        _logger.info('"Ny hyresgäst" expired on %s requests', len(expired))
        return len(expired)
