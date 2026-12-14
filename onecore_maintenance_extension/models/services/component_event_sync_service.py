"""Outcomes on an ärende's components, sent to OneCore as component events.

A saved outcome only marks the row pending and triggers the sync cron, so no
HTTP call runs in the user's transaction. The cron sends each row with one
call, the event POST (the renewal POST for Förnyad, the replace process for
Utbytt), and commits after each row. A written model that core answers it
already replaced takes a second call, a read of that component, to check the
model's name. Core is idempotent on (sourceType,
sourceId, componentId, eventType), so sending a row again is safe.
"""

import logging
from datetime import timedelta

import pytz
import requests
from psycopg2.errors import SerializationFailure

from odoo import fields
from odoo.tools import mute_logger

from ....onecore_api import core_api
from .management_area_service import ManagementAreaService

_logger = logging.getLogger(__name__)

# The component event each outcome is sent as, keyed by the Odoo outcome.
# RENEWED goes to core's renewal route, which records it as REPLACED. REPLACED
# goes to core's replace process once the new model is known: picked by id,
# or written by name, which core creates (or reuses when the subtype already
# has a model of that name).
OUTCOME_EVENT_TYPES = {
    "REPAIRED": "REPAIRED",
    "REPLACED": "REPLACED",
    "REMEDIED": "REPAIRED",
    "RENEWED": "REPLACED",
    "NO_ACTION": "NO_ACTION",
}
RENEWED = "RENEWED"
REPLACED = "REPLACED"
SOURCE_TYPE = "WORK_ORDER"
OCCURRED_AT_TZ = pytz.timezone("Europe/Stockholm")

# (connect, read) seconds for each call made for a row: the POST, and the rare
# read that checks an already replaced written model. ROW_BUDGET counts only
# the POST: the read can make one run end later, well within
# limit_time_real_cron. A row is started only while the run has ROW_BUDGET
# left, as ir.cron._commit_progress reports it: what remains of the
# MIN_TIME_PER_JOB (10 s) window from the start of the run. With 5 s, rows
# start during the first half of every run. The short read timeout is safe
# because core is idempotent: an event it saved after Odoo gave up comes back
# as the same event on the retry. A token fetch (on a 401, or when none is
# stored) runs on CoreApi's own, longer timeout, which the budget doesn't
# cover; it can make one run end later, but still well within
# limit_time_real_cron.
SEND_TIMEOUT = (2, 3)
ROW_BUDGET = sum(SEND_TIMEOUT)
# A failed row is sent again once this long has passed since its last try, so
# a run never retries the rows it just tried. Shorter than the cron interval.
RETRY_AFTER = timedelta(minutes=10)
# Characters of core's error text kept in sync_error
MAX_CORE_ERROR = 300

# Failed rows and rows pending past the grace period are sent by the cron,
# and an administrator can send them again if that doesn't help
IF_IT_STAYS = "Kontakta en administratör om märket ligger kvar."
RETRY_LATER = f"Utfallet skickas igen automatiskt. {IF_IT_STAYS}"
SENT_LATER = f"Utfallet skickas automatiskt. {IF_IT_STAYS}"
CONTACT_ADMIN = (
    "Kontakta en administratör. När felet är rättat kan administratören skicka "
    "utfallet igen från ärendet."
)


class ComponentEventSyncService:
    """Sends queued component outcomes to OneCore and stores the result."""

    def __init__(self, env):
        self.env = env
        self._api = None

    @staticmethod
    def event_type(component):
        """The event type the component's outcome is sent as, or None. An
        Utbytt without the new model has nothing to send yet."""
        if component.outcome == REPLACED and not component._has_replacement_model():
            return None
        return OUTCOME_EVENT_TYPES.get(component.outcome)

    @staticmethod
    def status_text(component):
        """Why the component's outcome isn't in OneCore and what to do next,
        for the ärende's form: the stored error of a failed or rejected row,
        a line for an Utbytt without the new component's model, or a line for
        a row still waiting to be sent."""
        work_order = ComponentEventSyncService._work_order(component)
        name = component._summary_name()
        if component.outcome == REPLACED and not component._has_replacement_model():
            return (
                f"{work_order}: Ny komponent saknas för {name}. Bytet skickas till "
                "OneCore när den nya komponentens modell är angiven."
            )
        if component.sync_state in ("failed", "rejected") and component.sync_error:
            return component.sync_error
        if component.sync_state == "rejected":
            return (
                f"{work_order}: OneCore tog inte emot utfallet för {name}. "
                f"{CONTACT_ADMIN}"
            )
        if component.sync_state == "failed":
            return (
                f"{work_order}: Utfallet för {name} har inte kommit fram till "
                f"OneCore. {RETRY_LATER}"
            )
        return (
            f"{work_order}: Utfallet för {name} väntar på att skickas till "
            f"OneCore. {SENT_LATER}"
        )

    def sync_queued(self):
        """Send the pending rows, then the failed rows due for a retry, one
        row at a time. Returns the number of rows handled."""
        if not ManagementAreaService(self.env).is_configured():
            _logger.info("Component event sync skipped: onecore_base_url is not set")
            return 0
        Component = self.env["maintenance.request.component"].sudo()
        queue = self._queue(Component)
        if not queue:
            return 0

        Cron = self.env["ir.cron"]
        time_left = Cron._commit_progress(remaining=len(queue))
        handled = 0
        for component_id in queue:
            if time_left < ROW_BUDGET:
                _logger.info(
                    "Component event sync: out of time, %s rows left for the next run",
                    len(queue) - handled,
                )
                break
            # Browsed one at a time, so each row is read in its own transaction
            self._sync_one(Component.browse(component_id))
            handled += 1
            time_left = Cron._commit_progress(1)
        return handled

    def _queue(self, Component):
        """Ids of the rows to send: pending first, then failed rows not tried
        within RETRY_AFTER, least recently tried first. Rows on archived
        ärenden are included."""
        pending = Component.search([("sync_state", "=", "pending")], order="id")
        failed = Component.search(
            [
                ("sync_state", "=", "failed"),
                "|",
                ("sync_attempted_at", "=", False),
                ("sync_attempted_at", "<", fields.Datetime.now() - RETRY_AFTER),
            ],
            order="sync_attempted_at, id",
        )
        return pending.ids + failed.ids

    def _sync_one(self, component):
        # Deleted since the queue was read, e.g. with its ärende
        component = component.exists()
        if not component:
            return
        work_order = self._work_order(component)
        event_type = self.event_type(component)
        if not event_type:
            # Queued by hand with an outcome that isn't sent from here
            self._store(component, {"sync_state": False}, work_order, "cleared")
            return
        payload, error = self._payload(component, event_type, work_order)
        if error:
            values = {"sync_state": "rejected", "sync_error": error}
            status = "rejected before sending"
        elif component.outcome == RENEWED:
            del payload["eventType"]
            payload["ncsCode"] = component.renewal_ncs_code or None
            payload["subtypeId"] = component.renewal_subtype_id or None
            values, status = self._send(
                component, payload, work_order, self._core_renew, _renewal_result
            )
        elif component.outcome == REPLACED:
            values, status = self._send(
                component,
                self._replacement_payload(component, payload),
                work_order,
                self._core_replace,
                lambda body: _replacement_result(
                    body, component, work_order, self._component_model_name
                ),
            )
        else:
            values, status = self._send(component, payload, work_order)
        values["sync_attempted_at"] = fields.Datetime.now()
        self._store(component, values, work_order, status)

    @staticmethod
    def _work_order(component):
        # Imported here: the wizard module imports this package
        from ..maintenance_time_report_wizard import WORK_ORDER_PREFIX

        return f"{WORK_ORDER_PREFIX}{component.maintenance_request_id.id}"

    def _core(self):
        """The CoreApi client, made on first use. Making it can fetch a token,
        so call this where requests.RequestException is handled."""
        if self._api is None:
            self._api = core_api.CoreApi(self.env)
        return self._api

    def _component_model_name(self, component_id):
        """The model name of a component in OneCore, "" when it has none."""
        component = self._core().fetch_component(component_id, timeout=SEND_TIMEOUT)
        model = component.get("model") if isinstance(component, dict) else None
        name = model.get("modelName") if isinstance(model, dict) else None
        return name.strip() if isinstance(name, str) else ""

    @staticmethod
    def _payload(component, event_type, work_order):
        """(payload, None), or (None, error) when the row can't be sent."""
        name = component._summary_name()
        actor = (component.outcome_user_id.login or "").strip()
        if not actor:
            return None, (
                f"{work_order}: Utfallet för {name} saknar vem som registrerade det "
                f"och kan inte skickas till OneCore. {CONTACT_ADMIN}"
            )
        moment = (
            component.maintenance_request_id.performed_date
            or component.outcome_recorded_at
        )
        if not moment:
            return None, (
                f"{work_order}: Utfallet för {name} saknar datum och kan inte "
                f"skickas till OneCore. {CONTACT_ADMIN}"
            )
        occurred_at = pytz.utc.localize(moment).astimezone(OCCURRED_AT_TZ).date()
        return {
            "eventType": event_type,
            "occurredAt": occurred_at.isoformat(),
            "sourceType": SOURCE_TYPE,
            "sourceId": work_order,
            "actor": actor,
            "note": component.outcome_note or None,
        }, None

    @staticmethod
    def _replacement_payload(component, payload):
        """The replace process's payload from the event payload: the old
        component, the new one's model and serial number, and its
        installation date. A written model is sent by name with its
        manufacturer, prices and warranty, and without a modelId key. Core
        takes no note."""
        payload = {
            key: value
            for key, value in payload.items()
            if key not in ("eventType", "occurredAt", "note")
        }
        installation_date = component.replacement_installation_date
        replacement = {
            "componentId": component.onecore_component_id,
            **payload,
            "installationDate": installation_date.isoformat() if installation_date else None,
            "serialNumber": (component.replacement_serial_number or "").strip() or None,
        }
        if component._is_new_replacement_model():
            return {
                **replacement,
                "modelName": component.replacement_model_name,
                "manufacturer": component.replacement_manufacturer,
                "currentPrice": float(component.replacement_price),
                "currentInstallPrice": float(component.replacement_install_price),
                "modelWarrantyMonths": int(component.replacement_warranty_months),
            }
        return {**replacement, "modelId": component.replacement_model_id}

    def _core_create_event(self, component_id, payload):
        return self._core().create_component_event(
            component_id, payload, timeout=SEND_TIMEOUT
        )

    def _core_renew(self, component_id, payload):
        return self._core().renew_component(component_id, payload, timeout=SEND_TIMEOUT)

    def _core_replace(self, component_id, payload):
        return self._core().replace_component(payload, timeout=SEND_TIMEOUT)

    def _send(self, component, payload, work_order, post=None, result_of=None):
        """POST the event, the renewal for Förnyad or the replacement for
        Utbytt. result_of(body) gives the values to store from core's answer,
        with a sync_state when the answer isn't taken as synced, or None when
        it lacks them. Returns (values to store, status for the log)."""
        post = post or self._core_create_event
        result_of = result_of or _event_result
        try:
            response = post(component.onecore_component_id, payload)
        except requests.RequestException as err:
            return {
                "sync_state": "failed",
                "sync_error": f"{work_order}: OneCore svarade inte. {RETRY_LATER}",
            }, f"failed ({type(err).__name__})"

        status_code = response.status_code
        body = self._json(response)
        if status_code in (200, 201):
            result = result_of(body)
            if result:
                values = {"sync_state": "synced", **result}
                return values, f"{values['sync_state']} (HTTP {status_code})"
            return {
                "sync_state": "failed",
                "sync_error": (
                    f"{work_order}: OneCore bekräftade inte utfallet "
                    f"(HTTP {status_code} utan id). {RETRY_LATER}"
                ),
            }, f"failed (HTTP {status_code} without content.id)"
        # Only core's own answer, which is JSON, rejects the event: a 400 for
        # an event core won't take, a 404 for a component it doesn't have, a
        # 409 for an event that conflicts with a later one. A 404 without
        # JSON comes from a core that lacks the route and is retried, as is
        # every other answer.
        if status_code in (400, 404, 409) and isinstance(body, dict):
            core_error = self._core_error(body, status_code)
            return {
                "sync_state": "rejected",
                "sync_error": (
                    f"{work_order}: OneCore tog inte emot utfallet för "
                    f"{component._summary_name()}: {core_error}. {CONTACT_ADMIN}"
                ),
            }, f"rejected (HTTP {status_code}: {core_error})"
        return {
            "sync_state": "failed",
            "sync_error": (
                f"{work_order}: OneCore kunde inte spara utfallet "
                f"(HTTP {status_code}). {RETRY_LATER}"
            ),
        }, f"failed (HTTP {status_code})"

    @staticmethod
    def _json(response):
        try:
            return response.json()
        except ValueError:
            return None

    @staticmethod
    def _core_error(body, status_code):
        """Core's error, a string or a list of zod issues, as one line, with
        core's reason after it when there is one."""
        error = body.get("error")
        if isinstance(error, list):
            error = "; ".join(_issue_text(issue) for issue in error)
        error = str(error or "").strip() or f"HTTP {status_code}"
        reason = body.get("reason")
        if isinstance(reason, str) and reason.strip():
            error = f"{error}: {reason.strip()}"
        return error[:MAX_CORE_ERROR]

    def _store(self, component, values, work_order, status):
        """Write the result. A change or deletion another transaction
        committed during the send fails the write as a serialization failure
        (the cron's transaction is REPEATABLE READ), which leaves the row as
        that transaction left it."""
        values = {
            "sync_error": False,
            "core_event_id": False,
            "replacement_component_id": False,
            "sync_attempted_at": False,
            **values,
        }
        try:
            with mute_logger("odoo.sql_db"), self.env.cr.savepoint():
                component.write(values)
        except SerializationFailure:
            _logger.info(
                "Component event sync: row %s (%s) changed concurrently; "
                "result not stored",
                component.id,
                work_order,
            )
            return
        log = _logger.warning if values["sync_state"] in ("failed", "rejected") else _logger.info
        log("Component event sync: row %s (%s) %s", component.id, work_order, status)


def _event_id(body):
    """content.id of an event answer, or None."""
    content = body.get("content") if isinstance(body, dict) else None
    event_id = content.get("id") if isinstance(content, dict) else None
    return event_id if event_id and isinstance(event_id, str) else None


def _event_result(body):
    """The values to store from an event answer, or None."""
    event_id = _event_id(body)
    return {"core_event_id": event_id} if event_id else None


def _renewal_result(body):
    """The values to store from a renewal answer (content.event.id), or
    None."""
    content = body.get("content") if isinstance(body, dict) else None
    if not isinstance(content, dict):
        return None
    return _event_result({"content": content.get("event")})


def _replacement_result(body, row, work_order, model_name_of):
    """The values to store from a replacement answer: the REPLACED event's
    id and the new component's id, or None when either is missing. A new
    component of another model than the row asks for (a replacement core
    made earlier for the same ärende) is not ours: rejected. A written model
    has no id, so an earlier replacement is compared by model name, read with
    model_name_of(component_id); failed, and retried, when it can't be."""
    content = body.get("content") if isinstance(body, dict) else None
    if not isinstance(content, dict):
        return None
    events = content.get("events")
    replaced = events.get("replaced") if isinstance(events, dict) else None
    event_id = _event_id({"content": replaced})
    component = content.get("component")
    component_id = component.get("id") if isinstance(component, dict) else None
    if not event_id or not component_id or not isinstance(component_id, str):
        return None
    model_id = component.get("modelId")
    wanted = row.replacement_model_id or ""
    if (
        wanted
        and isinstance(model_id, str)
        and model_id.casefold() != wanted.casefold()
    ):
        return {
            "sync_state": "rejected",
            "sync_error": (
                f"{work_order}: OneCore har redan bytt {row._summary_name()} mot "
                f"en komponent av modellen {model_id}, inte modellen {wanted} som "
                "är angiven i ärendet. Kontakta en administratör."
            ),
        }
    if not row.replacement_model_id and content.get("alreadyApplied"):
        try:
            applied = model_name_of(component_id)
        except requests.RequestException:
            applied = ""
        if not applied:
            return {
                "sync_state": "failed",
                "sync_error": (
                    f"{work_order}: {row._summary_name()} är redan utbytt i OneCore, "
                    f"men den nya modellen kunde inte kontrolleras. {RETRY_LATER}"
                ),
            }
        wanted = row.replacement_model_name
        if applied.casefold() != wanted.casefold():
            return {
                "sync_state": "rejected",
                "sync_error": (
                    f"{work_order}: OneCore har redan bytt {row._summary_name()} mot "
                    f"en komponent av modellen {applied}, inte modellen {wanted} som "
                    "är angiven i ärendet. Kontakta en administratör."
                ),
            }
    return {"core_event_id": event_id, "replacement_component_id": component_id}


def _issue_text(issue):
    """'actor: String must contain at least 1 character(s)' from a zod issue."""
    if not isinstance(issue, dict):
        return str(issue)
    path = ".".join(str(part) for part in issue.get("path") or [])
    message = str(issue.get("message") or "")
    return f"{path}: {message}" if path else message
