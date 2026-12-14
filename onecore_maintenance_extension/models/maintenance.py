import urllib.parse
import uuid
import logging
import json
import re
import time
from datetime import date

import requests

from markupsafe import Markup
from psycopg2.errors import UniqueViolation
from odoo import api, fields, models, _
from odoo.exceptions import AccessError, UserError
from odoo.tools import mute_logger

from ...onecore_api import core_api
from .handlers import HandlerFactory, BaseMaintenanceHandler
from .utils import validators
from .maintenance_time_report_wizard import WORK_ORDER_PREFIX
from .services import (
    FieldChangeTracker,
    RecordManagementService,
    FormFieldService,
    ExternalContractorService,
    MaintenanceStageManager,
    ManagementAreaService,
    ComponentOneCoreService,
    ComponentEventSyncService,
)
from .constants import (
    COMPONENT_SOURCE_KINDS,
    FORM_STATE_BY_SPACE,
    SORTED_SPACES,
    SEARCH_TYPES,
    PRIORITY_OPTIONS,
    CREATION_ORIGINS,
    FORM_STATES,
    COMPONENT_SYNC_GRACE,
)
from .mixins import (
    SearchFieldsMixin,
    PropertyFieldsMixin,
    BuildingFieldsMixin,
    StaircaseFieldsMixin,
    RentalPropertyFieldsMixin,
    MaintenanceUnitFieldsMixin,
    TenantFieldsMixin,
    LeaseFieldsMixin,
    ParkingSpaceFieldsMixin,
    FacilityFieldsMixin,
)

_logger = logging.getLogger(__name__)

# components.ncsCode in OneCore is NVARCHAR(15)
RENEWAL_NCS_MAX = 15
RENEWAL_OPTIONS_TIMEOUT = (2, 5)
ACTION_OPTIONS_TIMEOUT = (2, 3)
REPLACEMENT_OPTIONS_TIMEOUT = (2, 5)
REPLACEMENT_MODEL_LIMIT = 10
# The Ny komponent step's installation date
REPLACEMENT_DATE_PATTERN = re.compile(r"\d{4}-\d{2}-\d{2}")

# Per-worker cache so the pest control badge doesn't trigger a OneCore call on
# every form read (web_save re-reads included). Worst-case staleness = TTL.
PEST_CONTROL_CACHE_TTL = 300  # seconds
_pest_control_cache = {}  # rental_id -> (expires_at_monotonic, bool)

# Why OneCore component ids got no row on an ärende: the text for the log and
# the chatter note, where {components} is e.g. "2 komponenter"
UNLINKED_COMPONENT_REASONS = {
    "no_room_grid": (
        "space has no room grid",
        "{components} kunde inte kopplas till ärendet eftersom dess Utrymme inte har "
        "Rum och komponenter.",
    ),
    "no_source_object": (
        "no OneCore object id",
        "{components} kunde inte kopplas till ärendet eftersom ärendet saknar ett "
        "objekt med id i OneCore.",
    ),
    "onecore_down": (
        "OneCore didn't return the rooms",
        "{components} kunde inte kopplas till ärendet eftersom OneCore inte svarade. "
        "Försök igen senare under Rum och komponenter.",
    ),
    "rooms_not_loaded": (
        "not in the rooms that loaded; some rooms failed to load",
        "{components} kunde inte kopplas till ärendet eftersom alla rum inte kunde "
        "hämtas från OneCore. Försök igen senare under Rum och komponenter.",
    ),
    "not_found": (
        "not found in OneCore",
        "{components} hittades inte i OneCore och kunde inte kopplas till ärendet. "
        "Välj rätt komponenter under Rum och komponenter.",
    ),
}

# Why a Mina sidor fault report's equipment code ticked no components: the
# text for the log and the chatter note
UNMATCHED_EQUIPMENT_REASONS = {
    "onecore_down": (
        "OneCore didn't return the rooms",
        "Felanmälans komponenter kunde inte förbockas eftersom OneCore inte svarade. "
        "Välj dem under Rum och komponenter.",
    ),
    "rooms_not_loaded": (
        "no match in the rooms that loaded; some rooms failed to load",
        "Felanmälans komponenter kunde inte förbockas eftersom alla rum inte kunde "
        "hämtas från OneCore. Välj dem under Rum och komponenter.",
    ),
}

# Where a saved ärende holds the OneCore id of each component source kind
COMPONENT_SOURCE_ID_PATHS = {
    "rental": "rental_property_id.rental_property_id",
    "unit": "maintenance_unit_id.property_object_id",
    "facility": "facility_id.facility_id",
}


class OneCoreMaintenanceRequest(
    SearchFieldsMixin,
    PropertyFieldsMixin,
    BuildingFieldsMixin,
    StaircaseFieldsMixin,
    RentalPropertyFieldsMixin,
    MaintenanceUnitFieldsMixin,
    TenantFieldsMixin,
    LeaseFieldsMixin,
    ParkingSpaceFieldsMixin,
    FacilityFieldsMixin,
    models.Model,
):
    _inherit = "maintenance.request"
    _order = "recently_added_tenant desc, request_date desc"
    _unaccent = True

    # ============================================================================
    # CORE FIELDS
    # ============================================================================

    uuid = fields.Char(
        string="UUID", default=lambda self: str(uuid.uuid4()), readonly=True, copy=False
    )

    # ============================================================================
    # REQUEST CONFIGURATION
    # ============================================================================

    maintenance_request_category_id = fields.Many2one(
        "maintenance.request.category",
        string="Ärendekategori",
        required=True,
        store=True,
    )
    start_date = fields.Date("Startdatum", store=True)
    performed_date = fields.Datetime("Utförd datum", store=True, readonly=True)
    closed_date = fields.Datetime("Avslutad datum", store=True, readonly=True)
    returned_date = fields.Datetime("Återsänd datum", store=True, readonly=True)
    hidden_from_my_pages = fields.Boolean(
        "Dold från Mimer.nu", store=True, default=False
    )

    has_loan_product = fields.Boolean(
        "Låneprodukt utlämnad",
        store=True,
        default=False,
        help="Indikerar om en låneprodukt har lämnats ut till kunden",
    )
    loan_product_details = fields.Char(
        "Detaljer låneprodukt",
        store=True,
        help="Beskrivning av vilken produkt som lämnats ut",
    )

    space_caption = fields.Selection(
        selection=SORTED_SPACES,
        string="Utrymme",
        store=True,
        required=True,
    )
    equipment_code = fields.Char("Utrustningskod", store=True, readonly=True)
    master_key = fields.Boolean("Huvudnyckel", store=True)

    priority_expanded = fields.Selection(
        PRIORITY_OPTIONS,
        string="Prioritet",
        store=True,
    )
    due_date = fields.Date(
        "Förfallodatum",
        compute="_compute_due_date",
        inverse="_inverse_due_date",
        store=True,
        readonly=False,
    )
    creation_origin = fields.Selection(
        CREATION_ORIGINS,
        string="Skapad från",
        default="internal",
        store=True,
    )

    # ============================================================================
    # MIMER.NU INTEGRATION FIELDS
    # ============================================================================

    pet = fields.Char("Husdjur", store=True)
    call_between = fields.Char("Nås mellan", store=True)
    hearing_impaired = fields.Boolean("Hörselnedsättning", store=True)
    space_code = fields.Char("Utrymmeskod", store=True)

    # ============================================================================
    # COMPUTED FIELDS
    # ============================================================================

    today_date = fields.Date(string="Today", compute="_compute_today_date", store=False)
    schedule_date_date = fields.Date(
        string="Planerat utförandedatum",
        compute="_compute_schedule_date_date",
        store=False,
    )
    schedule_date_after_due_date = fields.Boolean(
        string="Planerat utförandedatum efter förfallodatum",
        compute="_compute_schedule_date_after_due_date",
        store=False,
    )
    new_mimer_notification = fields.Boolean(
        string="New Mimer Message",
        compute="_compute_new_mimer_notification",
        store=False,
    )
    supplier_dialog_ack_at = fields.Datetime(
        string="Mimer har bekräftat att de läst meddelandet",
        help="Senaste tidpunkt en Mimer-handläggare kvitterade entreprenörens noteringar.",
    )
    internal_dialog_ack_at = fields.Datetime(
        string="Leverantören bekräftar att de läst meddelandet",
        help="Senaste tidpunkt en entreprenör kvitterade Mimers noteringar.",
    )
    has_unread_supplier_dialog = fields.Boolean(
        string="Olästa meddelanden från leverantör",
        compute="_compute_dialog_indicators",
        store=False,
    )
    has_unread_internal_dialog = fields.Boolean(
        string="Olästa meddelanden från Mimer",
        compute="_compute_dialog_indicators",
        store=False,
    )
    master_key_changed_at = fields.Datetime(
        string="Huvudnyckel senast ändrad",
        help="Sätts automatiskt när fältet Huvudnyckel ändras efter att ärendet skapats.",
    )
    master_key_ack_at = fields.Datetime(
        string="Huvudnyckeländring kvitterad",
        help="Senaste tidpunkt någon kvitterade ändring av huvudnyckel. Delas av alla användare som har tillgång till ärendet.",
    )
    has_unread_master_key_change = fields.Boolean(
        string="Okvitterad huvudnyckeländring",
        compute="_compute_has_unread_master_key_change",
        store=False,
    )
    # Form-view only. Adding this to tree/kanban would fire one API call per row.
    requires_pest_control = fields.Boolean(
        string="Spärr skadedjur",
        compute="_compute_requires_pest_control",
        store=False,
    )
    floor_plan_image_url = fields.Char(
        store=False, readonly=True, compute="_compute_floor_plan"
    )
    form_state = fields.Selection(FORM_STATES, compute="_compute_form_state")

    # ============================================================================
    # COMPONENTS — rooms and components the ärende concerns
    # ============================================================================

    component_ids = fields.One2many(
        "maintenance.request.component", "maintenance_request_id", string="Komponenter"
    )
    # Where the room grid loads components from, also on a new, unsaved
    # ärende. False hides the grid.
    component_source_kind = fields.Selection(
        COMPONENT_SOURCE_KINDS, compute="_compute_component_source", store=False
    )
    # The source object's OneCore id: the rental id, the maintenance unit's
    # property_object_id or the facility's facility_id. Empty for a unit or
    # facility stored before those ids were, which shows the empty state.
    component_source_id = fields.Char(compute="_compute_component_source", store=False)
    # The card name for a maintenance unit, which has no rooms of its own
    component_source_name = fields.Char(
        compute="_compute_component_source", store=False
    )
    # Shows the "Markera som utförd" button: only on ärenden with components
    can_mark_done = fields.Boolean(compute="_compute_can_mark_done", store=False)
    # Badge "Komponent ej synkad": an outcome that isn't in OneCore's component
    # history. Not stored, because it depends on the time. Computed as
    # superuser, so a row hidden from the user still shows the badge.
    component_sync_pending = fields.Boolean(
        string="Komponent ej synkad",
        compute="_compute_component_sync_pending",
        compute_sudo=True,
        store=False,
    )
    # Under the badge on the form: one line per component behind it, with
    # what to do next
    component_sync_message = fields.Text(
        string="Komponenter som inte är synkade",
        compute="_compute_component_sync_pending",
        compute_sudo=True,
        store=False,
    )

    # ============================================================================
    # MANAGEMENT AREA — distrikt / kvartersvärdsområde (OneCore snapshot)
    # ============================================================================
    # Written on the write path only (create, "Tilldela resursgrupp", backfill
    # cron) by ManagementAreaService — never computed on read (MIM-1869).
    # kvv_area_name can be empty in OneCore and captions are not unique:
    # group and pair on the codes, show the names as labels.
    kvv_area_code = fields.Char("Kvartersvärdsområde (kod)", readonly=True)
    kvv_area_name = fields.Char("Kvartersvärdsområde (namn)", readonly=True)
    kvv_area_display = fields.Char(
        "Kvartersvärdsområde", compute="_compute_kvv_area_display"
    )
    cost_center_code = fields.Char("Distrikt (kod)", readonly=True)
    cost_center_name = fields.Char("Distrikt (namn)", readonly=True)
    cost_center_display = fields.Char(
        "Tillhör distrikt", compute="_compute_cost_center_display"
    )
    district_manager = fields.Char(
        "Distriktschef",
        compute="_compute_district_manager",
        help="Kontakta i första hand ärendets resurs.",
    )
    # Deliberately NOT stored on the request: resolved from the local
    # maintenance.kvv.area master (cron-synced), so vikarie/steward changes in
    # OneCore show up everywhere without touching requests. DB-only compute.
    kvv_area_responsible = fields.Char(
        "Nuvarande kvartersvärd",
        compute="_compute_kvv_area_responsible",
        # Escalation ladder: resurs -> kvartersvärd -> distriktschef. The
        # kvartersvärd is not the one handling the request, so say who is.
        # Defined on the field, not in the view: it applies to all six
        # Objektsinformation groups and the list column at once.
        help="Kontakta i första hand ärendets resurs.",
    )
    management_area_lookup_at = fields.Datetime(
        "Distrikt uppslaget",
        readonly=True,
        help="Senaste lyckade uppslag av distrikt/kvartersvärdsområde i OneCore "
        "(även när fastigheten saknar koppling). Tomt = aldrig uppslaget eller "
        "misslyckat — backfill-jobbet försöker igen.",
    )

    # ============================================================================
    # PERMISSION FIELDS
    # ============================================================================

    maintenance_team_domain = fields.Binary(
        string="Maintenance team domain", compute="_compute_maintenance_team_domain"
    )
    restricted_external = fields.Boolean(
        string="Restricted external contractors", compute="_compute_restricted_external"
    )
    user_is_external_contractor = fields.Boolean(
        string="User is external contractor",
        compute="_compute_user_is_external_contractor",
    )

    # ============================================================================
    # HELPER METHODS
    # ============================================================================

    def get_core_api(self):
        return core_api.CoreApi(self.env)

    @api.depends("kvv_area_code", "kvv_area_name")
    def _compute_kvv_area_display(self):
        # MIM-1967: the code is what users work with ("61112"). OneCore's
        # captions are not unique (61111/61112 share one) and grouping already
        # runs on the code, so showing the code keeps display and grouping
        # consistent. Name is kept as a fallback only.
        for record in self:
            record.kvv_area_display = (
                record.kvv_area_code or record.kvv_area_name or False
            )

    @api.depends("cost_center_code", "cost_center_name")
    def _compute_cost_center_display(self):
        # Same format as property-tree's dropdown: "61110 - Distrikt Mitt"
        for record in self:
            if record.cost_center_code and record.cost_center_name:
                record.cost_center_display = (
                    f"{record.cost_center_code} - {record.cost_center_name}"
                )
            else:
                record.cost_center_display = (
                    record.cost_center_code or record.cost_center_name or False
                )

    @api.depends("cost_center_code")
    def _compute_district_manager(self):
        """Escalation step 3, from the nightly-synced cost-center master.

        Hidden when OneCore has no chef for the district — an empty row would
        be worse than none. Batched, like the kvartersvärd."""
        codes = {record.cost_center_code for record in self if record.cost_center_code}
        by_code = {}
        if codes:
            districts = self.env["maintenance.cost.center"].sudo().search(
                [("code", "in", list(codes))]
            )
            by_code = {district.code: district for district in districts}
        for record in self:
            district = by_code.get(record.cost_center_code)
            lead = district.lead_name if district else False
            deputy = district.deputy_name if district else False
            if lead and deputy and lead != deputy:
                record.district_manager = f"{lead} (bitr. {deputy})"
            elif lead:
                # Mimer Student has no deputy, and test data can point both
                # roles at the same person — show the name once either way
                record.district_manager = lead
            elif deputy:
                record.district_manager = f"{deputy} (bitr.)"
            else:
                record.district_manager = False

    @api.depends("kvv_area_code")
    def _compute_kvv_area_responsible(self):
        # One batched lookup in the local master — no HTTP on read (MIM-1869)
        codes = {record.kvv_area_code for record in self if record.kvv_area_code}
        by_code = {}
        if codes:
            areas = self.env["maintenance.kvv.area"].sudo().search(
                [("code", "in", list(codes))]
            )
            by_code = {area.code: area.responsible_name for area in areas}
        for record in self:
            if record.kvv_area_code not in by_code:
                # No master row: the sync has not run yet (fresh install, or
                # OneCore was down at 03:00). Hide the row rather than claim
                # the area has no steward.
                record.kvv_area_responsible = False
            else:
                # "–" when the area is known but has no steward right now
                record.kvv_area_responsible = by_code[record.kvv_area_code] or "–"

    # ============================================================================
    # COMPUTED FIELD METHODS
    # ============================================================================

    @api.depends(
        "space_caption",
    )
    def _compute_form_state(self):
        for record in self:
            record.form_state = FORM_STATE_BY_SPACE.get(
                record.space_caption, "rental-property"
            )

    @api.depends("rental_property_id", "rental_property_option_id", "space_caption")
    def _compute_floor_plan(self):
        # No HTTP here: the browser loads the image via the image_viewer widget.
        for record in self:
            id = (
                record.rental_property_id
                if record.rental_property_id
                else record.rental_property_option_id
            )

            if id and record.space_caption == "Lägenhet":
                record.floor_plan_image_url = (
                    f"https://pub.mimer.nu/bofaktablad/bofaktablad/{id.name}.jpg"
                )
            else:
                record.floor_plan_image_url = False

    @api.depends(
        "space_caption",
        "rental_property_id",
        "rental_property_option_id",
        "maintenance_unit_id",
        "maintenance_unit_option_id",
        "facility_id",
        "facility_option_id",
    )
    def _compute_component_source(self):
        # No HTTP here: the browser loads rooms and components via the
        # room_components widget.
        for record in self:
            kind = record._component_source_kind_for(record.space_caption)
            # The form's own link first: one picked there is stored on save.
            # Without one, a saved ärende shows its stored object and a new
            # one the selected search hit, which only create() stores. On a
            # saved ärende a hit empties the form's link (FormFieldService
            # assigns the hit's name to the many2one). That looks the same as
            # a link the user cleared, so both show the stored object until
            # the ärende is saved.
            stored = record._origin
            hits = record.browse() if stored else record
            source_id = source_name = False
            if kind == "rental":
                rental = record.rental_property_id or stored.rental_property_id
                source_id = (
                    rental.rental_property_id or hits.rental_property_option_id.name
                )
            elif kind == "unit":
                # One unit for both, so the id and the name always match
                unit = (
                    record.maintenance_unit_id
                    or stored.maintenance_unit_id
                    or hits.maintenance_unit_option_id
                )
                source_id = unit.property_object_id
                source_name = unit.name
            elif kind == "facility":
                facility = (
                    record.facility_id or stored.facility_id or hits.facility_option_id
                )
                source_id = facility.facility_id
            record.component_source_kind = kind
            record.component_source_id = source_id or False
            record.component_source_name = source_name or False

    @api.depends("component_source_kind", "stage_id", "archive", "component_ids")
    def _compute_can_mark_done(self):
        stage_manager = MaintenanceStageManager(self.env)
        done_stage = stage_manager.done_stage()
        closed_stages = stage_manager.restricted_stages()
        for record in self:
            # _origin: in an onchange the record itself has no id yet
            record.can_mark_done = bool(
                done_stage
                and record._origin.id
                and record._has_component_picker()
                and record.component_ids
                and not record.archive
                and record.stage_id not in closed_stages
            )

    @api.depends(
        "component_ids.sync_state",
        "component_ids.sync_error",
        "component_ids.write_date",
        "component_ids.outcome",
        "component_ids.replacement_model_id",
        "component_ids.replacement_model_name",
    )
    def _compute_component_sync_pending(self):
        lines = {}
        for row in self._unsynced_component_rows() | self._missing_replacement_rows():
            lines.setdefault(row.maintenance_request_id.id, []).append(
                ComponentEventSyncService.status_text(row)
            )
        for record in self:
            record_lines = lines.get(record._origin.id)
            record.component_sync_pending = bool(record_lines)
            record.component_sync_message = (
                "\n".join(record_lines) if record_lines else False
            )

    def _unsynced_component_rows(self):
        """The component rows behind the badge "Komponent ej synkad", as
        superuser: failed or rejected, or still pending after the grace
        period, so the badge doesn't show while the cron sends them.
        Searched rather than read through component_ids, whose cache is
        shared with the user's env, where record rules hide rows."""
        Component = self.env["maintenance.request.component"].sudo()
        request_ids = self._origin.ids
        if not request_ids:
            return Component
        overdue = fields.Datetime.now() - COMPONENT_SYNC_GRACE
        return Component.search(
            [
                ("maintenance_request_id", "in", request_ids),
                "|",
                ("sync_state", "in", ("failed", "rejected")),
                "&",
                ("sync_state", "=", "pending"),
                ("write_date", "<", overdue),
            ]
        )

    def _missing_replacement_rows(self):
        """The Utbytt rows without the new component's model, picked or
        written, as superuser: they can't be sent to OneCore until the model
        is set, so they count in the badge "Komponent ej synkad" from the
        start."""
        Component = self.env["maintenance.request.component"].sudo()
        request_ids = self._origin.ids
        if not request_ids:
            return Component
        return Component.search(
            [
                ("maintenance_request_id", "in", request_ids),
                ("outcome", "=", "REPLACED"),
                ("replacement_model_id", "=", False),
                ("replacement_model_name", "=", False),
            ]
        )

    def action_resend_component_outcomes(self):
        """For an administrator, once the reason is fixed: put the component
        outcomes behind the badge "Komponent ej synkad" back in the queue to
        OneCore and run the sync cron."""
        self.check_access("write")
        work_orders = ", ".join(f"{WORK_ORDER_PREFIX}{record.id}" for record in self)
        if not self.env.user.has_group("base.group_system"):
            raise AccessError(
                f"{work_orders}: Bara en administratör kan skicka utfall till "
                "OneCore igen. Kontakta en administratör."
            )
        rows = self._unsynced_component_rows()
        if not rows:
            raise UserError(
                f"{work_orders}: Alla utfall har kommit fram till OneCore eller "
                "väntar på att skickas. Ladda om sidan."
            )
        rows._queue_again()
        _logger.info(
            "Component outcomes of %s queued again by user %s",
            work_orders,
            self.env.uid,
        )
        return self._notification_and_reload(
            "Skicka igen",
            f"{work_orders}: Utfallen skickas till OneCore igen.",
            "success",
        )

    @api.depends("recently_added_tenant")
    def _compute_empty_tenant(self):
        record_service = RecordManagementService(self.env)
        for record in self:
            record_service.handle_empty_tenant_logic(record)

    @api.depends("rental_property_id", "rental_property_option_id")
    def _compute_requires_pest_control(self):
        api = None
        for record in self:
            rental_id = None
            if record.rental_property_id:
                rental_id = record.rental_property_id.rental_property_id
            elif record.rental_property_option_id:
                rental_id = record.rental_property_option_id.name

            if not rental_id:
                record.requires_pest_control = False
                continue

            cached = _pest_control_cache.get(rental_id)
            if cached and time.monotonic() < cached[0]:
                record.requires_pest_control = cached[1]
                continue

            try:
                if api is None:
                    api = record.get_core_api()
                data = api.fetch_residence(rental_id, timeout=5)
                blocks = (data or {}).get("propertyObject", {}).get("rentalBlocks") or []
                value = any(
                    (b or {}).get("blockReason") == "SKADEDJUR" for b in blocks
                )
                _pest_control_cache[rental_id] = (
                    time.monotonic() + PEST_CONTROL_CACHE_TTL,
                    value,
                )
                record.requires_pest_control = value
            except Exception as err:
                _logger.warning(
                    "Could not fetch pest control status for rental_id %s: %s",
                    rental_id,
                    err,
                )
                record.requires_pest_control = False

    @api.depends(
        "message_ids.notification_ids.is_read",
        "message_ids.notification_ids.notification_type",
    )
    def _compute_new_mimer_notification(self):
        # Batched: one mail.notification search for the whole recordset.
        # The previous per-record loop fired ~2 queries per card and
        # dominated the kanban web_read_group cost.
        if not self:
            return
        notifications = self.env["mail.notification"].search(
            [
                ("mail_message_id.model", "=", "maintenance.request"),
                ("mail_message_id.res_id", "in", self.ids),
                ("res_partner_id", "=", self.env.user.partner_id.id),
                ("is_read", "!=", True),
                ("notification_type", "=", "inbox"),
                (
                    "mail_message_id.author_id.user_ids.login",
                    "=",
                    "odoo@mimer.nu",
                ),
            ]
        )
        flagged_ids = set(notifications.mail_message_id.mapped("res_id"))
        for record in self:
            record.new_mimer_notification = record.id in flagged_ids

    @api.depends(
        "message_ids.date",
        "message_ids.author_id",
        "message_ids.message_type",
        "message_ids.subtype_id",
        "message_ids.informs_opposite_party",
        "supplier_dialog_ack_at",
        "internal_dialog_ack_at",
    )
    def _compute_dialog_indicators(self):
        # Bidirectional orange-chip for the log-note dialog between internal
        # Mimer handlers and external contractors. The classification rules
        # live in _dialog_unread_message_ids (shared with mail.message).
        for record in self:
            record.has_unread_supplier_dialog = False
            record.has_unread_internal_dialog = False

        if not self:
            return

        note_subtype = self.env.ref("mail.mt_note", raise_if_not_found=False)
        if not note_subtype:
            return

        messages = self.env["mail.message"].search(
            [
                ("model", "=", "maintenance.request"),
                ("res_id", "in", self.ids),
                ("message_type", "=", "comment"),
                ("subtype_id", "=", note_subtype.id),
                ("author_id", "!=", False),
                ("informs_opposite_party", "=", True),
            ]
        )
        unread_ids = self._dialog_unread_message_ids(messages)
        if not unread_ids:
            return

        # Pick the indicator for the viewing side: an internal handler only
        # ever sees supplier notes, an external contractor only ever sees
        # Mimer notes.
        is_external = ExternalContractorService(self.env).is_external_contractor()
        indicator_field = (
            "has_unread_internal_dialog" if is_external else "has_unread_supplier_dialog"
        )
        unread_res_ids = set(
            messages.filtered(lambda m: m.id in unread_ids).mapped("res_id")
        )
        for record in self:
            if record.id in unread_res_ids:
                record[indicator_field] = True

    def _get_allowed_message_params(self):
        # Let the chatter composer flag a log note as "inform the opposite
        # party" through /mail/message/post; without this the controller drops
        # the key before it reaches message_post (see the mail.message field).
        return super()._get_allowed_message_params() | {"informs_opposite_party"}

    def _get_message_create_valid_field_names(self):
        # message_post() -> _message_create() validates the message values
        # against this allow-list; our custom field must be added or posting a
        # note with informs_opposite_party raises ValueError.
        return super()._get_message_create_valid_field_names() | {
            "informs_opposite_party"
        }

    @api.model
    def _dialog_unread_message_ids(self, messages):
        """Return the ids of ``messages`` that are unread dialog notes for the
        side the current user belongs to (Mimer handlers vs external
        contractors).

        A message counts when it is a log note (``mail.mt_note`` comment) on a
        maintenance.request that its author flagged with
        ``informs_opposite_party``, authored by the *opposite* side, and posted
        after that side last acknowledged the dialog. Acknowledgement is a
        single per-side timestamp on the request, so one staffer marking it
        read clears it for everyone on their side. The current user only selects
        which side's view to compute; this is not per-user read state. Shared
        by ``_compute_dialog_indicators`` and
        ``mail.message._compute_is_dialog_unread_for_side`` so the rules live
        in exactly one place.
        """
        # Cheap structural pre-filter before any ref lookups. Only notes the
        # author flagged "inform the opposite party" count.
        candidates = messages.filtered(
            lambda m: m.model == "maintenance.request"
            and m.message_type == "comment"
            and m.author_id
            and m.res_id
            and m.informs_opposite_party
        )
        if not candidates:
            return set()

        external_group = self.env.ref(
            "onecore_maintenance_extension.group_external_contractor",
            raise_if_not_found=False,
        )
        note_subtype = self.env.ref("mail.mt_note", raise_if_not_found=False)
        if not external_group or not note_subtype:
            return set()

        candidates = candidates.filtered(lambda m: m.subtype_id.id == note_subtype.id)
        if not candidates:
            return set()

        is_external = ExternalContractorService(self.env).is_external_contractor()
        ack_field = "internal_dialog_ack_at" if is_external else "supplier_dialog_ack_at"

        # Per-request acknowledgement timestamp.
        request_ids = list(set(candidates.mapped("res_id")))
        ack_by_request = {req.id: req[ack_field] for req in self.browse(request_ids)}

        # Classify message authors as external. sudo() so correctness does not
        # depend on whether the requesting user may read other users' groups.
        author_partner_ids = list(set(candidates.mapped("author_id").ids))
        external_users = (
            self.env["res.users"]
            .sudo()
            .search(
                [
                    ("partner_id", "in", author_partner_ids),
                    ("all_group_ids", "in", external_group.id),
                ]
            )
        )
        external_partner_ids = set(external_users.mapped("partner_id").ids)

        unread_ids = set()
        for message in candidates:
            author_is_external = message.author_id.id in external_partner_ids
            # Only the opposite party's notes count.
            if is_external == author_is_external:
                continue
            ack_at = ack_by_request.get(message.res_id)
            # Second-resolution edge: a note posted in the same second as the
            # acknowledgement is treated as read (<=). A sub-second race between
            # two different human users is negligible in practice.
            if ack_at and message.date and message.date <= ack_at:
                continue
            unread_ids.add(message.id)
        return unread_ids

    @api.depends("master_key_changed_at", "master_key_ack_at")
    def _compute_has_unread_master_key_change(self):
        # One shared ack timestamp — first user from any side to click
        # "Markera som läst" clears the chip for everyone with access to the
        # request (external contractors, equipment managers, internal staff).
        for record in self:
            if not record.master_key_changed_at:
                record.has_unread_master_key_change = False
                continue
            ack_at = record.master_key_ack_at
            record.has_unread_master_key_change = (
                not ack_at or record.master_key_changed_at > ack_at
            )

    def action_acknowledge_dialog(self):
        """Mark the log-note dialog read for the acking user's whole side.

        Acknowledgement is stored as one timestamp per side on the request, so
        every staffer on that side (all Mimer handlers, or all external
        contractors) shares it — one person marking read clears the chip and
        the highlight for the whole side.
        """
        self.ensure_one()
        now = fields.Datetime.now()
        if ExternalContractorService(self.env).is_external_contractor():
            self.internal_dialog_ack_at = now
        else:
            self.supplier_dialog_ack_at = now
        # Non-stored computed fields don't invalidate automatically when the
        # stored ack field is written — force a recompute so the chatter button
        # and the kanban chip re-evaluate immediately.
        self.invalidate_recordset(
            ["has_unread_supplier_dialog", "has_unread_internal_dialog"]
        )
        self.env["mail.message"].invalidate_model(["is_dialog_unread_for_side"])
        return True

    def action_acknowledge_master_key_change(self):
        """Mark the master-key change read for every viewer of the request.

        Acknowledgement is one timestamp per request, shared by everyone with
        access — the first user to click "Markera som läst" (external
        contractor, equipment manager, or internal handler) clears the chip
        and the chatter button for the whole audience.
        """
        self.ensure_one()
        self.master_key_ack_at = fields.Datetime.now()
        # Non-stored computed field — force a recompute so the chatter button
        # and the kanban chip re-evaluate immediately.
        self.invalidate_recordset(["has_unread_master_key_change"])
        return True

    def _send_creation_sms(self):
        """Send SMS notification when maintenance request is created."""
        if not self.phone_number or self.hidden_from_my_pages:
            return

        mail_message = self.env["mail.message"]
        message = f"Hej {self.tenant_name}!\n\nTack för din serviceanmälan. Du kan följa, uppdatera och prata med oss om ditt ärende på Mina sidor."
        return mail_message._send_sms(self.phone_number, message)

    @api.depends("maintenance_team_id")
    def _compute_maintenance_team_domain(self):
        for record in self:
            if record.maintenance_team_id:
                ids = record.maintenance_team_id.member_ids.ids
                record.maintenance_team_domain = [("id", "in", ids)]
            else:
                record.maintenance_team_domain = []

    @api.model
    def _compute_today_date(self):
        for record in self:
            record.today_date = fields.Date.context_today(self)

    @api.depends("schedule_date")
    def _compute_schedule_date_date(self):
        for record in self:
            if record.schedule_date:
                record.schedule_date_date = fields.Datetime.context_timestamp(
                    record, record.schedule_date
                ).date()
            else:
                record.schedule_date_date = False

    @api.depends("schedule_date_date", "due_date")
    def _compute_schedule_date_after_due_date(self):
        # Compares calendar dates, not timestamps: schedule_date is a Datetime
        # and due_date a Date, so a time of day on the due date itself must not
        # count as a breach. schedule_date_date already resolves the timezone.
        for record in self:
            record.schedule_date_after_due_date = bool(
                record.schedule_date_date
                and record.due_date
                and record.schedule_date_date > record.due_date
            )

    def _compute_restricted_external(self):
        external_contractor_service = ExternalContractorService(self.env)
        for record in self:
            record.restricted_external = (
                external_contractor_service.get_restricted_status(record)
            )

    def _compute_user_is_external_contractor(self):
        external_contractor_service = ExternalContractorService(self.env)
        is_external = external_contractor_service.is_external_contractor()
        for record in self:
            record.user_is_external_contractor = is_external

    @api.depends("request_date", "start_date", "priority_expanded")
    def _compute_due_date(self):
        for record in self:
            base_date = record.start_date if record.start_date else record.request_date

            if base_date and record.priority_expanded:
                record.due_date = fields.Date.add(
                    base_date, days=int(record.priority_expanded)
                )

    def _inverse_due_date(self):
        # Presence of this inverse lets the stored computed field retain
        # values supplied by the user; without it the recompute on flush
        # overwrites manual edits to förfallodatum.
        pass

    # ============================================================================
    # UTILITY METHODS
    # ============================================================================

    @api.model
    def fields_get(self, allfields=None, attributes=None):
        fields_to_hide = ["lease_number", "notice_given_by", "preferred_move_out_date"]
        res = super().fields_get(allfields, attributes)
        for field in fields_to_hide:
            if res.get(field):
                res[field]["searchable"] = False
        return res

    @api.model
    def fetch_tenant_contact_data(self, thread_id):
        record = self.env["maintenance.request"].search([("id", "=", thread_id)])

        def is_valid(value):
            return value not in [None, False, "", "redacted"]

        return {
            "has_email": is_valid(record.tenant_id.email_address),
            "has_phone_number": is_valid(record.tenant_id.phone_number),
        }

    @api.model
    def fetch_is_hidden_from_my_pages(self, thread_id):
        record = self.env["maintenance.request"].search([("id", "=", thread_id)])
        return {"hidden_from_my_pages": record.hidden_from_my_pages}

    @api.model
    def is_user_external_contractor(self):
        """Check if current user is an external contractor - callable from RPC."""
        external_contractor_service = ExternalContractorService(self.env)
        return external_contractor_service.is_external_contractor()

    def _onecore_component_entries(self, component_ids, components):
        """The components an integration call names, from the values of its
        onecore_component_ids (ids) and onecore_components (ids, or dicts
        with an id and a note) keys.

        Returns:
            list: (component_id, note) tuples, note stripped or False, in the
            order given and with repeats kept. None when neither key was sent.
            Values that are not lists, and items without an id, are ignored.
        """
        if component_ids is None and components is None:
            return None
        values = {
            "onecore_component_ids": component_ids,
            "onecore_components": components,
        }
        for key, value in values.items():
            if value is not None and not isinstance(value, (list, tuple)):
                _logger.warning(
                    "Ignoring %s %r on maintenance request %s: not a list",
                    key,
                    value,
                    self.ids,
                )
                values[key] = None

        entries = [
            (component_id, False)
            for component_id in values["onecore_component_ids"] or []
            if isinstance(component_id, str) and component_id
        ]
        for item in values["onecore_components"] or []:
            component_id, note = item, False
            if isinstance(item, dict):
                component_id, note = item.get("id"), item.get("note")
            if isinstance(component_id, str) and component_id:
                note = (note.strip() if isinstance(note, str) else "") or False
                entries.append((component_id, note))
        return entries

    def _link_onecore_components(self, entries):
        """Add a component row for each OneCore component id not yet linked.

        entries are (component_id, note) tuples from
        _onecore_component_entries. A repeated id gives one row, with its
        first non-empty note. Linked rows are never written, so their notes
        are kept. Rows otherwise get the same values as when the component is
        checked in the room grid. Ids OneCore doesn't return for the ärende's
        object (apartment, maintenance unit or facility) are skipped with a
        note in the chatter; a later call tries them again. Never raises
        because of OneCore. Runs as the calling user, so the component rules
        apply as for a component_ids write.
        """
        self.ensure_one()
        linked = set(self.component_ids.mapped("onecore_component_id"))
        notes = {}
        for component_id, note in entries:
            if component_id not in linked:
                notes[component_id] = notes.get(component_id) or note
        new_ids = list(notes)
        if not new_ids:
            return

        _source_kind, source_id, result, failure_reason = self._component_source_rooms()
        if failure_reason:
            self._log_unlinked_components(new_ids, failure_reason)
            return

        service = ComponentOneCoreService(self.env)
        vals_list, missing_ids = service.link_values(
            result, new_ids, source_id, notes=notes
        )
        if vals_list:
            self._create_component_rows(
                [{"maintenance_request_id": self.id, **vals} for vals in vals_list]
            )
        if missing_ids:
            # A missing id may be in a room that failed to load
            all_loaded = all(room.get("loaded") for room in result.get("rooms") or [])
            self._log_unlinked_components(
                missing_ids, "not_found" if all_loaded else "rooms_not_loaded"
            )

    def _component_source_rooms(self):
        """The ärende's component source and its rooms from OneCore.

        Returns:
            tuple: (source_kind, source_id, result, failure_reason). result is
            load_room_components' output, or None with failure_reason set:
            'no_room_grid', 'no_source_object' or 'onecore_down'.
        """
        self.ensure_one()
        # Read the source object from the database: a many2one given as a
        # string id (core sends one) is cached as empty on create
        self.invalidate_recordset(
            [
                "rental_property_id",
                "maintenance_unit_id",
                "facility_id",
                "component_source_kind",
                "component_source_id",
                "component_source_name",
            ]
        )
        source_kind = self.component_source_kind
        source_id = self.component_source_id
        if not source_kind:
            return source_kind, source_id, None, "no_room_grid"
        if not source_id:
            return source_kind, source_id, None, "no_source_object"

        result = ComponentOneCoreService(self.env).load_room_components(
            source_kind, source_id, self.component_source_name
        )
        if not result.get("ok"):
            return source_kind, source_id, None, "onecore_down"
        return source_kind, source_id, result, None

    def _match_equipment_components(self):
        """Tick the components of the apartment that a Mina sidor fault
        report's equipment code stands for, as auto-matched rows.

        Only apartments: other sources never pre-tick. Nothing matched in
        rooms that all loaded is silent. Never raises because of OneCore.
        """
        self.ensure_one()
        type_names = ComponentOneCoreService.equipment_type_names(self.equipment_code)
        if not type_names:
            return
        source_kind = self._component_source_kind_for(self.space_caption)
        if source_kind and source_kind != "rental":
            return

        _source_kind, source_id, result, failure_reason = self._component_source_rooms()
        if failure_reason == "onecore_down":
            self._log_unmatched_equipment(failure_reason)
            return
        if failure_reason:
            _logger.warning(
                "Could not match equipment code %r on maintenance request %s: %s",
                self.equipment_code,
                self.id,
                UNLINKED_COMPONENT_REASONS[failure_reason][0],
            )
            return

        service = ComponentOneCoreService(self.env)
        vals_list = service.match_values(result, type_names, source_id)
        if vals_list:
            rows = self._create_component_rows(
                [{"maintenance_request_id": self.id, **vals} for vals in vals_list]
            )
            # Server-set: the calling user's values for it are dropped
            rows.sudo().write({"auto_matched": True})
            return
        if not all(room.get("loaded") for room in result.get("rooms") or []):
            # The component may be in a room that failed to load
            self._log_unmatched_equipment("rooms_not_loaded")
            return
        service.warn_missing_equipment_types(type_names)

    def _log_unmatched_equipment(self, reason):
        """Log that the equipment code's components could not be ticked, with
        a note in the chatter. reason is a key of
        UNMATCHED_EQUIPMENT_REASONS."""
        log_text, note = UNMATCHED_EQUIPMENT_REASONS[reason]
        _logger.warning(
            "Could not match equipment code %r on maintenance request %s: %s",
            self.equipment_code,
            self.id,
            log_text,
        )
        # Without notifications, like the intake's other notes
        self._message_log(body=note)

    def _create_component_rows(self, vals_list):
        """Create component rows, skipping any a concurrent transaction has
        just created for the same component (the unique constraint).

        Returns the rows created."""
        Component = self.env["maintenance.request.component"]
        try:
            with mute_logger("odoo.sql_db"), self.env.cr.savepoint():
                return Component.create(vals_list)
        except UniqueViolation:
            pass
        # One at a time, so the rows not created elsewhere still are
        created = Component
        for vals in vals_list:
            try:
                with mute_logger("odoo.sql_db"), self.env.cr.savepoint():
                    created |= Component.create(vals)
            except UniqueViolation:
                _logger.info(
                    "OneCore component %s was already linked to maintenance request %s",
                    vals["onecore_component_id"],
                    self.id,
                )
        return created

    def _log_unlinked_components(self, component_ids, reason):
        """Log component ids that got no row, with a note in the chatter.

        reason is a key of UNLINKED_COMPONENT_REASONS.
        """
        log_text, note = UNLINKED_COMPONENT_REASONS[reason]
        _logger.warning(
            "Could not link OneCore components %s to maintenance request %s: %s",
            component_ids,
            self.id,
            log_text,
        )
        count = len(component_ids)
        components = "1 komponent" if count == 1 else f"{count} komponenter"
        # Without notifications: the same ids may come back on every resubmit
        self._message_log(body=note.format(components=components))

    @api.model
    def _component_source_kind_for(self, space_caption):
        """The component source kind for an Utrymme, or False when the ärende
        has no room grid. Only Lägenhet is an apartment: other captions that
        fall back to the rental-property form state get no grid."""
        if space_caption == "Lägenhet":
            return "rental"
        return {"maintenance-unit": "unit", "facility": "facility"}.get(
            FORM_STATE_BY_SPACE.get(space_caption), False
        )

    def _has_component_picker(self):
        """Whether the ärende, with the Utrymme it has now, has the room grid,
        and so components and outcomes. The outcome check also reads the
        Utrymme a write saves, through _component_source_kind_for."""
        self.ensure_one()
        return bool(self.component_source_kind)

    @api.model
    def get_room_components(self, source_kind, source_id, source_name=False):
        """Rooms of a component source and their components, for the room grid.

        Takes the source rather than a record so the grid also works on a
        new, unsaved ärende. source_kind is a COMPONENT_SOURCE_KINDS key and
        source_id the matching component_source_id; source_name names the
        one room of a maintenance unit. Returns {"ok": bool, "rooms": [...]},
        as ComponentOneCoreService.load_room_components. A contractor only
        gets sources of ärenden they can read.
        """
        # @api.model methods are callable over RPC by any logged-in user:
        # require access to ärenden before calling OneCore on their behalf
        self.check_access("read")
        source_path = isinstance(source_kind, str) and COMPONENT_SOURCE_ID_PATHS.get(
            source_kind
        )
        # Plain strings only: the domain below turns a list id into "in"
        if (
            not source_path
            or not isinstance(source_id, str)
            or not source_id
            or (source_name and not isinstance(source_name, str))
        ):
            return {"ok": False, "rooms": []}
        if (
            not self.env.su
            and ExternalContractorService(self.env).is_external_contractor()
            and not self.search_count([(source_path, "=", source_id)], limit=1)
        ):
            return {"ok": False, "rooms": []}
        return ComponentOneCoreService(self.env).load_room_components(
            source_kind, source_id, source_name
        )

    # ============================================================================
    # MARKERA SOM UTFÖRD — an outcome per component, then Utförd
    # ============================================================================

    def _check_component_outcomes(self, stage, stage_manager, vals=None, new=False):
        """Refuse moving the ärenden to Utförd or Avslutad while a component
        has no outcome. An ärende is checked when its Utrymme has the room
        grid and it isn't archived, either with its stored values or with the
        values in vals over them. These pass: a write that keeps the stage,
        and Avslutad with no resource. The first ärende that fails is named in
        the error. With new, the ärenden were just created in stage."""
        vals = vals or {}
        done = stage_manager.done_stage()
        closed = stage_manager.closed_stage()
        if not stage or stage not in done | closed:
            return
        for record in self:
            stored_in_flow = bool(
                record._component_source_kind_for(record.space_caption)
                and not record.archive
            )
            saved_in_flow = bool(
                record._component_source_kind_for(
                    vals.get("space_caption", record.space_caption)
                )
                and not vals.get("archive", record.archive)
            )
            if not stored_in_flow and not saved_in_flow:
                continue
            if not new and record.stage_id == stage:
                continue
            if stage == closed and not vals.get("user_id", record.user_id):
                continue
            # sudo: every row counts, also one a record rule hides
            missing = record.sudo().component_ids.filtered(lambda c: not c.outcome)
            if not missing:
                continue
            if new:
                prefix, verb = "", "sparas som"
                step = "Spara det i en annan status och använd sedan knappen"
            else:
                prefix, verb = f"{WORK_ORDER_PREFIX}{record.id}: ", "flyttas till"
                if not saved_in_flow:
                    step = (
                        "Spara först utan att byta Utrymme eller arkivera ärendet "
                        "och använd sedan knappen"
                    )
                elif record.stage_id in stage_manager.restricted_stages():
                    step = (
                        "Flytta det först till en pågående status och använd sedan "
                        "knappen"
                    )
                else:
                    step = "Använd knappen"
            names = ", ".join(component._summary_name() for component in missing)
            raise UserError(
                f"{prefix}Alla komponenter behöver ett utfall innan ärendet kan "
                f'{verb} {stage.name}. {step} "Markera som utförd".\n\n'
                f"Saknar utfall: {names}."
            )

    def _mark_done_refusal(self):
        """Why the ärende can't be marked as utförd from the button, or False."""
        self.ensure_one()
        stage_manager = MaintenanceStageManager(self.env)
        if not self._has_component_picker():
            return "Markera som utförd finns bara för ärenden med Rum och komponenter."
        if self.archive:
            return "Ärendet är inaktivt."
        if not stage_manager.done_stage():
            return "Statusen Utförd hittas inte. Kontakta en administratör."
        if self.stage_id in stage_manager.restricted_stages():
            return f"Ärendet är redan {self.stage_id.name}."
        if not self.component_ids:
            return (
                "Ärendet har inga valda komponenter. Flytta det till Utförd i "
                "statusraden."
            )
        return False

    def check_can_mark_done(self):
        """Run when "Markera som utförd" opens: what would stop the move to
        Utförd, and the components to give an outcome, with the outcomes each
        one can get and the outcome already stored."""
        self.ensure_one()
        self.check_access("read")
        error = False
        if not self.has_access("write"):
            error = "Du har inte behörighet att ändra ärendet."
        if not error:
            error = self._mark_done_refusal()
        if not error:
            # A dry run of the move to Utförd
            try:
                self._check_stage_change(MaintenanceStageManager(self.env).done_stage().id)
            except UserError as refused:
                error = refused.args[0]
        components = self.env["maintenance.request.component"] if error else self.component_ids
        actions = self._component_actions(components) if components else {}
        return {
            "error": error or False,
            "contractor": ExternalContractorService(self.env).is_external_contractor(),
            "actions_ok": actions is not None,
            "components": [
                {
                    "id": component.id,
                    "name": component.component_name,
                    "subtype_name": component.subtype_name or "",
                    "space_name": component.space_name or "",
                    "note": component.note or "",
                    "outcomes": component._outcome_options(),
                    "outcome": component.outcome or False,
                    "outcome_note": component.outcome_note or "",
                    "renewal_ncs_code": component.renewal_ncs_code or "",
                    "renewal_subtype_id": component.renewal_subtype_id or "",
                    "renewal_subtype_name": component.renewal_subtype_name or "",
                    "replacement_model_id": component.replacement_model_id or "",
                    "replacement_model_name": component.replacement_model_name or "",
                    "replacement_manufacturer": component.replacement_manufacturer or "",
                    "replacement_price": float(component.replacement_price),
                    "replacement_install_price": float(component.replacement_install_price),
                    "replacement_warranty_months": int(
                        component.replacement_warranty_months
                    ),
                    "replacement_serial_number": (
                        component.replacement_serial_number or ""
                    ),
                    "replacement_installation_date": (
                        component.replacement_installation_date.isoformat()
                        if component.replacement_installation_date
                        else ""
                    ),
                    "replacement_component_id": component.replacement_component_id or "",
                    "actions": [
                        (name, outcome, dict(component._outcome_options())[outcome])
                        for name, outcome in (actions or {}).get(component.id, [])
                    ],
                    "action": component.outcome_action or "",
                }
                for component in components
            ],
        }

    def _component_actions(self, components):
        """{row id: [(action name, outcome)]} of the actions OneCore offers
        for the components, each with its outcome in Odoo. Empty when OneCore
        is not configured, None when it could not be read."""
        if not ManagementAreaService(self.env).is_configured():
            return {}
        try:
            content = core_api.CoreApi(self.env).fetch_component_actions(
                components.mapped("onecore_component_id"),
                timeout=ACTION_OPTIONS_TIMEOUT,
            )
            if not isinstance(content, list):
                raise ValueError("component actions are not a list")
            entries = {
                entry["componentId"].casefold(): entry
                for entry in content
                if isinstance(entry, dict) and isinstance(entry.get("componentId"), str)
            }
        except (requests.RequestException, ValueError, KeyError, TypeError) as err:
            _logger.warning("Component actions for %s not read: %s", self.id, err)
            return None
        actions = {}
        for component in components:
            entry = entries.get(component.onecore_component_id.casefold(), {})
            action_outcomes = entry.get("actionOutcomes")
            actions[component.id] = [
                (item["name"], outcome)
                for item in (action_outcomes if isinstance(action_outcomes, list) else [])
                if isinstance(item, dict) and isinstance(item.get("name"), str)
                for outcome in [component._outcome_from_core(item.get("outcome"))]
                if outcome
            ]
        return actions

    def action_register_outcomes(self, outcomes):
        """Store an outcome on every component, post a summary to the chatter
        and move the ärende to Utförd, all in one transaction.

        :param outcomes: [{"id": component id, "outcome": key, "note": text,
            "action": name, "renewal": {"ncs_code", "subtype_id",
            "subtype_name"}, "replacement": {"model_id", "model_name",
            "manufacturer", "price", "install_price", "warranty_months",
            "serial_number", "installation_date"}}], one per component on the
            ärende; action, renewal and replacement are optional, renewal is
            read only for RENEWED and replacement only for REPLACED. A
            replacement gives a model_id, or a model_name without one for a
            new model, which needs manufacturer, prices and warranty. An
            action OneCore offers sets the outcome; one it does not offer is
            dropped. When OneCore cannot be read, the action is kept as sent.
        """
        self.ensure_one()
        self.check_access("write")
        if not isinstance(outcomes, list):
            raise UserError(
                "Utfallen kunde inte läsas. Stäng och öppna Markera som utförd igen."
            )
        refusal = self._mark_done_refusal()
        if refusal:
            raise UserError(refusal)

        components = self.component_ids
        answers = {
            answer["id"]: answer
            for answer in outcomes
            if isinstance(answer, dict) and isinstance(answer.get("id"), int)
        }
        if set(answers) != set(components.ids):
            raise UserError(
                "Komponenterna på ärendet har ändrats sedan du började. Stäng och "
                "öppna Markera som utförd igen."
            )

        chosen = {
            component_id: answer["action"]
            for component_id, answer in answers.items()
            if isinstance(answer.get("action"), str) and answer["action"]
        }
        offered = self._component_actions(components) if chosen else {}

        # Components with the same outcome, action and note, written together
        groups = {}
        for component in components:
            answer = answers[component.id]
            outcome = answer.get("outcome")
            action = chosen.get(component.id)
            if offered is not None:
                action_outcome = dict(offered.get(component.id, [])).get(action)
                if action_outcome:
                    outcome = action_outcome
                else:
                    action = False
            if not outcome:
                raise UserError(f"Välj ett utfall för {component._summary_name()}.")
            if not isinstance(outcome, str) or outcome not in dict(
                component._outcome_options()
            ):
                raise UserError(
                    f"Utfallet går inte att välja för {component._summary_name()}."
                )
            note = answer.get("note")
            renewal = (
                self._renewal_values(component, answer.get("renewal"))
                if outcome == "RENEWED"
                else (False, False, False)
            )
            replacement = (
                self._replacement_values(component, answer.get("replacement"))
                if outcome == "REPLACED"
                else (False,) * 8
            )
            key = (
                outcome,
                action,
                (note.strip() if isinstance(note, str) else "") or False,
                *renewal,
                *replacement,
            )
            groups[key] = groups.get(key, components.browse()) | component

        # One unit: a refused move to Utförd also undoes the outcomes and the
        # note, for callers that catch the error too
        with self.env.cr.savepoint():
            for (
                outcome,
                action,
                note,
                ncs_code,
                subtype_id,
                subtype_name,
                model_id,
                model_name,
                manufacturer,
                price,
                install_price,
                warranty_months,
                serial_number,
                installation_date,
            ), group in groups.items():
                # outcome_user_id is set by the component model
                group.write(
                    {
                        "outcome": outcome,
                        "outcome_action": action,
                        "outcome_note": note,
                        "renewal_ncs_code": ncs_code,
                        "renewal_subtype_id": subtype_id,
                        "renewal_subtype_name": subtype_name,
                        "replacement_model_id": model_id,
                        "replacement_model_name": model_name,
                        "replacement_manufacturer": manufacturer,
                        "replacement_price": price,
                        "replacement_install_price": install_price,
                        "replacement_warranty_months": warranty_months,
                        "replacement_serial_number": serial_number,
                        "replacement_installation_date": installation_date,
                    }
                )
            self.message_post(
                body=self._outcome_summary(components),
                message_type="notification",
                subtype_xmlid="mail.mt_note",
            )
            self.write({"stage_id": MaintenanceStageManager(self.env).done_stage().id})
        return True

    @staticmethod
    def _renewal_values(component, renewal):
        """(ncs_code, subtype_id, subtype_name) from a RENEWED answer's
        renewal, False where unchanged. A value of the wrong type counts as
        unchanged."""
        if not isinstance(renewal, dict):
            return False, False, False

        def text(key):
            value = renewal.get(key)
            return (value.strip() if isinstance(value, str) else "") or False

        ncs_code = text("ncs_code")
        if ncs_code and len(ncs_code) > RENEWAL_NCS_MAX:
            raise UserError(
                f"Färgkoden för {component._summary_name()} får vara högst "
                f"{RENEWAL_NCS_MAX} tecken."
            )
        subtype_id = text("subtype_id")
        return ncs_code, subtype_id, subtype_id and text("subtype_name")

    @staticmethod
    def _replacement_values(component, replacement):
        """(model_id, model_name, manufacturer, price, install_price,
        warranty_months, serial_number, installation_date) from a REPLACED
        answer's replacement, False where not given. A model id picks an
        existing model, whose manufacturer, prices and warranty are not
        stored. A model name without an id is a new model, which needs all
        four. A replacement that isn't a dict counts as none. A row whose
        replacement OneCore already made keeps it."""
        if component.outcome == "REPLACED" and component.replacement_component_id:
            return (
                component.replacement_model_id or False,
                component.replacement_model_name or False,
                component.replacement_manufacturer or False,
                component.replacement_price,
                component.replacement_install_price,
                component.replacement_warranty_months,
                component.replacement_serial_number or False,
                component.replacement_installation_date or False,
            )
        if not isinstance(replacement, dict):
            return (False,) * 8

        def text(key):
            value = replacement.get(key)
            return (value.strip() if isinstance(value, str) else "") or False

        def number(key):
            value = replacement.get(key)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return None
            return value

        model_id = text("model_id")
        model_name = text("model_name")
        manufacturer = price = install_price = warranty_months = False
        if not model_id and model_name:
            manufacturer = text("manufacturer")
            price = number("price")
            install_price = number("install_price")
            warranty_months = number("warranty_months")
            missing = [
                label
                for label, value in (
                    ("tillverkare", manufacturer or None),
                    ("pris", price),
                    ("installationspris", install_price),
                    ("garantitid", warranty_months),
                )
                if value is None
            ]
            if missing:
                raise UserError(component._missing_model_fields_error(missing))
        installation_date = text("installation_date")
        if installation_date:
            try:
                if not REPLACEMENT_DATE_PATTERN.fullmatch(installation_date):
                    raise ValueError(installation_date)
                installation_date = date.fromisoformat(installation_date)
            except ValueError:
                raise UserError(
                    f"Installationsdatumet för {component._summary_name()} kunde inte "
                    "läsas. Ange det som ÅÅÅÅ-MM-DD."
                ) from None
        error = component._replacement_error(
            model_id,
            model_name,
            installation_date,
            manufacturer,
            price or 0,
            install_price or 0,
            warranty_months or 0,
        )
        if error:
            raise UserError(error)
        return (
            model_id,
            model_name,
            manufacturer,
            price,
            install_price,
            int(warranty_months) if warranty_months is not False else False,
            text("serial_number"),
            installation_date,
        )

    def get_replacement_options(self, component_row_id, search_text=""):
        """Run by the Ny komponent step: the models of the old component's
        subtype whose name matches search_text, read from OneCore, at most
        REPLACEMENT_MODEL_LIMIT. No search under 2 characters. {"ok": False}
        when OneCore can't answer, so the step can tell that from no hits."""
        self.ensure_one()
        self.check_access("read")
        if (
            not isinstance(component_row_id, int)
            or isinstance(component_row_id, bool)
            or not isinstance(search_text, str)
        ):
            raise UserError(
                "Komponenten kunde inte läsas. Stäng och öppna Markera som utförd igen."
            )
        row = self.component_ids.filtered(lambda c: c.id == component_row_id)
        if not row or row.category_type == "SURFACE":
            raise UserError("Komponenten är inte utrustning på ärendet.")
        if not ManagementAreaService(self.env).is_configured():
            return {"ok": False}
        text = search_text.strip()
        try:
            api = core_api.CoreApi(self.env)
            component = api.fetch_component(
                row.onecore_component_id, timeout=REPLACEMENT_OPTIONS_TIMEOUT
            )
            subtype = component.get("subtype") if isinstance(component, dict) else None
            if not isinstance(subtype, dict) or not subtype.get("id"):
                raise ValueError("component without a subtype")
            found = []
            if len(text) >= 2:
                found = api.fetch_component_models(
                    text,
                    page=1,
                    limit=REPLACEMENT_MODEL_LIMIT,
                    subtype_id=subtype["id"],
                    timeout=REPLACEMENT_OPTIONS_TIMEOUT,
                )
                if not isinstance(found, list):
                    raise ValueError("component models are not a list")
        except (requests.RequestException, ValueError, KeyError, TypeError) as err:
            _logger.warning(
                "Replacement options for component row %s not read: %s", row.id, err
            )
            return {"ok": False}
        return {
            "ok": True,
            "models": [
                {
                    "id": model["id"],
                    "name": model.get("modelName") or "",
                    "manufacturer": model.get("manufacturer") or "",
                }
                for model in found
                if isinstance(model, dict) and model.get("id")
            ],
        }

    def get_renewal_options(self, component_row_id):
        """Run when the Nytt ytskikt step opens: the surface's colour and the
        other materials of its type, read from OneCore. {"ok": False} when
        OneCore can't answer; the step then keeps colour and material."""
        self.ensure_one()
        self.check_access("read")
        row = self.component_ids.filtered(lambda c: c.id == component_row_id)
        if not row or row.category_type != "SURFACE":
            raise UserError("Komponenten är inte ett ytskikt på ärendet.")
        if not ManagementAreaService(self.env).is_configured():
            return {"ok": False}
        try:
            api = core_api.CoreApi(self.env)
            component = api.fetch_component(
                row.onecore_component_id, timeout=RENEWAL_OPTIONS_TIMEOUT
            )
            subtype = component.get("subtype") if isinstance(component, dict) else None
            if not isinstance(subtype, dict) or not subtype.get("typeId"):
                raise ValueError("component without a subtype")
            subtypes = api.fetch_component_subtypes(
                subtype["typeId"], timeout=RENEWAL_OPTIONS_TIMEOUT
            )
            if not isinstance(subtypes, list):
                raise ValueError("subtypes are not a list")
            others = [
                {"id": other["id"], "name": other["subTypeName"]}
                for other in subtypes
                if isinstance(other, dict) and other.get("id") != subtype["id"]
            ]
        except (requests.RequestException, ValueError, KeyError, TypeError) as err:
            _logger.warning(
                "Renewal options for component row %s not read: %s", row.id, err
            )
            return {"ok": False}
        return {
            "ok": True,
            "ncs_code": component.get("ncsCode") or "",
            "current_subtype": {"id": subtype["id"], "name": subtype.get("subTypeName", "")},
            "subtypes": sorted(others, key=lambda other: other["name"].casefold()),
        }

    def _outcome_summary(self, components):
        """The chatter note for action_register_outcomes."""
        items = Markup().join(
            Markup("<li><strong>{}:</strong> {}{}</li>").format(
                component._summary_name(),
                component._outcome_text(),
                # Escaped, with the line breaks kept
                Markup(" – ") + Markup("<br/>").join(component.outcome_note.splitlines())
                if component.outcome_note
                else "",
            )
            for component in components
        )
        return Markup("<p><strong>Utfall registrerat</strong></p><ul>{}</ul>").format(
            items
        )

    # ============================================================================
    # SEARCH FUNCTIONALITY
    # ============================================================================

    @api.onchange("search_value", "search_type", "space_caption")
    def _compute_search(self):
        if not self.space_caption:
            return

        # Check if the search combination is supported
        if not HandlerFactory.is_combination_supported(
            self.search_type, self.space_caption
        ):
            return {
                "warning": {
                    "title": "Kombinationen stöds inte",
                    "message": f'Sökning med "{dict(SEARCH_TYPES).get(self.search_type, self.search_type)}" för utrymme "{self.space_caption}" stöds inte för tillfället. Välj en annan kombination av söktyp och utrymme.',
                }
            }

        if not self.search_value or not validators[self.search_type](self.search_value):
            return

        # Preserve search values before deleting options - they get cleared by
        # onchange cascade, which leads to very clunky UX.
        saved_search_value = self.search_value
        saved_search_type = self.search_type
        saved_space_caption = self.space_caption
        saved_name = self.name
        saved_description = self.description

        # Only delete old options when we're about to perform a valid search.
        base_handler = BaseMaintenanceHandler(self, self.get_core_api())
        base_handler._delete_options()

        # Restore search values after deletion.
        self.search_value = saved_search_value
        self.search_type = saved_search_type
        self.space_caption = saved_space_caption
        if saved_name:
            self.name = saved_name
        if saved_description:
            self.description = saved_description

        handler = HandlerFactory.get_handler(
            self, self.get_core_api(), self.search_type, self.space_caption
        )

        if not handler:
            return

        for record in self:
            result = handler.handle_search(
                record.search_type, record.search_value, record.space_caption
            )
            # If handler returns a warning, propagate it to the UI
            if result and isinstance(result, dict) and result.get("warning"):
                return result

        # After search, check if a specific maintenance unit was requested via URL context.
        # Check both direct context (Odoo 19 client action path) and params.context
        # (legacy URL parameter path) for the maintenance unit code.
        url_context = {}
        params = self.env.context.get("params", {})
        if "context" in params and isinstance(params["context"], str):
            try:
                url_context = json.loads(params["context"])
            except (json.JSONDecodeError, TypeError):
                pass

        mu_code = self.env.context.get(
            "default_maintenance_unit_code"
        ) or url_context.get("default_maintenance_unit_code")

        if mu_code:
            unit = self.env["maintenance.maintenance.unit.option"].search(
                [
                    ("code", "=", mu_code),
                    ("user_id", "=", self.env.user.id),
                ],
                limit=1,
            )
            if unit:
                self.maintenance_unit_option_id = unit

    # ============================================================================
    # ONCHANGE METHODS
    # ============================================================================

    @api.onchange(
        "rental_property_option_id",
        "property_option_id",
        "building_option_id",
        "parking_space_option_id",
        "facility_option_id",
    )
    def _onchange_management_area_preview(self):
        """Show "Tillhör distrikt" already before the request is saved.

        Runs on the search/selection path (which already calls OneCore), never
        on read — see MIM-1869. Cached per property code, and create() re-reads
        the same cache, so picking a search hit costs at most one extra call.
        """
        service = ManagementAreaService(self.env)
        for record in self:
            service.preview(record)

    @api.onchange("property_option_id")
    def _onchange_property_option_id(self):
        field_manager = FormFieldService(self.env)
        for record in self:
            field_manager.update_property_fields(record)

    @api.onchange("building_option_id")
    def _onchange_building_option_id(self):
        field_manager = FormFieldService(self.env)
        for record in self:
            field_manager.update_building_fields(record)

    @api.onchange("staircase_option_id")
    def _onchange_staircase_option_id(self):
        field_manager = FormFieldService(self.env)
        for record in self:
            field_manager.update_staircase_fields(record)

    @api.onchange("rental_property_option_id")
    def _onchange_rental_property_option_id(self):
        field_manager = FormFieldService(self.env)
        for record in self:
            field_manager.update_rental_property_fields(record)
        self._drop_components_of_other_source()

    @api.onchange("space_caption")
    def _onchange_space_caption_components(self):
        # Another Utrymme is another object. On a saved ärende the components
        # stay, hidden while the Utrymme has no room grid.
        self._drop_components_of_other_source()

    def _drop_components_of_other_source(self):
        """On a new ärende, drop the chosen components that don't belong to
        the selected object, or all of them when the Utrymme has no room
        grid. A new search for the same object keeps them. A saved ärende
        keeps its components: write() never stores a search hit."""
        for record in self:
            if record._origin:
                continue
            other_source = record.component_ids
            if record._has_component_picker():
                other_source = other_source.filtered(
                    lambda link: link.rental_id != record.component_source_id
                )
            if other_source:
                record.component_ids -= other_source

    @api.onchange("maintenance_unit_option_id")
    def _onchange_maintenance_unit_option_id(self):
        field_manager = FormFieldService(self.env)
        for record in self:
            field_manager.update_maintenance_unit_fields(record)
        self._drop_components_of_other_source()

    @api.onchange("lease_option_id")
    def _onchange_lease_option_id(self):
        field_manager = FormFieldService(self.env)
        for record in self:
            field_manager.update_lease_fields(record)

    @api.onchange("tenant_option_id")
    def _onchange_tenant_option_id(self):
        field_manager = FormFieldService(self.env)
        for record in self:
            field_manager.update_tenant_fields(record)

    @api.onchange("parking_space_option_id")
    def _onchange_parking_space_option_id(self):
        field_manager = FormFieldService(self.env)
        for record in self:
            field_manager.update_parking_space_fields(record)

    @api.onchange("facility_option_id")
    def _onchange_facility_option_id(self):
        field_manager = FormFieldService(self.env)
        for record in self:
            field_manager.update_facility_fields(record)
        self._drop_components_of_other_source()

    @api.onchange("user_id")
    def _onchange_user_id(self):
        stage_manager = MaintenanceStageManager(self.env)
        for record in self:
            # validate=False: this runs while the form is still being built —
            # on a brand new record Odoo fires every onchange in the view — so
            # raising here would block the form from ever rendering. The save
            # still validates.
            updates = stage_manager.handle_resource_assignment(
                record,
                record.user_id.id if record.user_id else False,
                validate=False,
            )
            if "stage_id" in updates:
                record.stage_id = updates["stage_id"]

    @api.onchange("maintenance_team_id")
    def _onchange_maintenance_team_id(self):
        # Clear an assignee who is not a member of the newly selected team.
        # This is UI-only: it must never run from a compute (i.e. on read),
        # since user_id is stored and writing it would mutate the record and
        # break web_read. See _compute_maintenance_team_domain.
        for record in self:
            if record.maintenance_team_id and record.user_id:
                member_ids = record.maintenance_team_id.member_ids.ids
                if record.user_id.id not in member_ids:
                    record.user_id = False

    # ============================================================================
    # CRUD OPERATIONS
    # ============================================================================

    @api.model
    def default_get(self, fields_list):
        """Override to handle context values for pre-filling form fields."""

        defaults = super(OneCoreMaintenanceRequest, self).default_get(fields_list)

        # Parse context from params if it exists (for URL parameters)
        url_context = {}
        params = self.env.context.get("params", {})
        if "context" in params and isinstance(params["context"], str):
            try:
                url_context = json.loads(params["context"])
                _logger.info(f"Parsed URL context: {url_context}")
            except (json.JSONDecodeError, TypeError) as e:
                _logger.warning(f"Failed to parse context from params: {e}")

        # Handle search_type - check both direct context and URL context
        search_type = self.env.context.get("default_search_type") or url_context.get(
            "default_search_type"
        )
        if search_type:
            defaults["search_type"] = search_type

        # Handle search_value - check both direct context and URL context
        search_value = self.env.context.get("default_search_value") or url_context.get(
            "default_search_value"
        )
        if search_value:
            _logger.info(f"Setting search_value to: {search_value}")
            defaults["search_value"] = search_value

        # Handle space_caption - check both direct context and URL context
        space_caption = self.env.context.get(
            "default_space_caption"
        ) or url_context.get("default_space_caption")
        if space_caption:
            defaults["space_caption"] = space_caption

        return defaults

    def _web_read_group_format(self, groupby, aggregates, groups):
        result = super()._web_read_group_format(groupby, aggregates, groups)
        # web_read_group folds groups based on the __fold flag stamped here.
        if not (groupby and groupby[0] == "stage_id"):
            return result
        atersand = MaintenanceStageManager(self.env)._get_atersand_stage()

        if "onecore_kanban_fold" in self.env.context:
            # Desktop kanban (onecore_maintenance_request_kanban, which always
            # sends the key): every stage is unfolded by default except
            # Återsänd, regardless of maintenance.stage.fold — that field is
            # shared by all users. Each browser's own choices arrive as
            # {"<stage_id>": bool} from localStorage.
            overrides = self._kanban_fold_overrides()
            for dict_group in result:
                # The m2o groupby value is (id, display_name) or False
                value = dict_group.get("stage_id")
                if value and "__fold" in dict_group:
                    stage_id = value[0]
                    dict_group["__fold"] = overrides.get(
                        stage_id, bool(atersand) and stage_id == atersand.id
                    )
            return result

        # Everything else grouped by stage (notably the onecore_ui mobile
        # view, which never loads a folded group's records on tap): MIM-486,
        # the Återsänd group is folded only while it is empty.
        if atersand:
            for dict_group in result:
                value = dict_group.get("stage_id")
                if (
                    value
                    and value[0] == atersand.id
                    and "__fold" in dict_group
                    and "__count" in dict_group
                ):
                    dict_group["__fold"] = not dict_group["__count"]
                    break
        return result

    def _kanban_fold_overrides(self):
        """Per-browser fold choices from context, as {stage_id: bool}.

        The value comes straight from the client's localStorage, so anything
        malformed is ignored rather than raised on.
        """
        raw = self.env.context.get("onecore_kanban_fold")
        if not isinstance(raw, dict):
            return {}
        overrides = {}
        for key, folded in raw.items():
            if not isinstance(folded, bool):
                continue
            try:
                overrides[int(key)] = folded
            except (TypeError, ValueError):
                continue
        return overrides

    @api.model_create_multi
    def create(self, vals_list):
        # onecore_components holds free-text notes, which can be personal data
        _logger.info(
            "Creating maintenance requests: %s",
            [
                {k: v for k, v in vals.items() if k != "onecore_components"}
                for vals in vals_list
            ],
        )

        images = []
        # Not fields: OneCore components to add as rows after create
        onecore_components = []
        for vals in vals_list:
            if "images" in vals:
                images.append(vals.pop("images"))
            else:
                images.append([])
            onecore_components.append(
                (
                    vals.pop("onecore_component_ids", None),
                    vals.pop("onecore_components", None),
                )
            )

            # if not vals.get("space_caption"):
            #     vals["space_caption"] = "Tvättstuga"

        # Extract transient option fields before create — they are needed
        # for create_related_records but must not be cached by the ORM
        # (Odoo 19 web_read would try to resolve deleted option records)
        _option_fields = {
            "property_option_id",
            "building_option_id",
            "rental_property_option_id",
            "maintenance_unit_option_id",
            "tenant_option_id",
            "lease_option_id",
            "parking_space_option_id",
            "facility_option_id",
            "staircase_option_id",
        }
        option_vals_list = []
        for vals in vals_list:
            # OneCore sends Many2one ids as strings. create() does not keep
            # a many2one given as a string, so the ids are made ints here.
            for name, value in vals.items():
                field = self._fields.get(name)
                if (
                    field
                    and field.type == "many2one"
                    and isinstance(value, str)
                    and value.isdecimal()
                ):
                    vals[name] = int(value)
            option_vals_list.append({f: vals.pop(f, False) for f in _option_fields})

        # Create maintenance requests
        # Note: activity_update() is overridden to suppress automatic activities
        maintenance_requests = super(
            OneCoreMaintenanceRequest, self.with_context(creating_records=True)
        ).create(vals_list)

        create_service = RecordManagementService(self.env)
        stage_manager = MaintenanceStageManager(self.env)
        management_area_service = ManagementAreaService(self.env)

        for idx, request in enumerate(maintenance_requests):
            vals = {**vals_list[idx], **option_vals_list[idx]}

            create_service.create_related_records(request, vals)

            if images[idx]:
                create_service.handle_images(request, images[idx])

            # Add followers if users are assigned
            if request.owner_user_id or request.user_id:
                request._add_followers()

            create_service.setup_team_assignment(request)
            # Snapshot distrikt / kvartersvärdsområde from OneCore. Best
            # effort (never blocks creation); skipped when the caller already
            # stamped the fields (core does for mimer.nu requests).
            management_area_service.populate(request)
            create_service.setup_close_date(request)
            stage_manager.handle_initial_user_assignment(request)

            # A new ärende in Utförd or Avslutad needs an outcome on every
            # component, checked before the creation SMS
            request._check_component_outcomes(request.stage_id, stage_manager, new=True)

            request._send_creation_sms()

            # Post loan product message if loan product was issued during creation
            if vals.get("has_loan_product") and vals.get("loan_product_details"):
                request._post_loan_product_messages(
                    {
                        request.id: f"Låneprodukt utlämnad: {vals['loan_product_details']}"
                    }
                )

            entries = request._onecore_component_entries(*onecore_components[idx])
            if entries is not None:
                request._link_onecore_components(entries)

            # A Mina sidor fault report without component ids: tick the
            # components its equipment code stands for
            ids_came = bool(entries)
            if (
                request.creation_origin == "mimer-nu"
                and request.equipment_code
                and not ids_came
                and not request.component_ids
            ):
                request._match_equipment_components()

        # Note: The parent's create() method calls activity_update(), which we've
        # overridden to suppress all automatic maintenance activity creation
        return maintenance_requests

    def _check_stage_change(self, stage_id, vals=None):
        """The checks a move to stage_id runs: the contractor's transition and
        the stage manager's rules. Returns the field updates the move brings.
        Called by write() and, as a dry run, before "Markera som utförd"."""
        ExternalContractorService(self.env).validate_stage_transition(self, stage_id)
        return MaintenanceStageManager(self.env).handle_stage_change(self, stage_id, vals)

    def write(self, vals):
        # Not fields: OneCore components to add as rows after the write.
        # Popped first, before anything reads the keys of vals.
        onecore_component_ids = vals.pop("onecore_component_ids", None)
        onecore_components = vals.pop("onecore_components", None)

        # Check if we're in the initial creation phase
        skip_tracking = self.env.context.get("creating_records")

        stage_manager = MaintenanceStageManager(self.env)
        external_contractor_service = ExternalContractorService(self.env)

        # Handle stage transitions (always validate, even during creation)
        if "stage_id" in vals:
            vals.update(self._check_stage_change(vals["stage_id"], vals))

        # MIM-486: entering Återsänd clears the assigned resource and hands the
        # request back to the orderer's team. The team switch happens after
        # super().write() + notifications (see below), since the write may be
        # performed by an external contractor whose record-rule access depends
        # on the team.
        # Guarded on an actual stage change: a redundant write of the same
        # stage must not wipe a newly assigned resource or re-run the handback
        entering_atersand = (
            "stage_id" in vals
            and stage_manager.is_atersand_stage(vals["stage_id"])
            and any(record.stage_id.id != vals["stage_id"] for record in self)
        )
        if entering_atersand:
            vals["user_id"] = False
            if external_contractor_service.is_external_contractor():
                # Keep the returning contractor's access after the team
                # switch. web_save re-reads the record in the same
                # transaction; without follower access the read raises
                # AccessError and rolls back the whole return.
                self.sudo().message_subscribe(
                    partner_ids=self.env.user.partner_id.ids
                )

        # Handle resource assignment workflow (always run, even during creation).
        # Skipped when entering Återsänd: the injected user_id=False would
        # otherwise bounce the stage back to "Väntar på handläggning".
        if "user_id" in vals and not entering_atersand:
            workflow_updates = stage_manager.handle_resource_assignment(
                self, vals.get("user_id")
            )
            vals.update(workflow_updates)

        # Custom loan product tracking
        loan_product_messages = (
            {} if skip_tracking else self._track_loan_product_changes(vals)
        )

        # MIM-1846: stamp the change time so every viewer of the request
        # gets an unacknowledged-change chip on the kanban card. Capture old
        # values before super().write() applies the new one.
        master_key_changed_ids = []
        if "master_key" in vals:
            new_master_key = vals["master_key"]
            for record in self:
                if record.master_key != new_master_key:
                    master_key_changed_ids.append(record.id)

        # Only track changes if not in creation phase
        change_tracker = FieldChangeTracker(self.env)
        changes_by_record = (
            {} if skip_tracking else change_tracker.track_field_changes(self, vals)
        )

        # Strip transient option fields from vals to prevent Odoo 19
        # web_read from caching and resolving deleted option records
        _option_fields = {
            "property_option_id",
            "building_option_id",
            "rental_property_option_id",
            "maintenance_unit_option_id",
            "tenant_option_id",
            "lease_option_id",
            "parking_space_option_id",
            "facility_option_id",
            "staircase_option_id",
        }
        for f in _option_fields:
            vals.pop(f, None)

        # Components first, in the stage they were chosen in
        if "component_ids" in vals and "stage_id" in vals:
            super().write({"component_ids": vals.pop("component_ids")})

        # Utförd and Avslutad need an outcome on every component, also the
        # ones saved just above
        if "stage_id" in vals:
            self._check_component_outcomes(
                self.env["maintenance.stage"].browse(vals["stage_id"]), stage_manager, vals
            )

        # Note: activity_update() is overridden to suppress automatic activities
        result = super().write(vals)

        if master_key_changed_ids:
            self.browse(master_key_changed_ids).write(
                {"master_key_changed_at": fields.Datetime.now()}
            )

        # Post loan product messages first, then other change notifications
        if not skip_tracking:
            self._post_loan_product_messages(loan_product_messages)
            change_tracker.post_change_notifications(self, changes_by_record)

        entries = self._onecore_component_entries(
            onecore_component_ids, onecore_components
        )
        if entries is not None:
            for record in self:
                record._link_onecore_components(entries)

        # MIM-486: hand returned requests back to the orderer's team. Resolved
        # here, after super().write(), so a write that changes owner_user_id
        # and the stage together uses the new orderer. sudo() keeps env.uid
        # (chatter author stays the returning user) but bypasses the
        # contractor record rule, which would otherwise reject the
        # contractor's own write once the team no longer includes them. Must
        # run last: after this the contractor may not see the record at all.
        if entering_atersand:
            team_to_record_ids = {}
            for record in self:
                team = stage_manager.resolve_return_team(record)
                if team and record.maintenance_team_id != team:
                    team_to_record_ids.setdefault(team.id, []).append(record.id)
            for team_id, record_ids in team_to_record_ids.items():
                self.browse(record_ids).sudo().write(
                    {"maintenance_team_id": team_id}
                )

        return result

    def _track_loan_product_changes(self, vals):
        """Track loan product changes for existing records."""
        loan_product_messages = {}

        if "has_loan_product" not in vals and "loan_product_details" not in vals:
            return loan_product_messages

        for record in self:
            # Current state (before this write)
            old_has_loan = record.has_loan_product
            old_details = record.loan_product_details or ""

            # New state (after this write)
            new_has_loan = vals.get("has_loan_product", old_has_loan)
            new_details = vals.get("loan_product_details", old_details) or ""

            message = None

            # Loan product being returned (toggle OFF)
            if not new_has_loan and old_has_loan:
                message = (
                    f"Låneprodukt återlämnad: {old_details}"
                    if old_details
                    else "Låneprodukt återlämnad"
                )

            # Loan product being issued (toggle ON with details)
            elif new_has_loan and not old_has_loan and new_details:
                message = f"Låneprodukt utlämnad: {new_details}"

            # Details added to already-active loan product
            elif new_has_loan and old_has_loan and not old_details and new_details:
                message = f"Låneprodukt utlämnad: {new_details}"

            # Details updated while loan product is active
            elif (
                new_has_loan
                and old_has_loan
                and old_details
                and new_details != old_details
            ):
                message = f"Låneprodukt uppdaterad: {new_details}"

            if message:
                loan_product_messages[record.id] = message

        return loan_product_messages

    def _post_loan_product_messages(self, loan_product_messages):
        """Post loan product change messages to records."""
        for record in self:
            if record.id in loan_product_messages:
                html_content = (
                    f"<div><strong>{loan_product_messages[record.id]}</strong></div>"
                )
                record.message_post(
                    body=Markup(html_content),
                    message_type="notification",
                    subtype_xmlid="mail.mt_note",
                )

    # ============================================================================
    # INTEGRATION METHODS
    # ============================================================================

    def open_time_report_wizard(self):
        self.ensure_one()
        if ExternalContractorService(self.env).is_external_contractor():
            # The view hides the button; this guards RPC callers.
            raise AccessError(
                "Tidsrapportering är inte tillgänglig för externa entreprenörer."
            )
        property_code = ManagementAreaService.get_property_code(self)
        wizard = self.env["maintenance.time.report.wizard"].create(
            {
                "maintenance_request_id": self.id,
                "property_code": property_code,
                "property_missing": not property_code,
                "cost_center_code": self.cost_center_code,
                "work_order_id": f"{WORK_ORDER_PREFIX}{self.id}",
            }
        )
        return wizard._reopen()

    def activity_update(self):
        """Override to completely suppress automatic maintenance activity creation.

        This prevents the creation of the specific 'Maintenance Request' activity
        that would normally be created when schedule_date is set. This activity
        is of type 'maintenance.mail_act_maintenance_request'.

        The suppression happens regardless of what triggers the activity_update()
        call (schedule_date, user_id, stage_id, etc.).

        Manual activities can still be created normally through the UI or API.
        """
        # Complete suppression of automatic maintenance activities
        # Simply return without calling super() to skip all activity operations
        return

    def open_customer_card(self):
        self.ensure_one()
        if not self.contact_code:
            return

        base_url = self.env["ir.config_parameter"].get_param(
            "onecore_frontend_url",
            "https://onecore.mimer.nu",
        )

        url = f"{base_url}/hyresgaster/{self.contact_code}"

        return {
            "type": "ir.actions.act_url",
            "url": url,
            "target": "new",
        }

    def call_phone_number(self):
        self.ensure_one()
        if not self.phone_number:
            return

        phone = self.phone_number.replace(" ", "").replace("-", "")

        self.message_post(
            body=f"Ringde hyresgästen på {self.phone_number}",
            message_type="notification",
            subtype_xmlid="mail.mt_note",
        )

        return {
            "type": "ir.actions.act_url",
            "url": f"tel:{phone}",
            "target": "self",
        }

    def open_google_maps(self):
        self.ensure_one()
        if not self.address:
            return

        formatted_address = urllib.parse.quote(self.address)
        url = f"https://maps.google.com/?q={formatted_address}"

        return {
            "type": "ir.actions.act_url",
            "url": url,
            "target": "new",
        }

    def open_component_wizard(self):
        self.ensure_one()
        # Create wizard explicitly so it has a real ID before loading components
        wizard = (
            self.env["maintenance.component.wizard"]
            .with_context(default_maintenance_request_id=self.id)
            .create(
                {
                    "maintenance_request_id": self.id,
                }
            )
        )
        return {
            "name": "Uppdatera/lägg till Komponent",
            "type": "ir.actions.act_window",
            "res_model": "maintenance.component.wizard",
            "res_id": wizard.id,
            "view_mode": "form",
            "view_type": "form",
            "views": [(False, "form")],
            "target": "new",
            "context": {"dialog_size": "extra-large"},
        }

    # ============================================================================
    # DISTRIKT / RESURSGRUPP
    # ============================================================================

    def action_assign_district_team(self):
        """"Tilldela resursgrupp": set the team paired with the request's
        district (OneCore cost center), fetching the district first when the
        request doesn't carry one yet (legacy requests)."""
        self.ensure_one()
        if ExternalContractorService(self.env).is_external_contractor():
            # The view hides the button; this guards RPC callers.
            raise UserError(
                "Endast interna användare kan tilldela resursgrupp utifrån distrikt."
            )
        result = ManagementAreaService(self.env).assign_team(self)
        if result["error"]:
            return self._district_team_notification(result["error"], "warning")
        team_name = result["team"].name
        if not result["changed"]:
            return self._district_team_notification(
                f"Ärendet ligger redan på {team_name}.", "info"
            )
        return self._district_team_notification(
            f"Resursgrupp satt till {team_name}.", "success"
        )

    @staticmethod
    def _district_team_notification(message, notification_type):
        # Needed for every outcome: the warning case may have just fetched
        # the district
        return OneCoreMaintenanceRequest._notification_and_reload(
            "Tilldela resursgrupp", message, notification_type
        )

    @staticmethod
    def _notification_and_reload(title, message, notification_type):
        # "next" is what makes the form show the new values without a manual
        # reload: a button that returns nothing gets act_window_close from the
        # web client, which triggers the record reload; a client action does
        # not. display_notification returns params.next, and the action service
        # runs it with the same onClose. Same pattern as hr_recruitment,
        # l10n_in and mail in stock Odoo. On maintenance.request the form's
        # button patch (onecore_web_extension no_autosave.js) reloads on that
        # act_window_close too, unless the form has unsaved changes.
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": title,
                "message": message,
                "type": notification_type,
                "sticky": False,
                "next": {"type": "ir.actions.act_window_close"},
            },
        }

    @api.model
    def _cron_sync_kvv_areas(self):
        """Scheduled action (nightly): refresh the kvartersvärds- and
        distriktschefsmasters so both follow OneCore without any HTTP on the
        read path. One call for all 33 areas plus one tree per district."""
        service = ManagementAreaService(self.env)
        return service.sync_kvv_areas() + service.sync_cost_centers()

    @api.model
    def _cron_backfill_management_area(self, limit=5000):
        """Scheduled action (hourly): snapshot distrikt/kvartersvärdsområde on
        requests that lack one (created before the feature or while OneCore
        was down). Display only — never changes Resursgrupp/Resurs.

        The batch is large because the cost is the cost-center trees, fetched
        once per run, not per request."""
        return ManagementAreaService(self.env).backfill_batch(limit=limit)
