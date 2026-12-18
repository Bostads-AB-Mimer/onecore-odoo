import base64
import binascii
import urllib.parse
import uuid
import logging
import json
from datetime import timedelta

import requests
from markupsafe import Markup
from odoo import api, fields, models, _
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.fields import Domain
from odoo.orm.utils import parse_field_expr
from odoo.tools import SQL, is_html_empty

from ...onecore_api import core_api
from .handlers import HandlerFactory, BaseMaintenanceHandler
from .utils import validators
from .utils.helpers import close_request_reason_html
from .utils.priority import priority_days_from, priority_label_for
from .utils.sql_collation import collate_if_available, ensure_column_collation
from .maintenance_time_report_wizard import WORK_ORDER_PREFIX
from .services import (
    FieldChangeTracker,
    RecordManagementService,
    FormFieldService,
    ExternalContractorService,
    MaintenanceStageManager,
    ManagementAreaService,
    OneCoreFlagSyncService,
    OrderingDepartmentService,
    CancellationService,
    CustomerInfoService,
    HomeActionService,
)
from .constants import (
    SORTED_SPACES,
    SEARCH_TYPES,
    PRIORITY_PRESETS,
    PRIORITY_CUSTOM,
    PRIORITY_MAX_WEEKS,
    CREATION_ORIGINS,
    FORM_STATES,
    CUSTOMER_MESSAGE_TYPE,
    RECEIPT_TO_TENANT_MESSAGE_TYPE,
    CLOSE_REQUEST_FROM_TENANT_MESSAGE_TYPE,
    CLOSE_REQUEST_CONFLICT_PREFIX,
    LOCATION_LINK_FIELDS,
    MISSING_NAME_PLACEHOLDER,
    SUPPLIER_MESSAGE_SORT_FIELD,
    SERVER_SET_FIELDS,
    OPEN_ALL_GROUPS_CONTEXT_KEY,
    CANCELLED_COLUMN_CONTEXT_KEY,
    CANCELLED_COLUMN_VALUE,
    CANCELLED_COLUMN_LABEL,
    SWEDISH_COLLATION,
    SWEDISH_COLLATION_ICU_LOCALE,
    NAME_SORTED_MANY2ONES,
    SWEDISH_SORTED_FIELD_TYPES,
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


def _first_location_value(*values):
    """The first value that names a place, or False.

    Empty strings, whitespace and the "Namn saknas" placeholder the search
    handlers store for a missing name are skipped.
    """
    for value in values:
        if value and value.strip() and value.strip() != MISSING_NAME_PLACEHOLDER:
            return value.strip()
    return False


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
    # A tenant's close request first — the only signal that asks for a
    # decision rather than an acknowledgement (MIM-2036) — then customer
    # messages, "ska sorteras högst upp i kanban vyn", then a Ny kundinfo mark
    # set by a handläggare, then unread supplier messages (left out for
    # external contractors, see _order_to_sql), then a newly added tenant. _order
    # takes stored columns only, hence the stored booleans rather than their
    # non-stored has_unread_* mirrors.
    _order = "close_request_pending desc, customer_message_unread desc, customer_info_marked desc, supplier_message_unread desc, recently_added_tenant desc, request_date desc"
    _unaccent = True

    # ============================================================================
    # CORE FIELDS
    # ============================================================================

    uuid = fields.Char(
        string="UUID", default=lambda self: str(uuid.uuid4()), readonly=True, copy=False
    )

    def _default_team_oldest_first(self):
        # The stock default takes the first group in _order, which is by name.
        Team = self.env["maintenance.team"]
        team = Team.search(
            [("company_id", "=", self.env.company.id)], order="id", limit=1
        )
        return (team or Team.search([], order="id", limit=1)).id

    maintenance_team_id = fields.Many2one(default=_default_team_oldest_first)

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
    performed_date = fields.Datetime("Utfört datum", store=True, readonly=True)
    closed_date = fields.Datetime("Avslutat datum", store=True, readonly=True)
    returned_date = fields.Datetime("Återsänt datum", store=True, readonly=True)
    hidden_from_my_pages = fields.Boolean(
        "Dold från Mimer.nu", store=True, default=False
    )
    # Cancelled (Makulerad). Written only through CancellationService.
    archive = fields.Boolean(
        string="Makulerad",
        help="Ett makulerat ärende är inställt. Det syns i kolumnen Makulerade "
        "och är dolt på Mina sidor.",
        copy=False,
    )
    # Set when Makulera hid the ärende on Mina sidor, so Återöppna shows it
    # again only then. Cleared when a user changes hidden_from_my_pages.
    cancel_hid_from_my_pages = fields.Boolean(
        string="Dold på Mina sidor av makulering", copy=False
    )
    can_cancel = fields.Boolean(compute="_compute_can_cancel")
    # Stock's kanban_state ball is not shown. Stock write() resets it to
    # normal on every stage change, which its tracking would log in the
    # chatter; selection and default stay stock's.
    kanban_state = fields.Selection(tracking=False)
    # The Markera som ny kundinfo button's visibility (CustomerInfoService).
    can_mark_customer_info = fields.Boolean(
        compute="_compute_can_mark_customer_info"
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
    # The Utförd and Avslutad stages, for the browser's loan product question.
    performed_stage_id = fields.Many2one(
        "maintenance.stage", compute="_compute_loan_question_stages"
    )
    closed_stage_id = fields.Many2one(
        "maintenance.stage", compute="_compute_loan_question_stages"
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
        PRIORITY_PRESETS,
        string="Prioritet",
        store=True,
    )
    priority_weeks = fields.Integer(
        "Antal veckor",
        store=True,
        help="Antal veckor till förfallodatum. Används endast när prioritet är"
        " 'Antal veckor'.",
    )
    # The day count is the arithmetic priority_expanded used to carry itself.
    # It is 0 both for Akut and for an ärende with no priority at all, because
    # fields.Integer cannot hold NULL (odoo/orm/fields_numeric.py:32). Ask
    # priority_expanded, never this, whether a priority is set.
    priority_days = fields.Integer(
        "Prioritet (dagar)",
        compute="_compute_priority_days",
        store=True,
        readonly=True,
    )
    priority_label = fields.Char(
        "Prioritet",
        compute="_compute_priority_label",
        store=True,
        readonly=True,
    )
    due_date = fields.Date(
        "Förfallodatum",
        compute="_compute_due_date",
        inverse="_inverse_due_date",
        store=True,
        readonly=False,
    )
    # copy=False: a duplicate is created here, not on Mina sidor.
    creation_origin = fields.Selection(
        CREATION_ORIGINS,
        string="Skapad från",
        default="internal",
        store=True,
        copy=False,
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
    customer_message_ack_at = fields.Datetime(
        string="Meddelande från kund kvitterat",
        help="Senaste tidpunkt någon kvitterade ett meddelande från kund. "
        "Delas av alla användare — Mimer-handläggare och externa "
        "entreprenörer — som har tillgång till ärendet (MIM-1960).",
    )
    # Ny kundinfo marked by a handläggare without a change of status
    # (CustomerInfoService). Stored, so _order and the card numbers can use
    # it; set and cleared by the server only (SERVER_SET_FIELDS).
    customer_info_marked = fields.Boolean(
        "Ny kundinfo markerad",
        default=False,
        copy=False,
        readonly=True,
    )
    has_unread_new_customer_info = fields.Boolean(
        string="Okvitterad ny kund",
        compute="_compute_has_unread_new_customer_info",
        store=False,
    )
    last_customer_message_at = fields.Datetime(
        string="Senaste meddelande från kund",
        help="Sätts automatiskt när ett meddelande från kund kommer in via "
        "Mina sidor. Driver sorteringen i kanbanvyn.",
    )
    # Stored, so _order can promote requests with an outstanding customer
    # message — a non-stored computed field cannot be ordered on. Shared
    # across audiences (MIM-1960): one boolean, not one per side.
    customer_message_unread = fields.Boolean(
        string="Okvitterat kundmeddelande",
        compute="_compute_customer_message_unread",
        store=True,
    )
    has_unread_customer_message = fields.Boolean(
        string="Okvitterat meddelande från kund",
        compute="_compute_has_unread_customer_message",
        store=False,
    )
    # Newest flagged note by an external contractor, stamped by message_post.
    # Kept when the note is deleted, like last_customer_message_at: the signal
    # stays until someone at Mimer acknowledges it.
    last_supplier_message_at = fields.Datetime(
        string="Senaste meddelande från leverantör",
        readonly=True,
        copy=False,
    )
    # Stored, so _order can promote it and the resource group card can count
    # it. One shared fact for Mimer: the first handler to acknowledge clears it.
    supplier_message_unread = fields.Boolean(
        string="Okvitterat meddelande från leverantör",
        compute="_compute_supplier_message_unread",
        store=True,
    )
    # MIM-2036 — "Hyresgäst vill avsluta". Two timestamps rather than a flag,
    # the same shape as last_customer_message_at / customer_message_ack_at: a
    # new request after a decline re-raises the signal simply by being newer
    # than the last resolution, with nothing to reset.
    close_requested_at = fields.Datetime(
        string="Avslut begärt av hyresgäst",
        readonly=True,
        copy=False,
        help="Sätts när hyresgästen ber om att få ärendet avslutat via Mina sidor.",
    )
    close_request_resolved_at = fields.Datetime(
        string="Begäran om avslut hanterad",
        readonly=True,
        copy=False,
        help="Sätts när begäran avslås, när ärendet avslutas på begäran eller när "
        "ärendet flyttas till Avslutad på annat sätt.",
    )
    # Stored, so _order can promote it and the kanban/mobile cards can read it
    # without a compute per card.
    close_request_pending = fields.Boolean(
        string="Hyresgäst vill avsluta",
        compute="_compute_close_request_pending",
        store=True,
    )
    # Stored snapshot written only by OneCoreFlagSyncService (create path +
    # cron). Computing it per record would fire one OneCore call per kanban
    # card, which is why it used to be form-only (MIM-1959).
    requires_pest_control = fields.Boolean(
        string="Spärr skadedjur",
        store=True,
        readonly=True,
        default=False,
    )
    floor_plan_image_url = fields.Char(
        store=False, readonly=True, compute="_compute_floor_plan"
    )
    form_state = fields.Selection(FORM_STATES, compute="_compute_form_state")

    # ============================================================================
    # MANAGEMENT AREA — distrikt / kvartersvärdsområde (OneCore snapshot)
    # ============================================================================
    # Written on the write path only (create, "Tilldela resursgrupp", backfill
    # cron) by ManagementAreaService — never computed on read (MIM-1869).
    # kvv_area_name can be empty in OneCore and captions are not unique:
    # group and pair on the codes, show the names as labels.
    kvv_area_code = fields.Char(
        "Kvartersvärdsområde (kod)",
        readonly=True,
        falsy_value_label="Inget område",
    )
    kvv_area_name = fields.Char("Kvartersvärdsområde (namn)", readonly=True)
    kvv_area_display = fields.Char(
        "Kvartersvärdsområde", compute="_compute_kvv_area_display"
    )
    cost_center_code = fields.Char("Distrikt (kod)", readonly=True, index=True)
    cost_center_name = fields.Char("Distrikt (namn)", readonly=True)
    cost_center_display = fields.Char(
        "Tillhör distrikt", compute="_compute_cost_center_display"
    )
    # Shows "Tilldela resursgrupp" in the form; see ASSIGN_DISTRICT_TEAM_PARAM.
    assign_district_team_enabled = fields.Boolean(
        "Tilldela resursgrupp påslagen",
        compute="_compute_assign_district_team_enabled",
    )
    # Shows "Tilldela kvartersvärd" in the form; see ASSIGN_KVV_RESPONSIBLE_PARAM.
    assign_kvv_responsible_enabled = fields.Boolean(
        "Tilldela kvartersvärd påslagen",
        compute="_compute_assign_kvv_responsible_enabled",
    )
    # Set on district groups only; the form hides "Tilldela kvartersvärd" without it.
    maintenance_team_cost_center_code = fields.Char(
        related="maintenance_team_id.cost_center_code"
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
    # ORDERING DEPARTMENT — beställande avdelning (MIM-1970, MIM-2011)
    # ============================================================================
    # Who ordered the request, as opposed to who it currently sits with
    # (maintenance_team_id). A department (the orderer's AD unit), not a
    # resource group: a resource group is a work queue, the department is the
    # organisational unit the business wants to follow up on. Stamped by
    # OrderingDepartmentService on the write path only — create, the backfill
    # cron, and a move to another resource group (pass_on) — and
    # deliberately never derived on read:
    #   1. Deriving at read time rewrites history: "ordered by Distrikt Öst in
    #      March" must not become another answer in May because the person
    #      changed department.
    #   2. Mina sidor-ärenden arrive over XML-RPC with a technical integration
    #      user as create_uid, which has no department. Those resolve from
    #      creation_origin to a system parameter instead.
    # copy=False: a duplicate is ordered by whoever duplicates it, and is
    # stamped again at create.
    owner_user_id = fields.Many2one(
        string="Beställare",
        copy=False,
        index="btree_not_null",
        falsy_value_label="Ingen beställare",
        help="Den som beställde ärendet: den som skapade det. Saknar ärendet "
        "en beställare som kan följa upp det blir den som skickar det vidare "
        "till en annan resursgrupp beställare. Det gäller ärenden från Mina "
        "sidor, ärenden som Kundcenter förmedlat, besiktningar, ärenden vars "
        "skapare har slutat och ärenden som någon redan tagit över på det "
        "sättet.",
    )
    # copy=False: a duplicate starts without a Resurs, so it is not assigned
    # to, and followed by, the original's Resurs. The falsy_value_label names
    # the empty group when grouping by Resurs.
    user_id = fields.Many2one(
        copy=False, index="btree_not_null", falsy_value_label="Ej tilldelad"
    )
    ordering_department = fields.Char(
        "Beställande enhet",
        readonly=True,
        copy=False,
        # The backfill cron's filter column and the group-by key behind
        # MIM-1975/1976/1977.
        index=True,
        help="Enheten (enligt AD) som beställde ärendet. Sätts när ärendet "
        "skapas. Ärenden från Mina sidor registreras på Mina sidor och ärenden "
        "som Kundcenter förmedlat på Förmedlat av Kundcenter. Byts Beställare "
        "när ärendet skickas vidare till en annan resursgrupp (inte "
        "Kundcenter, som bara fördelar) får ärendet den nya beställarens "
        "enhet. Skiljer sig från Resursgrupp, som är den grupp ärendet ligger "
        "hos just nu.",
    )
    ordering_backfilled_at = fields.Datetime(
        "Beställare härledd i efterhand",
        readonly=True,
        copy=False,
        help="Satt av backfill-jobbet. Är det ifyllt tillsammans med en "
        "beställande avdelning är avdelningen en gissning, härledd ur vem som "
        "skapade ärendet och vilken avdelning den personen har idag — inte "
        "registrerad när ärendet skapades. Är det ifyllt utan avdelning har "
        "jobbet tittat på ärendet men skaparen saknar avdelning. Tomt = "
        "ärendet stämplades vid create och är alltså ingen gissning.",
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
    priority_required_by_team = fields.Boolean(
        string="Priority required by team",
        compute="_compute_priority_required_by_team",
    )

    # Links the form renders as plain anchors that open in a new tab
    # (widget mimer_icon_link), so the ärende stays open with its unsaved
    # changes and the user can open them in a new window themselves.
    customer_card_url = fields.Char(
        string="Kundkort i OneCore", compute="_compute_customer_card_url"
    )
    place_address = fields.Char("Platsens adress", compute="_compute_place_address")
    google_maps_url = fields.Char(
        string="Google Maps", compute="_compute_google_maps_url"
    )

    # Adress and Fastighet for every Utrymme, from the most exact location
    # snapshot on the ärende. Stored so the list can search, sort and group on
    # them. Kept out of the create form, where the location links don't point
    # at the ärende's snapshots yet (FormFieldService); the form shows
    # rental_property_address / rental_property_estate instead. The address
    # column sorts with the Swedish, number-aware collation that init() sets.
    address = fields.Char(
        "Adress",
        compute="_compute_location",
        store=True,
        index="trigram",
    )
    estate = fields.Char(
        "Fastighet",
        compute="_compute_location",
        store=True,
    )

    # ============================================================================
    # HELPER METHODS
    # ============================================================================

    def init(self):
        super().init()
        ensure_column_collation(
            self.env.cr,
            self._table,
            "address",
            SWEDISH_COLLATION,
            SWEDISH_COLLATION_ICU_LOCALE,
        )

    def get_core_api(self):
        return core_api.CoreApi(self.env)

    def _order_to_sql(self, order, query, alias=None, reverse=False):
        # An external contractor's list keeps its order when they write to
        # Mimer: drop the supplier message term from whatever order reaches
        # the ORM. Term by term, because web_read_group rebuilds the order of
        # grouped views from _order's terms.
        order = order or self._order
        if ExternalContractorService(self.env).is_external_contractor():

            def without_supplier_term(order_str):
                return ",".join(
                    term
                    for term in order_str.split(",")
                    if term.split()[:1] != [SUPPLIER_MESSAGE_SORT_FIELD]
                )

            order = without_supplier_term(order) or without_supplier_term(self._order)
        return super()._order_to_sql(order, query, alias=alias, reverse=reverse)

    def _order_field_to_sql(self, alias, field_name, direction, nulls, query):
        # A column sorts on what it shows. What is not handled here, and any
        # "field.property" term, keeps Odoo's order.
        fname, property_name = parse_field_expr(field_name)
        field = self._fields.get(fname)
        exprs = []
        if property_name or not field:
            pass
        elif fname in NAME_SORTED_MANY2ONES:
            exprs = self._name_order_sql(alias, fname, query)
        elif fname == "priority_label":
            exprs = [self._priority_order_sql(alias, query)]
        elif fname == "cost_center_display":
            # As _compute_cost_center_display.
            district = SQL(
                "NULLIF(CONCAT_WS(' - ', NULLIF(%s, ''), NULLIF(%s, '')), '')",
                self._field_to_sql(alias, "cost_center_code", query),
                self._field_to_sql(alias, "cost_center_name", query),
            )
            exprs = [collate_if_available(self.env.cr, district, SWEDISH_COLLATION)]
        elif fname == "kvv_area_display":
            # As _compute_kvv_area_display.
            area = SQL(
                "COALESCE(NULLIF(%s, ''), NULLIF(%s, ''))",
                self._field_to_sql(alias, "kvv_area_code", query),
                self._field_to_sql(alias, "kvv_area_name", query),
            )
            exprs = [collate_if_available(self.env.cr, area, SWEDISH_COLLATION)]
        elif fname == "kvv_area_responsible":
            exprs = [self._kvv_responsible_order_sql(alias, query)]
        elif field.type in SWEDISH_SORTED_FIELD_TYPES:
            # Raises ValueError for a non-stored compute, which keeps it
            # unsortable.
            value = self._field_to_sql(alias, fname, query)
            exprs = [collate_if_available(self.env.cr, value, SWEDISH_COLLATION)]

        if not exprs:
            return super()._order_field_to_sql(
                alias, field_name, direction, nulls, query
            )
        # A grouped query must also group by what it orders on.
        query._order_groupby.extend(exprs)
        return SQL(", ").join(
            SQL("%s %s %s", expr, direction, nulls) for expr in exprs
        )

    def _name_order_sql(self, alias, fname, query) -> list[SQL]:
        comodel, coalias = self._fields[fname].join(self, alias, query)
        return [
            collate_if_available(
                self.env.cr,
                comodel._field_to_sql(coalias, name, query),
                SWEDISH_COLLATION,
            )
            for name in NAME_SORTED_MANY2ONES[fname]
        ] + (
            # Groups with the same name keep a stable order.
            [self._field_to_sql(alias, fname, query)]
            if fname == "maintenance_team_id"
            else []
        )

    def _priority_order_sql(self, alias, query) -> SQL:
        # priority_days is 0 both for Akut and for no priority at all, so
        # priority_label says whether a priority is set.
        return SQL(
            "CASE WHEN %s IS NULL THEN NULL ELSE %s END",
            self._field_to_sql(alias, "priority_label", query),
            self._field_to_sql(alias, "priority_days", query),
        )

    def _kvv_responsible_order_sql(self, alias, query) -> SQL:
        # sudo as in _compute_kvv_area_responsible. The code is unique, so the
        # join adds no rows.
        areas = self.env["maintenance.kvv.area"].sudo()
        kvv_alias = query.make_alias(alias, "kvv_area")
        query.add_join(
            "LEFT JOIN",
            kvv_alias,
            areas._table,
            SQL(
                "%s = %s",
                self._field_to_sql(alias, "kvv_area_code", query),
                areas._field_to_sql(kvv_alias, "code", query),
            ),
        )
        responsible = SQL(
            "NULLIF(%s, '')",
            areas._field_to_sql(kvv_alias, "responsible_name", query),
        )
        return collate_if_available(self.env.cr, responsible, SWEDISH_COLLATION)

    @api.model
    @api.readonly
    def web_search_read(
        self, domain, specification, offset=0, limit=None, order=None, count_limit=None
    ):
        # Ärenden with the same value in the chosen column follow the standard
        # order, and then newest first so that paging is stable.
        if order:
            chosen = [term.split()[:1] for term in order.split(",")]
            rest = [
                term.strip()
                for term in self._order.split(",")
                if term.split()[:1] not in chosen
            ]
            if ["id"] not in chosen:
                rest.append("id desc")
            order = ", ".join([order, *rest])
        return super().web_search_read(
            domain,
            specification,
            offset=offset,
            limit=limit,
            order=order,
            count_limit=count_limit,
        )

    @api.depends(
        "rental_property_id.address",
        "rental_property_id.estate",
        "parking_space_id.address",
        "parking_space_id.property_name",
        "staircase_id.name",
        "facility_id.name",
        "facility_id.building_name",
        "facility_id.property_name",
        "building_id.name",
        "building_id.property_name",
        "property_id.designation",
    )
    def _compute_location(self):
        # Fastighet: lägenhet, fastighet, byggnad, lokal, bilplats.
        # Adress: the most exact place, then the Fastighet, so an ärende with
        # only a fastighet, or a lokal or bilplats without a name or address,
        # still shows where it is.
        for record in self:
            estate = _first_location_value(
                record.rental_property_id.estate,
                record.property_id.designation,
                record.building_id.property_name,
                record.facility_id.property_name,
                record.parking_space_id.property_name,
            )
            record.estate = estate
            record.address = _first_location_value(
                record.rental_property_id.address,
                record.parking_space_id.address,
                record.staircase_id.name,
                record.facility_id.name,
                record.facility_id.building_name,
                record.building_id.name,
                estate,
            )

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

    def _compute_assign_district_team_enabled(self):
        enabled = ManagementAreaService(self.env).assign_team_enabled()
        for record in self:
            record.assign_district_team_enabled = enabled

    def _compute_assign_kvv_responsible_enabled(self):
        enabled = ManagementAreaService(self.env).assign_kvv_responsible_enabled()
        for record in self:
            record.assign_kvv_responsible_enabled = enabled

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

    @api.depends("space_caption", *LOCATION_LINK_FIELDS)
    def _compute_form_state(self):
        service = RecordManagementService(self.env)
        for record in self:
            place = service.place_without_object(record)
            if place:
                record.form_state = place
            elif record.space_caption == "Bilplats":
                record.form_state = "parking-space"
            elif record.space_caption == "Fastighet":
                record.form_state = "property"
            elif record.space_caption in [
                "Byggnad",
                "Uppgång",
                "Vind",
                "Källare",
                "Cykelförråd",
                "Gården/Utomhus",
                "Övrigt",
            ]:
                record.form_state = "building"
            elif record.space_caption in [
                "Tvättstuga",
                "Miljöbod",
                "Lekplats",
            ]:
                record.form_state = "maintenance-unit"
            elif record.space_caption == "Lokal":
                record.form_state = "facility"
            elif record.space_caption in [
                "Lägenhet",
            ]:
                record.form_state = "rental-property"
            else:
                # Fallback for any undefined space_caption
                record.form_state = "rental-property"

    @api.depends("space_caption", "address", *LOCATION_LINK_FIELDS)
    def _compute_place_address(self):
        service = RecordManagementService(self.env)
        for record in self:
            record.place_address = (
                record._origin.address
                if service.place_without_object(record)
                else False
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

    @api.depends("create_date", "lease_id")
    def _compute_empty_tenant(self):
        for record in self:
            record.empty_tenant = bool(record.create_date) and not record.lease_name

    @api.depends(
        "message_ids.date",
        "message_ids.author_id",
        "message_ids.message_type",
        "message_ids.subtype_id",
        "message_ids.informs_opposite_party",
        "supplier_message_unread",
        "internal_dialog_ack_at",
    )
    def _compute_dialog_indicators(self):
        # Bidirectional orange-chip for the log-note dialog between internal
        # Mimer handlers and external contractors. Mimer's side mirrors the
        # stored supplier_message_unread, so the chip, the sort and the
        # resource group card agree. The contractor's side is message-based;
        # its rules live in _dialog_unread_message_ids (shared with
        # mail.message).
        is_external = ExternalContractorService(self.env).is_external_contractor()
        for record in self:
            record.has_unread_supplier_dialog = (
                not is_external and record.supplier_message_unread
            )
            record.has_unread_internal_dialog = False

        if not self or not is_external:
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

        unread_res_ids = set(
            messages.filtered(lambda m: m.id in unread_ids).mapped("res_id")
        )
        for record in self:
            if record.id in unread_res_ids:
                record.has_unread_internal_dialog = True

    def message_post(self, **kwargs):
        message = super().message_post(**kwargs)
        # Stored so _order can promote the request — a per-user computed field
        # cannot be ordered on. sudo() because the poster is the work-order
        # service's integration account, which need not hold write access on
        # every field of the request.
        if message.message_type == CUSTOMER_MESSAGE_TYPE:
            # Only ever advance the anchor. A from_tenant message can in
            # principle be posted with a backdated date (an import, a replay);
            # assigning unconditionally would then move the anchor below an
            # existing acknowledgement and silently swallow a newer, genuinely
            # unread message.
            if not self.last_customer_message_at or (
                message.date > self.last_customer_message_at
            ):
                self.sudo().write({"last_customer_message_at": message.date})
        elif self._supplier_dialog_notes(message):
            # sudo(): write() takes this stamp from the superuser only.
            record = self.sudo()
            # Server time, never message.date: the poster can send any date.
            # A backdated one would land before the acknowledgement and pass
            # as read; one ahead of now could not be acknowledged.
            stamp = fields.Datetime.now()
            # Datetimes are kept to the second: a note in the same second as
            # the acknowledgement is taken to have arrived after it.
            if stamp == record.supplier_dialog_ack_at:
                stamp += timedelta(seconds=1)
            # Only ever advance the stamp, as above.
            if not record.last_supplier_message_at or (
                stamp > record.last_supplier_message_at
            ):
                record.write({"last_supplier_message_at": stamp})
        return message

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
    def _supplier_dialog_notes(self, messages, by_supplier=True):
        """Return the dialog notes among ``messages`` written by an external
        contractor (``by_supplier=False``: written by Mimer instead).

        A dialog note is a log note (``mail.mt_note`` comment) on a
        maintenance.request that its author flagged with
        ``informs_opposite_party``. Independent of the current user: shared by
        message_post, _dialog_unread_message_ids and the upgrade backfill.
        Archived contractors still count as contractors.
        """
        no_notes = self.env["mail.message"]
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
            return no_notes

        external_group = self.env.ref(
            "onecore_maintenance_extension.group_external_contractor",
            raise_if_not_found=False,
        )
        note_subtype = self.env.ref("mail.mt_note", raise_if_not_found=False)
        if not external_group or not note_subtype:
            return no_notes

        candidates = candidates.filtered(lambda m: m.subtype_id.id == note_subtype.id)
        if not candidates:
            return no_notes

        # Classify message authors as external. sudo() so correctness does not
        # depend on whether the requesting user may read other users' groups.
        external_users = (
            self.env["res.users"]
            .sudo()
            .with_context(active_test=False)
            .search(
                [
                    ("partner_id", "in", candidates.author_id.ids),
                    ("all_group_ids", "in", external_group.id),
                ]
            )
        )
        external_partner_ids = set(external_users.partner_id.ids)
        return candidates.filtered(
            lambda m: (m.author_id.id in external_partner_ids) == by_supplier
        )

    @api.model
    def _dialog_unread_message_ids(self, messages):
        """Return the ids of ``messages`` that are unread dialog notes for the
        side the current user belongs to (Mimer handlers vs external
        contractors).

        A message counts when it is a dialog note (see
        ``_supplier_dialog_notes``) authored by the *opposite* side, and posted
        after that side last acknowledged the dialog. Acknowledgement is a
        single per-side timestamp on the request, so one staffer marking it
        read clears it for everyone on their side. The current user only selects
        which side's view to compute; this is not per-user read state. Shared
        by ``_compute_dialog_indicators`` and
        ``mail.message._compute_is_dialog_unread_for_side`` so the rules live
        in exactly one place.
        """
        is_external = ExternalContractorService(self.env).is_external_contractor()
        # Only the opposite party's notes count.
        candidates = self._supplier_dialog_notes(messages, by_supplier=not is_external)
        if not candidates:
            return set()

        ack_field = "internal_dialog_ack_at" if is_external else "supplier_dialog_ack_at"

        # Per-request acknowledgement timestamp.
        request_ids = list(set(candidates.mapped("res_id")))
        ack_by_request = {req.id: req[ack_field] for req in self.browse(request_ids)}

        unread_ids = set()
        for message in candidates:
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

    @api.depends("recently_added_tenant")
    def _compute_has_unread_new_customer_info(self):
        # "Ny kund" (badge label; field/method names keep the older "new
        # customer info" wording, MIM-1953) means exactly what it says: the
        # tenant was back-filled from the OneCore API onto a request that had
        # none. Tenant messages moved to has_unread_customer_message
        # (MIM-1960).
        #
        # Shown to both audiences. It started as a Mimer-only data-quality
        # flag, but a newly attached tenant is equally actionable for an
        # external contractor — it is who they can now contact about the
        # ärende, and they already read the tenant's details on the same form.
        # No depends_context("uid"): the value is one shared fact, so keying
        # the compute cache per user would only fragment it (same reasoning as
        # customer_message_unread).
        for record in self:
            record.has_unread_new_customer_info = record.recently_added_tenant

    @api.depends("last_customer_message_at", "customer_message_ack_at")
    def _compute_customer_message_unread(self):
        # Stored, so no depends_context: one shared fact, not one per
        # audience (MIM-1960) — the first acknowledger from either side
        # silences it for everyone.
        for record in self:
            latest = record.last_customer_message_at
            ack = record.customer_message_ack_at
            record.customer_message_unread = bool(latest) and (not ack or latest > ack)

    @api.depends("last_supplier_message_at", "supplier_dialog_ack_at")
    def _compute_supplier_message_unread(self):
        # Same rule as customer_message_unread, acknowledged by Mimer's side
        # of the dialog only.
        for record in self:
            latest = record.last_supplier_message_at
            ack = record.supplier_dialog_ack_at
            record.supplier_message_unread = bool(latest) and (not ack or latest > ack)

    @api.depends("customer_message_unread")
    def _compute_has_unread_customer_message(self):
        # Non-stored mirror of the stored boolean — kept as a separate field
        # (rather than having views/JS read customer_message_unread directly)
        # so the name views and JS already use needs no changes.
        for record in self:
            record.has_unread_customer_message = record.customer_message_unread

    @api.depends("close_requested_at", "close_request_resolved_at")
    def _compute_close_request_pending(self):
        # One shared fact, like customer_message_unread — no depends_context.
        # request_close_from_tenant keeps a new request strictly after the last
        # resolution, so equal timestamps here always mean "resolved".
        for record in self:
            requested = record.close_requested_at
            resolved = record.close_request_resolved_at
            record.close_request_pending = bool(requested) and (
                not resolved or requested > resolved
            )

    def action_acknowledge_dialog(self):
        """Mark the log-note dialog read for the acking user's whole side.

        Acknowledgement is stored as one timestamp per side on the request, so
        every staffer on that side (all Mimer handlers, or all external
        contractors) shares it — one person marking read clears the chip and
        the highlight for the whole side.
        """
        self.ensure_one()
        self.check_access("write")
        now = fields.Datetime.now()
        if ExternalContractorService(self.env).is_external_contractor():
            self.internal_dialog_ack_at = now
        else:
            # sudo(): write() takes this stamp from the superuser only.
            self.sudo().supplier_dialog_ack_at = now
        # Non-stored computed fields don't invalidate automatically when the
        # stored ack field is written — force a recompute so the chatter button
        # and the kanban chip re-evaluate immediately.
        self.invalidate_recordset(
            ["has_unread_supplier_dialog", "has_unread_internal_dialog"]
        )
        self.env["mail.message"].invalidate_model(["is_dialog_unread_for_side"])
        return True

    def action_acknowledge_customer_message(self):
        """Mark the tenant's Mina-sidor message read for everyone (MIM-1960).

        One shared timestamp: the first person to acknowledge — from either
        Mimer or an external contractor's side — silences the status for
        both. The no-op guard below is what stops a second acknowledger: by
        the time anyone else clicks, has_unread_customer_message is already
        False, so reaching the write below means the acking user is first,
        and posting the receipt unconditionally there is correct — no
        "other side" guard is needed any more.
        """
        self.ensure_one()
        if not self.has_unread_customer_message:
            return True
        now = fields.Datetime.now()
        is_external = ExternalContractorService(self.env).is_external_contractor()
        self.customer_message_ack_at = now
        self._post_customer_message_receipt(is_external)
        # Non-stored computed field — writing the stored ack does not invalidate
        # it automatically, so force a recompute for the chatter button and the
        # kanban chip.
        self.invalidate_recordset(["has_unread_customer_message"])
        return True

    def _post_customer_message_receipt(self, is_external):
        """Confirm to the tenant that their message was read.

        Lands in the Odoo händelselogg immediately, and on Mina sidor once
        receipt_to_tenant is allowlisted in the work-order service's
        MESSAGE_DOMAIN — that is a read filter, so earlier receipts appear
        retroactively.

        Posted as the acking user, so the audit log records who acknowledged.

        The body names the organisation because Mina sidor used to show only
        the first word of the sender. MIM-2040 replaces that sender with
        "Mimer" or "Mimers Leverantör - <resursgrupp>" and mina-sidor stops
        truncating it, so once the whole chain is released the tenant sees the
        organisation twice — beside the message and inside it. Harmless, but
        the prefix has stopped earning its place; dropping it is a change to
        tenant-facing copy and belongs with whoever owns that wording.
        """
        self.ensure_one()
        sender = "Mimer"
        if is_external and self.maintenance_team_id:
            sender = self.maintenance_team_id.name
        return self.message_post(
            body=f"{sender} har mottagit ditt meddelande",
            message_type=RECEIPT_TO_TENANT_MESSAGE_TYPE,
            subtype_xmlid="mail.mt_note",
        )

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

    def action_acknowledge_new_customer_info(self):
        """Clear the "Ny kund" flag for everyone on the request.

        There is no timestamp: the signal *is* recently_added_tenant, so
        clearing the flag is the acknowledgement. Shared and first-click-wins
        across both audiences, the same rule as
        action_acknowledge_customer_message — the first person to click, Mimer
        handler or external contractor, silences it for everyone, and the
        `if` below makes the second clicker a no-op.

        Note the side effect a contractor's click now has: recently_added_tenant
        also drives _order (see _order at the top of this model), so clearing it
        drops the ärende back down Mimer's kanban as well. That is accepted —
        one shared signal means one shared dismissal. Unlike the
        customer-message ack, nothing is posted to the tenant here, so a second
        click cannot produce a duplicate receipt.
        """
        self.ensure_one()
        if self.recently_added_tenant:
            self.recently_added_tenant = False
        self.invalidate_recordset(["has_unread_new_customer_info"])
        return True

    def locate_unread_signal_message(self):
        """The id of the log message behind an unread Huvudnyckeländring or
        Ny kund signal, or False when none is found.

        Huvudnyckeländring: the first notification whose transaction started
        no later than master_key_changed_at and which is dated no earlier, i.e.
        the change note of the write that set the stamp. Ny kund: the first
        notification made in the transaction that created the tenant, i.e. the
        attach note. With both signals unread, the newer message wins. Searches
        as the caller, so record rules decide what is found.
        """
        self.ensure_one()
        self.check_access("read")
        notification_domain = [
            ("model", "=", self._name),
            ("res_id", "=", self.id),
            ("message_type", "=", "notification"),
        ]
        MailMessage = self.env["mail.message"]
        hits = MailMessage
        if self.has_unread_master_key_change:
            changed_at = self.master_key_changed_at
            hits |= MailMessage.search(
                notification_domain
                + [("create_date", "<=", changed_at), ("date", ">=", changed_at)],
                order="id",
                limit=1,
            )
        if self.has_unread_new_customer_info and self.tenant_id:
            hits |= MailMessage.search(
                notification_domain
                + [("create_date", "=", self.tenant_id.create_date)],
                order="id",
                limit=1,
            )
        return max(hits.ids) if hits else False

    # ============================================================================
    # MAKULERA / ÅTERÖPPNA (CancellationService)
    # ============================================================================

    def action_open_cancel_wizard(self):
        """Open the Makulera dialog, which asks for the reason."""
        self.ensure_one()
        self.check_access("write")
        CancellationService(self.env).check_can_change(self)
        return {
            "type": "ir.actions.act_window",
            "name": _("Makulera ärende"),
            "res_model": "maintenance.request.cancel.wizard",
            "view_mode": "form",
            "views": [(False, "form")],
            "target": "new",
            "context": {"default_request_id": self.id},
        }

    def action_reopen(self):
        """Återöppna: reopen a cancelled ärende in the stage it had."""
        self.check_access("write")
        CancellationService(self.env).reopen(self)
        return {"type": "ir.actions.client", "tag": "soft_reload"}

    # ============================================================================
    # NY KUNDINFO (CustomerInfoService)
    # ============================================================================

    def action_open_customer_info_wizard(self):
        """Open the Markera som ny kundinfo dialog, which asks for the note."""
        self.ensure_one()
        self.check_access("write")
        CustomerInfoService(self.env).check_can_mark(self)
        return {
            "type": "ir.actions.act_window",
            "name": _("Markera som ny kundinfo"),
            "res_model": "maintenance.request.customer.info.wizard",
            "view_mode": "form",
            "views": [(False, "form")],
            "target": "new",
            "context": {"default_request_id": self.id},
        }

    def action_acknowledge_customer_info_mark(self):
        """Markera som läst: clear the Ny kundinfo mark for everyone."""
        self.ensure_one()
        self.check_access("write")
        CustomerInfoService(self.env).acknowledge(self)
        return True

    def archive_equipment_request(self):
        """Stock's Cancel, replaced by Makulera, which asks for a reason."""
        raise UserError(
            _(
                "%(codes)s: använd knappen Makulera.",
                codes=", ".join(f"od-{record.id}" for record in self),
            )
        )

    def reset_equipment_request(self):
        """Stock's Reopen Request, replaced by Återöppna, which keeps the
        stage."""
        raise UserError(
            _(
                "%(codes)s: använd knappen Återöppna.",
                codes=", ".join(f"od-{record.id}" for record in self),
            )
        )

    # ============================================================================
    # CLOSE REQUEST FROM TENANT (MIM-2036)
    # ============================================================================
    # The tenant only asks; an Odoo user decides — action_accept_close_request
    # or the decline wizard — and any move to Avslutad also resolves the
    # request (MaintenanceStageManager.handle_stage_change).

    def _lock_for_close_request(self):
        """Row-lock the request, then drop its cached values.

        A blocking FOR UPDATE, deliberately not lock_for_update(): that uses
        SKIP LOCKED and raises LockError, a UserError without
        CLOSE_REQUEST_CONFLICT_PREFIX, which the work-order service would turn
        into a 500. Here the second of two concurrent callers waits; under
        REPEATABLE READ it then fails with a serialization error once the first
        commits, Odoo's RPC layer retries it (odoo/service/model.py retrying),
        and the retry reads the committed request and is refused as
        already_pending.
        """
        self.ensure_one()
        self.env.cr.execute(
            SQL(
                "SELECT id FROM %s WHERE id = %s FOR UPDATE",
                SQL.identifier(self._table),
                self.id,
            )
        )
        self.invalidate_recordset()

    def _raise_close_request_conflict(self, code):
        # A code, not Swedish: the work-order service parses it into a 409 and
        # no Odoo user ever reads it.
        raise UserError(f"{CLOSE_REQUEST_CONFLICT_PREFIX}{code}")

    def request_close_from_tenant(self, reason=None):
        """The tenant asks for the case to be closed.

        Called over XML-RPC by onecore's work-order service, as its
        integration account, on the tenant's behalf. Refused — see
        _raise_close_request_conflict — when the case is already Avslutad,
        hidden from Mimer.nu, or already has a pending request.
        """
        self.ensure_one()
        self._lock_for_close_request()
        if self.stage_id.name == "Avslutad":
            self._raise_close_request_conflict("closed")
        if self.hidden_from_my_pages:
            self._raise_close_request_conflict("hidden")
        if self.close_request_pending:
            self._raise_close_request_conflict("already_pending")

        # Neutral wording, so the same body reads right in the chatter and on
        # Mina sidor.
        body = Markup("Begäran om att avsluta ärendet")
        reason_html = close_request_reason_html(reason)
        if reason_html:
            body += Markup("<br/>Orsak: ") + reason_html
        self.message_post(
            body=body,
            message_type=CLOSE_REQUEST_FROM_TENANT_MESSAGE_TYPE,
            subtype_xmlid="mail.mt_note",
        )

        requested_at = fields.Datetime.now()
        resolved_at = self.close_request_resolved_at
        if resolved_at and requested_at <= resolved_at:
            # Datetime has second resolution and pending needs the request
            # strictly after the last resolution; asking again within the
            # second of a decline would otherwise read as already resolved.
            requested_at = resolved_at + timedelta(seconds=1)
        # sudo(): same as message_post's last_customer_message_at write — the
        # integration account need not hold write access on every field.
        self.sudo().write({"close_requested_at": requested_at})
        return True

    def action_accept_close_request(self, loan_product_returned=False):
        """Close the case on the tenant's request ("Avsluta ärendet").

        Writes the stage as the acting user, so the workflow and the
        contractor rules in write() run unchanged: an external contractor may
        never move a case to Avslutad and is refused there, which is why the
        chatter only offers them Avslå. The resolution is not written here —
        the transition itself stamps it, in the same write.
        """
        self.ensure_one()
        self.check_access("write")
        if not isinstance(loan_product_returned, bool):
            raise UserError(_("Ogiltigt svar om låneprodukten."))
        if not self.close_request_pending:
            raise UserError(_("Begäran om avslut är redan hanterad."))
        closed_stage = MaintenanceStageManager(self.env).get_closed_stage()
        if not closed_stage:
            raise UserError(
                _(
                    "Statusen Avslutad saknas, så od-%(id)s kan inte avslutas. "
                    "Kontakta en systemadministratör.",
                    id=self.id,
                )
            )
        vals = {"stage_id": closed_stage.id}
        if loan_product_returned:
            vals["has_loan_product"] = False
        self.write(vals)
        return True

    def action_decline_close_request(self):
        """Open the Avslå dialog. Contractors may decline as well as Mimer."""
        self.ensure_one()
        if not self.close_request_pending:
            raise UserError(_("Begäran om avslut är redan hanterad."))
        return {
            "type": "ir.actions.act_window",
            "name": _("Avslå begäran om avslut"),
            "res_model": "maintenance.close.request.decline.wizard",
            "view_mode": "form",
            "views": [(False, "form")],
            "target": "new",
            "context": {"default_request_id": self.id},
        }

    def post_message_from_tenant(self, body, files):
        """Post a tenant message with images from Mina sidor.

        Called over XML-RPC by onecore's work-order service with body as an
        HTML string and files as dicts of name, base64 datas and mimetype.
        Every file is checked before anything is created, so one bad file
        saves nothing. Returns the id of the new message.
        """
        self.ensure_one()
        self.check_access("write")
        if not isinstance(body, str):
            raise UserError(
                _(
                    "Meddelandet till od-%(id)s saknar text i rätt format. "
                    "Skicka meddelandet igen med text som en sträng.",
                    id=self.id,
                )
            )
        decoded_files = self._decode_tenant_files(files)
        if is_html_empty(body) and not decoded_files:
            raise UserError(
                _(
                    "Meddelandet till od-%(id)s är tomt. "
                    "Skicka meddelandet igen med text eller en bild.",
                    id=self.id,
                )
            )
        attachments = self.env["ir.attachment"].create(
            [
                {
                    "name": name,
                    "raw": raw,
                    "mimetype": mimetype,
                    "res_model": "maintenance.request",
                    "res_id": self.id,
                }
                for name, raw, mimetype in decoded_files
            ]
        )
        message = self.message_post(
            body=body,
            message_type=CUSTOMER_MESSAGE_TYPE,
            body_is_html=True,
            attachment_ids=attachments.ids,
        )
        return message.id

    def _decode_tenant_files(self, files):
        """Check the shape of the tenant's files and decode their base64.

        Returns (name, raw bytes, mimetype) per file and creates nothing.
        """
        if not isinstance(files, (list, tuple)):
            raise UserError(
                _(
                    "Filerna till od-%(id)s har fel format. "
                    "Skicka meddelandet igen med filerna som en lista.",
                    id=self.id,
                )
            )
        decoded = []
        for item in files:
            if not isinstance(item, dict) or not all(
                isinstance(item.get(key), str) and item.get(key)
                for key in ("name", "datas", "mimetype")
            ):
                raise UserError(
                    _(
                        "En fil till od-%(id)s saknar namn, innehåll eller filtyp. "
                        "Skicka meddelandet igen med kompletta filer.",
                        id=self.id,
                    )
                )
            name = item["name"]
            try:
                raw = base64.b64decode(item["datas"], validate=True)
            except (binascii.Error, ValueError):
                raise UserError(
                    _(
                        "Filen '%(name)s' till od-%(id)s är inte giltig base64. "
                        "Skicka meddelandet igen med en giltig fil.",
                        name=name,
                        id=self.id,
                    )
                ) from None
            decoded.append((name, raw, item["mimetype"]))
        return decoded

    def _send_creation_sms(self):
        """Send SMS notification when maintenance request is created."""
        # phone_number can hold what the form sent even when no tenant was saved.
        if not self.tenant_id or not self.phone_number or self.hidden_from_my_pages:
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

    def _compute_loan_question_stages(self):
        stage_manager = MaintenanceStageManager(self.env)
        performed = stage_manager.get_performed_stage()
        closed = stage_manager.get_closed_stage()
        for record in self:
            record.performed_stage_id = performed
            record.closed_stage_id = closed

    @api.depends("maintenance_team_id", "archive", "stage_id")
    def _compute_priority_required_by_team(self):
        # Prioritet's required flag in the form: the same rule as
        # MaintenanceStageManager.validate_team_priority, against the saved
        # values.
        stage_manager = MaintenanceStageManager(self.env)
        contractor_teams = ExternalContractorService(self.env).contractor_teams(
            self.maintenance_team_id
        )
        for record in self:
            record.priority_required_by_team = bool(
                contractor_teams
            ) and stage_manager.needs_team_priority(
                record,
                record.maintenance_team_id,
                record._origin.maintenance_team_id,
                bool(record._origin.priority_expanded),
                record.stage_id,
                contractor_teams,
            )

    @api.depends("archive", "stage_id")
    @api.depends_context("uid")
    def _compute_can_cancel(self):
        # The Makulera button's visibility: the same rules as
        # CancellationService.check_can_change.
        self.can_cancel = False
        service = CancellationService(self.env)
        # One check for the whole set: the contractor and missing-stage rules
        # do not depend on the record, so a failure leaves every button off.
        open_records = self.filtered(lambda r: not r.archive)
        if not open_records or not service.can_change(open_records.browse()):
            return
        closed = service.closed_requests(open_records)
        for record in open_records - closed:
            record.can_cancel = True

    @api.depends("archive", "stage_id")
    @api.depends_context("uid")
    def _compute_can_mark_customer_info(self):
        # The same rules as CustomerInfoService.check_can_mark. Unsaved
        # records have no button.
        service = CustomerInfoService(self.env)
        for record in self:
            record.can_mark_customer_info = isinstance(
                record.id, int
            ) and service.can_mark(record)

    @api.depends("contact_code")
    @api.depends_context("uid")
    def _compute_customer_card_url(self):
        # External contractors don't get the customer card.
        if ExternalContractorService(self.env).is_external_contractor():
            self.customer_card_url = False
            return
        base_url = (
            self.env["ir.config_parameter"]
            .sudo()
            .get_param("onecore_frontend_url", "https://onecore.mimer.nu")
            .rstrip("/")
        )
        for record in self:
            code = (record.contact_code or "").strip()
            record.customer_card_url = (
                f"{base_url}/hyresgaster/{urllib.parse.quote(code, safe='')}"
                if code
                else False
            )

    @api.depends("rental_property_address", "place_address")
    def _compute_google_maps_url(self):
        for record in self:
            address = (
                record.rental_property_address or record.place_address or ""
            ).strip()
            record.google_maps_url = (
                f"https://maps.google.com/?q={urllib.parse.quote(address)}"
                if address
                else False
            )

    @api.depends("priority_expanded", "priority_weeks")
    def _compute_priority_days(self):
        for record in self:
            record.priority_days = priority_days_from(
                record.priority_expanded, record.priority_weeks
            )

    @api.depends("priority_expanded", "priority_days")
    def _compute_priority_label(self):
        for record in self:
            # Char IS nullable, so this is the one derived field that can say
            # "no priority" — hence the guard, which asks priority_expanded.
            record.priority_label = (
                priority_label_for(record.priority_days)
                if record._has_priority_days()
                else False
            )

    @api.constrains("priority_expanded", "priority_weeks")
    def _check_priority_weeks(self):
        for record in self:
            if record.priority_expanded != PRIORITY_CUSTOM:
                continue
            if not 1 <= record.priority_weeks <= PRIORITY_MAX_WEEKS:
                raise ValidationError(
                    _("Antal veckor måste vara mellan 1 och %s.") % PRIORITY_MAX_WEEKS
                )

    @api.depends("request_date", "start_date", "priority_expanded", "priority_days")
    def _compute_due_date(self):
        for record in self:
            base_date = record.start_date if record.start_date else record.request_date

            # The guard asks priority_expanded, as before: it is the nullable
            # field, and it is truthy for Akut because "0" is a non-empty
            # string. priority_days only supplies the number.
            if base_date and record._has_priority_days():
                record.due_date = fields.Date.add(base_date, days=record.priority_days)

    def _has_priority_days(self):
        """Whether priority_days is a real day count (Akut's 0 included).

        False with no priority, and also while 'Antal veckor' is picked but the
        number not typed yet — the constraint blocks saving that, but onchange
        still recomputes, and a 0 there must not read as Akut.
        """
        self.ensure_one()
        if self.priority_expanded == PRIORITY_CUSTOM:
            return bool(self.priority_weeks)
        return bool(self.priority_expanded)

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

        def search_failed(err):
            # The error's text can hold the request URL, and so a personnummer.
            _logger.warning(
                "OneCore search failed (%s, %s): %s (HTTP status %s)",
                saved_search_type,
                saved_space_caption,
                type(err).__name__,
                getattr(err.response, "status_code", None),
            )
            return BaseMaintenanceHandler(self, None)._return_search_failed_warning()

        # Logging in to OneCore can fail, so do it while the old options remain.
        try:
            api = self.get_core_api()
        except requests.RequestException as err:
            return search_failed(err)

        # Only delete old options when we're about to perform a valid search.
        base_handler = BaseMaintenanceHandler(self, api)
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
            self, api, self.search_type, self.space_caption
        )

        if not handler:
            return

        for record in self:
            try:
                result = handler.handle_search(
                    record.search_type, record.search_value, record.space_caption
                )
            except requests.RequestException as err:
                return search_failed(err)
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

    @api.onchange("maintenance_unit_option_id")
    def _onchange_maintenance_unit_option_id(self):
        field_manager = FormFieldService(self.env)
        for record in self:
            field_manager.update_maintenance_unit_fields(record)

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

    # Form only: whether the unsaved ärende's priority is its category's
    # default, so that it keeps following the category.
    priority_from_category_default = fields.Boolean(
        store=False, string="Prioritet från kategori"
    )

    # Form only: the group the unsaved ärende started on, so that the district
    # prefill can tell it apart from a group someone picked.
    prefilled_team_id = fields.Many2one(
        "maintenance.team", store=False, string="Förifylld resursgrupp"
    )

    @api.onchange("maintenance_request_category_id")
    def _onchange_category_default_priority(self):
        # Saved ärenden never follow a category change.
        for record in self:
            if record._origin.id:
                continue
            if record.priority_expanded and not record.priority_from_category_default:
                continue
            category = record.maintenance_request_category_id
            default_vals = category._default_priority_vals() if category else {}
            # A due date that came from the priority goes with it; a typed one
            # stays. Read before the priority changes.
            base_date = record.start_date or record.request_date
            drop_due_date = (
                not default_vals
                and base_date
                and record._has_priority_days()
                and record.due_date
                == fields.Date.add(base_date, days=record.priority_days)
            )
            removes_priority = bool(record.priority_expanded) and not default_vals
            record.priority_expanded = default_vals.get("priority_expanded", False)
            record.priority_weeks = default_vals.get("priority_weeks", 0)
            record.priority_from_category_default = bool(default_vals)
            if drop_due_date:
                record.due_date = False
            if removes_priority:
                updates = MaintenanceStageManager(self.env).handle_priority_removed(
                    record
                )
                if "stage_id" in updates:
                    record.stage_id = updates["stage_id"]

    @api.onchange("priority_expanded", "priority_weeks")
    def _onchange_priority_follows_category(self):
        # Derived from the values rather than cleared on edit: this onchange
        # also runs when the category onchange sets the priority.
        for record in self:
            if record._origin.id:
                continue
            category = record.maintenance_request_category_id
            default_vals = category._default_priority_vals() if category else {}
            record.priority_from_category_default = bool(default_vals) and (
                record.priority_expanded == default_vals["priority_expanded"]
                and (
                    record.priority_expanded != PRIORITY_CUSTOM
                    or record.priority_weeks == default_vals["priority_weeks"]
                )
            )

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

        # The starting group counts as prefilled unless the caller chose one.
        if "prefilled_team_id" in fields_list and not self.env.context.get(
            "default_maintenance_team_id"
        ):
            defaults["prefilled_team_id"] = defaults.get("maintenance_team_id") or False

        return defaults

    def _open_groups(self, **kwargs):
        """Open every group on the page when the context asks for it.

        Stock opens at most 10 groups and leaves the empty group of a
        relational field folded (web/models/models.py, _open_groups).
        """
        if not (
            kwargs["auto_unfold"]
            and self.env.context.get(OPEN_ALL_GROUPS_CONTEXT_KEY)
        ):
            return super()._open_groups(**kwargs)

        groups = kwargs["groups"]
        super(
            OneCoreMaintenanceRequest,
            self.with_context(max_number_opened_groups=max(len(groups), 1)),
        )._open_groups(**kwargs)

        groupby = kwargs["groupby"]
        if len(groupby) != 1:
            return
        field = self._fields[groupby[0].split(":")[0].split(".")[0]]
        if not field.relational:
            return
        records_opening_info = kwargs["records_opening_info"]
        # Groups the client has already folded or unfolded stay as it says.
        decided = [info["value"] for info in kwargs["parent_opening_info"] or ()]
        for group in groups:
            value = group[groupby[0]]
            if value or value in decided:
                continue
            if any(opening["group"] is group for opening in records_opening_info):
                continue
            records_opening_info.append(
                {
                    "domain": kwargs["parent_group_domain"]
                    & Domain(group["__extra_domain"]),
                    "limit": kwargs["unfold_read_default_limit"],
                    "offset": 0,
                    "group": group,
                }
            )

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

    @api.model
    @api.readonly
    def web_read_group(
        self, domain, groupby, aggregates=(), limit=None, offset=0, order=None, **kwargs
    ):
        """Add the virtual "Makulerade" column to the desktop kanban.

        Only when the context has CANCELLED_COLUMN_CONTEXT_KEY (the action
        asks for the column) and onecore_kanban_fold (only the desktop kanban
        sends it; the action's context also reaches its list and mobile
        views), grouped by stage. The stage groups then hold no cancelled
        ärenden, and a last group (CANCELLED_COLUMN_VALUE) holds every
        cancelled ärende the domain matches once its archive conditions are
        removed. Folded unless the client's opening_info or fold choices say
        otherwise.
        """
        if not (
            self.env.context.get(CANCELLED_COLUMN_CONTEXT_KEY)
            and "onecore_kanban_fold" in self.env.context
            and list(groupby) == ["stage_id"]
        ):
            return super().web_read_group(
                domain, groupby, aggregates, limit, offset, order, **kwargs
            )

        base = self._strip_archive_leaves(domain)
        # The stage groups keep the client's own archive conditions (the
        # client builds each group's domain from them); only the Makulerade
        # column ignores them.
        result = super().web_read_group(
            Domain(domain) & Domain("archive", "=", False),
            groupby,
            aggregates,
            limit,
            offset,
            order,
            **kwargs,
        )
        for group in result["groups"]:
            group["__extra_domain"] = [
                *(group.get("__extra_domain") or []),
                ("archive", "=", False),
            ]

        cancelled_domain = base & Domain("archive", "=", True)
        aggregates = list(aggregates)
        if "__count" not in aggregates:
            aggregates.append("__count")
        totals = self.formatted_read_group(cancelled_domain, [], aggregates)
        virtual = {
            key: value
            for key, value in (totals[0] if totals else {"__count": 0}).items()
            if key != "__extra_domain"
        }
        virtual.update(
            {
                "stage_id": (CANCELLED_COLUMN_VALUE, CANCELLED_COLUMN_LABEL),
                "__extra_domain": [("archive", "=", True)],
            }
        )

        limit_records = kwargs.get("unfold_read_default_limit", 80)
        offset_records = 0
        opening = {
            info.get("value"): info
            for info in kwargs.get("opening_info") or ()
            if isinstance(info, dict)
        }
        if CANCELLED_COLUMN_VALUE in opening:
            info = opening[CANCELLED_COLUMN_VALUE]
            folded = bool(info.get("folded"))
            limit_records = info.get("limit", limit_records)
            offset_records = info.get("offset") or 0
        else:
            folded = self._kanban_fold_overrides().get(CANCELLED_COLUMN_VALUE, True)

        if not folded:
            if offset_records and offset_records >= virtual["__count"]:
                virtual["__offset"] = offset_records = 0
            records = self.browse()
            if virtual["__count"]:
                records = self.search(
                    cancelled_domain,
                    order=self._cancelled_column_order(order),
                    limit=limit_records,
                    offset=offset_records,
                )
            virtual["__records"] = records.web_read(
                kwargs.get("unfold_read_specification") or {}
            )

        result["groups"].append(virtual)
        result["length"] += 1
        return result

    def _cancelled_column_order(self, order):
        """The record order in the Makulerade column: the client's order,
        without group-only terms, then _order."""
        terms = []
        seen = set()
        for term in [*(order or "").split(","), *self._order.split(",")]:
            term = term.strip()
            if not term:
                continue
            name = term.split()[0]
            if name in ("__count", "stage_id") or name in seen:
                continue
            seen.add(name)
            terms.append(term)
        return ", ".join(terms)

    @api.model
    def _strip_archive_leaves(self, domain):
        """Remove the archive conditions from ``domain``.

        A copy of the web client's Domain.removeDomainLeaves(domain,
        ["archive"]) (web/static/src/core/domain.js), so the server and the
        client's Makulerade column agree on the same records: an archive
        condition becomes TRUE under "&" (and at the top) and FALSE under "|",
        an "|" of two archive conditions becomes TRUE, and "!" hands "&" to
        its operand.
        """
        if isinstance(domain, Domain):
            domain = list(domain)
        elements = self._normalize_domain_list(domain)
        if not elements:
            return Domain.TRUE

        def is_archive_leaf(element):
            return isinstance(element, (list, tuple)) and element[0] == "archive"

        def process(idx, context, out):
            element = elements[idx]
            if isinstance(element, (list, tuple)):
                if is_archive_leaf(element):
                    if context == "&":
                        out.append(Domain.TRUE)
                    elif context == "|":
                        out.append(Domain.FALSE)
                else:
                    out.append(element)
                return 1
            if (
                element == "|"
                and idx + 2 < len(elements)
                and is_archive_leaf(elements[idx + 1])
                and is_archive_leaf(elements[idx + 2])
            ):
                out.append(Domain.TRUE)
                return 3
            out.append(element)
            if element == "!":
                return 1 + process(idx + 1, "&", out)
            first = process(idx + 1, element, out)
            second = process(idx + 1 + first, element, out)
            return 1 + first + second

        result = []
        process(0, "&", result)
        return Domain(result)

    @staticmethod
    def _normalize_domain_list(domain):
        """``domain`` as a prefix list with its implicit "&" operators made
        explicit, like the web client's normalizeDomainAST."""
        arity = {"!": 1, "&": 2, "|": 2}
        result = []
        expected = 1
        for element in domain:
            if expected == 0:
                result.insert(0, "&")
                expected = 1
            if isinstance(element, (list, tuple)):
                expected -= 1
            else:
                expected += arity.get(element, 0) - 1
            result.append(element)
        return result

    can_remove_rental_object = fields.Boolean(
        compute="_compute_can_remove_rental_object",
        help="True when the trash can may remove the attached rental object.",
    )

    @api.depends("space_caption", "archive", *LOCATION_LINK_FIELDS)
    def _compute_can_remove_rental_object(self):
        service = RecordManagementService(self.env)
        for request in self:
            request.can_remove_rental_object = service.can_remove_rental_object(
                request
            )

    def copy(self, default=None):
        RecordManagementService(self.env).check_copy_source(self, default)
        MaintenanceStageManager(self.env).validate_team_priority_on_copy(
            self, default
        )
        copies = super().copy(default)
        RecordManagementService(self.env).copy_snapshots(self, copies)
        return copies

    @api.model_create_multi
    def create(self, vals_list):
        _logger.info(f"Creating maintenance requests: {vals_list}")

        images = []
        for vals in vals_list:
            if "images" in vals:
                images.append(vals.pop("images"))
            else:
                images.append([])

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
        # The onchange copies an option's id into the request's own link to
        # the location (FormFieldService). That id is not a record of the
        # linked model, and create_related_records builds the real record
        # from the option, so a link sent together with its option is dropped.
        _link_for_option = {
            "property_option_id": "property_id",
            "building_option_id": "building_id",
            "staircase_option_id": "staircase_id",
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
            option_vals = {f: vals.pop(f, False) for f in _option_fields}
            for option_field, link_field in _link_for_option.items():
                if option_vals[option_field]:
                    vals.pop(link_field, None)
            option_vals_list.append(option_vals)

        # Create maintenance requests
        # Note: activity_update() is overridden to suppress automatic activities
        maintenance_requests = super(
            OneCoreMaintenanceRequest, self.with_context(creating_records=True)
        ).create(vals_list)

        # Makulerad is set only by CancellationService, never at create.
        if not self.env.su and maintenance_requests.filtered("archive"):
            raise UserError(
                _("Ett ärende kan inte skapas som makulerat. Makulera det i efterhand.")
            )

        # An ärende created without a priority gets its category's default,
        # before the initial resource assignment, which needs a priority.
        without_priority = maintenance_requests.filtered(
            lambda r: not r.priority_expanded
        )

        def default_vals_for(request):
            category = request.maintenance_request_category_id
            default_vals = category._default_priority_vals() if category else {}
            if default_vals and request.due_date:
                # A due date sent without a priority is kept: written along
                # with the priority, it is not computed from it.
                default_vals["due_date"] = request.due_date
            return tuple(default_vals.items())

        requests_by_default = without_priority.grouped(default_vals_for)
        for default_vals, requests in requests_by_default.items():
            if default_vals:
                requests.write(dict(default_vals))

        create_service = RecordManagementService(self.env)
        stage_manager = MaintenanceStageManager(self.env)
        # A contractor's resursgrupp only gets ärenden with a priority, checked
        # before any core call or SMS.
        stage_manager.validate_team_priority_on_create(maintenance_requests)
        management_area_service = ManagementAreaService(self.env)
        flag_sync_service = OneCoreFlagSyncService(self.env)
        ordering_department_service = OrderingDepartmentService(self.env)

        for idx, request in enumerate(maintenance_requests):
            create_service.create_related_records(
                request, {**vals_list[idx], **option_vals_list[idx]}
            )
        # Every new ärende has its place before any core call or SMS.
        create_service.check_places(maintenance_requests)

        for idx, request in enumerate(maintenance_requests):
            vals = {**vals_list[idx], **option_vals_list[idx]}

            if images[idx]:
                create_service.handle_images(request, images[idx])

            # Add followers if users are assigned
            if request.owner_user_id or request.user_id:
                request._add_followers()

            create_service.setup_team_assignment(request)
            # Snapshot distrikt / kvartersvärdsområde from OneCore. Best
            # effort (never blocks creation); skipped when the caller already
            # stamped the fields. Core sends no codes for mimer.nu requests,
            # so those are looked up here too.
            management_area_service.populate(request)
            # Spärr skadedjur, from the same TTL-cached set the cron refreshes.
            # Without this a case opened on a blocked flat shows no warning
            # until the next cron run (MIM-1959).
            flag_sync_service.populate_pest_control(request)
            # MIM-1970: record who ordered the request while we still know.
            # Skipped when the caller stamped the field itself.
            ordering_department_service.populate(request)
            create_service.setup_close_date(request)
            stage_manager.handle_initial_user_assignment(request)

            request._send_creation_sms()

            # Post loan product message if loan product was issued during creation
            if vals.get("has_loan_product") and vals.get("loan_product_details"):
                request._post_loan_product_messages(
                    {
                        request.id: f"Låneprodukt utlämnad: {vals['loan_product_details']}"
                    }
                )

        if not self.env.su:
            maintenance_requests._reset_server_set_fields()

        # Note: The parent's create() method calls activity_update(), which we've
        # overridden to suppress all automatic maintenance activity creation
        return maintenance_requests

    def _reset_server_set_fields(self):
        """Clear server-set stamps and flags a client put on new requests, through the
        values, a ``default_*`` context key or a stored user default."""
        forged = self.sudo().filtered(
            lambda r: any(r[name] for name in SERVER_SET_FIELDS)
        )
        if forged:
            forged.write(dict.fromkeys(SERVER_SET_FIELDS, False))

    def write(self, vals):
        if not self.env.su:
            # The server alone says when a supplier wrote and when Mimer read
            # it, and sets the Ny kundinfo mark; readonly=True does not stop a
            # write over RPC.
            vals = {
                name: value
                for name, value in vals.items()
                if name not in SERVER_SET_FIELDS
            }

        # Makulerad is set and cleared only by CancellationService, as the
        # superuser.
        if "archive" in vals and not self.env.su:
            changed = self.filtered(lambda r: r.archive != bool(vals["archive"]))
            if changed:
                raise UserError(
                    _(
                        "%(codes)s: använd knappen Makulera eller Återöppna.",
                        codes=", ".join(f"od-{record.id}" for record in changed),
                    )
                )

        # A user who changes hidden_from_my_pages decides it from now on, so a
        # reopen no longer shows the ärende on Mina sidor on its own.
        unflag_ids = []
        if "hidden_from_my_pages" in vals and not self.env.su:
            unflag_ids = [
                record.id
                for record in self
                if record.cancel_hid_from_my_pages
                and record.hidden_from_my_pages != bool(vals["hidden_from_my_pages"])
            ]

        # Check if we're in the initial creation phase, or if the caller writes a
        # group of fields as one logical change and posts its own summary note
        # (the backfill wizard) — one message_post per write is slow and noisy.
        skip_tracking = self.env.context.get("creating_records") or self.env.context.get(
            "skip_change_tracking"
        )

        stage_manager = MaintenanceStageManager(self.env)
        external_contractor_service = ExternalContractorService(self.env)

        # A contractor's resursgrupp only gets ärenden with a priority.
        stage_manager.validate_team_priority(self, vals)

        if "stage_id" in vals:
            self._check_cancelled_stage_lock(vals["stage_id"])

        # Handle stage transitions (always validate, even during creation)
        if "stage_id" in vals:
            external_contractor_service.validate_stage_transition(
                self, vals["stage_id"]
            )
            stage_manager.validate_loan_product_returned(self, vals)
            stage_updates = stage_manager.handle_stage_change(
                self, vals["stage_id"], vals
            )
            vals.update(stage_updates)

        # Closing a mixed recordset: handle_stage_change dates only a recordset
        # with no Utfört datum at all, so the undated part is dated after the
        # write, with the closing time (see handle_stage_change).
        undated_on_close_ids = []
        if "stage_id" in vals and vals.get("closed_date") and "performed_date" not in vals:
            undated_on_close_ids = [record.id for record in self if not record.performed_date]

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
                # Keep the returning contractor's access until commit.
                # web_save re-reads the record in the same transaction;
                # without follower access the read raises AccessError and
                # rolls back the whole return. At commit the move to the
                # orderer's group unsubscribes them again
                # (schedule_unfollow_outside_team).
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
            if "stage_id" in workflow_updates:
                self._check_cancelled_stage_lock(workflow_updates["stage_id"])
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

        # Moving a request to another resource group makes the mover its
        # orderer when it has none (OrderingDepartmentService.pass_on), and
        # at commit unsubscribes contractors outside the new group
        # (ExternalContractorService.unfollow_outside_team). Not for a write
        # that enters Återsänd; the handback's own team write below re-enters
        # write() under sudo(), where passes_on() skips the superuser and the
        # unfollow is scheduled. The team before the write tells a move from
        # a resend of the same team.
        team_before = {}
        if "maintenance_team_id" in vals and not entering_atersand:
            team_before = {record.id: record.maintenance_team_id for record in self}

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

        # Note: activity_update() is overridden to suppress automatic activities
        result = super().write(vals)

        if master_key_changed_ids:
            self.browse(master_key_changed_ids).write(
                {"master_key_changed_at": fields.Datetime.now()}
            )

        if undated_on_close_ids:
            self.browse(undated_on_close_ids).write({"performed_date": vals["closed_date"]})

        if unflag_ids:
            self.browse(unflag_ids).sudo().with_context(
                skip_change_tracking=True
            ).write({"cancel_hid_from_my_pages": False})

        # Post loan product messages first, then other change notifications
        if not skip_tracking:
            self._post_loan_product_messages(loan_product_messages)
            change_tracker.post_change_notifications(self, changes_by_record)

        if team_before:
            moved = self.filtered(
                lambda r: r.maintenance_team_id != team_before[r.id]
            )
            OrderingDepartmentService(self.env).pass_on(moved)
            # A returned request that a user moves on leaves Återsänd, unless
            # this write moved it out of Återsänd.
            stage_manager.forward_returned(moved)
            # At commit, contractors outside the new group stop following.
            external_contractor_service.schedule_unfollow_outside_team(moved)

        # MIM-486: hand returned requests back to the orderer's team. Resolved
        # here, after super().write(), so a write that changes owner_user_id
        # and the stage together uses the new orderer. sudo() keeps env.uid
        # (chatter author stays the returning user) but bypasses the
        # contractor record rule, which would otherwise reject the
        # contractor's own write once the team no longer includes them. Must
        # run last: after this the contractor sees the record only as a
        # follower, until commit unsubscribes them.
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

    def _check_cancelled_stage_lock(self, stage_id):
        """Refuse moving a cancelled (Makulerad) ärende to another stage."""
        locked = self.filtered(lambda r: r.archive and r.stage_id.id != stage_id)
        if locked:
            raise UserError(
                _(
                    "%(codes)s är makulerat. Återöppna det innan du byter status.",
                    codes=", ".join(f"od-{record.id}" for record in locked),
                )
            )

    def preview_atersand_team(self, target_stage_id):
        """Team name a move to `target_stage_id` would resolve to via
        resolve_return_team(), or False if that stage isn't Återsänd.

        Read-only mirror of the routing done in write() when actually
        entering Återsänd — used by the statusbar confirmation dialog so the
        user sees the real destination *before* the click commits anything.
        A plain statusbar click never changes Ägare in the same action, so
        resolving on the current record matches what write() will do for the
        click being confirmed.
        """
        self.ensure_one()
        stage_manager = MaintenanceStageManager(self.env)
        if not stage_manager.is_atersand_stage(target_stage_id):
            return False
        team = stage_manager.resolve_return_team(self)
        return team.name if team else False

    def _message_track(self, fields_iter, initial_values_dict):
        """MIM-1965: write "Status: gammal → ny" into the body of the native
        "Status förändrad" tracking message.

        Without a body that message is just the subtype description, and when
        its tracking values are not rendered the chatter shows a status update
        with no information about what changed. The initial stage comes from
        Odoo's tracking snapshot, so several writes in one transaction log the
        overall change. A body set via _track_set_log_message wins."""
        bodies = self.env.cr.precommit.data.setdefault(
            f"mail.tracking.message.{self._name}", {}
        )
        change_tracker = FieldChangeTracker(self.env)
        for record in self.exists():
            initial_values = initial_values_dict.get(record.id) or {}
            if "stage_id" not in initial_values or record.id in bodies:
                continue
            change_text = change_tracker.format_stage_change(
                record, initial_values["stage_id"]
            )
            if change_text:
                bodies[record.id] = Markup("<div>%s</div>") % Markup(change_text)
        return super()._message_track(fields_iter, initial_values_dict)

    def _track_filter_for_display(self, tracking_values):
        """MIM-1965: hide the stage tracking value when the message body
        already shows the stage change, so it is not displayed twice. Older
        tracking messages without a body keep their tracking value."""
        tracking_values = super()._track_filter_for_display(tracking_values)
        return tracking_values.filtered(
            lambda tracking: tracking.field_id.name != "stage_id"
            or is_html_empty(tracking.mail_message_id.body)
        )

    def _track_loan_product_changes(self, vals):
        """Track loan product changes for existing records: issued, updated,
        returned, and not returned when the ärende enters Utförd."""
        loan_product_messages = {}

        performed_stage = self.env["maintenance.stage"]
        if "stage_id" in vals:
            performed_stage = MaintenanceStageManager(self.env).get_performed_stage()
        entering_performed = bool(performed_stage) and vals["stage_id"] == performed_stage.id

        if (
            "has_loan_product" not in vals
            and "loan_product_details" not in vals
            and not entering_performed
        ):
            return loan_product_messages

        for record in self:
            # Current state (before this write)
            old_has_loan = record.has_loan_product
            old_details = record.loan_product_details or ""

            # New state (after this write)
            new_has_loan = vals.get("has_loan_product", old_has_loan)
            new_details = vals.get("loan_product_details", old_details) or ""

            lines = []

            # Loan product being returned (toggle OFF)
            if not new_has_loan and old_has_loan:
                lines.append(
                    f"Låneprodukt återlämnad: {old_details}"
                    if old_details
                    else "Låneprodukt återlämnad"
                )

            # Loan product being issued (toggle ON with details)
            elif new_has_loan and not old_has_loan and new_details:
                lines.append(f"Låneprodukt utlämnad: {new_details}")

            # Details added to already-active loan product
            elif new_has_loan and old_has_loan and not old_details and new_details:
                lines.append(f"Låneprodukt utlämnad: {new_details}")

            # Details updated while loan product is active
            elif (
                new_has_loan
                and old_has_loan
                and old_details
                and new_details != old_details
            ):
                lines.append(f"Låneprodukt uppdaterad: {new_details}")

            # Entering Utförd with the loan product still out
            if (
                entering_performed
                and record.stage_id != performed_stage
                and new_has_loan
            ):
                lines.append(
                    f"Låneprodukt inte återlämnad vid Utförd: {new_details}"
                    if new_details
                    else "Låneprodukt inte återlämnad vid Utförd"
                )

            if lines:
                loan_product_messages[record.id] = lines

        return loan_product_messages

    def _post_loan_product_messages(self, loan_product_messages):
        """Post loan product change messages to records. A message is one
        line or a list of lines; the text is escaped."""
        for record in self:
            if record.id in loan_product_messages:
                lines = loan_product_messages[record.id]
                if isinstance(lines, str):
                    lines = [lines]
                body = Markup("<div>%s</div>") % Markup("<br/>").join(
                    Markup("<strong>%s</strong>") % line for line in lines
                )
                record.message_post(
                    body=body,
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

    def call_phone_number(self):
        self.ensure_one()
        if not self.phone_number:
            return

        phone = self.phone_number.replace(" ", "").replace("-", "")

        self.message_post(
            body=f"Ringde hyresgästen på {self.phone_number}",
            message_type="comment",
            subtype_xmlid="mail.mt_note",
        )

        return {
            "type": "ir.actions.act_url",
            "url": f"tel:{phone}",
            "target": "self",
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

    def open_backfill_rental_object_wizard(self):
        return self._open_backfill_wizard("rental_object")

    def open_backfill_tenant_wizard(self):
        return self._open_backfill_wizard("tenant")

    def _open_backfill_wizard(self, kind):
        self.ensure_one()
        wizard = self.env["maintenance.backfill.wizard"].create(
            {"maintenance_request_id": self.id, "lookup_kind": kind}
        )
        # The wizard owns its dialog title/window (it re-renders itself on search).
        return wizard.action_window()

    # MIM-1840: remove the rental object / the tenant + contract.
    def action_remove_rental_object(self):
        self.ensure_one()
        self._ensure_can_edit_object_or_tenant()
        RecordManagementService(self.env).remove_rental_object(self)
        return {"type": "ir.actions.client", "tag": "soft_reload"}

    def action_remove_tenant(self):
        self.ensure_one()
        self._ensure_can_edit_object_or_tenant()
        RecordManagementService(self.env).remove_tenant(self)
        return {"type": "ir.actions.client", "tag": "soft_reload"}

    def _ensure_can_edit_object_or_tenant(self):
        """Guard the destructive removals server-side.

        The trash buttons already carry the same ``groups`` and
        ``user_is_external_contractor`` gating as the MIM-1841 pens, but that only
        *hides* the control — a crafted RPC call reaches the method anyway, and
        the method unlinks permanent records. So the rule is enforced here too,
        in one place, rather than trusted to the view.
        """
        if (
            not self.env.user.has_group("maintenance.group_equipment_manager")
            or ExternalContractorService(self.env).is_external_contractor()
        ):
            raise AccessError(
                _("Du har inte behörighet att ändra hyresobjekt eller hyresgäst.")
            )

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

    def action_assign_kvv_responsible(self):
        """"Tilldela kvartersvärd": set Resurs to the kvartersvärd of the
        request's kvv area."""
        self.ensure_one()
        self.check_access("write")
        if ExternalContractorService(self.env).is_external_contractor():
            # The view hides the button; this guards RPC callers.
            raise UserError("Endast interna användare kan tilldela kvartersvärd.")
        result = ManagementAreaService(self.env).assign_kvv_responsible(self)
        if result["error"]:
            message, notification_type = result["error"], result["level"]
        else:
            message = f"Resurs satt till {result['user'].name}."
            notification_type = "success"
        return self._district_team_notification(
            message, notification_type, title="Tilldela kvartersvärd"
        )

    @staticmethod
    def _district_team_notification(
        message, notification_type, title="Tilldela resursgrupp"
    ):
        # "next" is what makes the form show the new values without a manual
        # reload: a button that returns nothing gets act_window_close from the
        # web client, which triggers the record reload; a client action does
        # not. display_notification returns params.next, and the action service
        # runs it with the same onClose. Same pattern as hr_recruitment,
        # l10n_in and mail in stock Odoo. Needed for every outcome — the
        # warning case may have just fetched the district.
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
        read path. One call for all 33 areas plus one tree per district.
        Then gives kvartersvärdar and distriktschefer without a start page
        theirs, from the stored rows even when OneCore could not be asked."""
        service = ManagementAreaService(self.env)
        synced = service.sync_kvv_areas() + service.sync_cost_centers()
        try:
            with self.env.cr.savepoint():
                HomeActionService(self.env).apply_all()
        except Exception:
            _logger.exception("Could not set start pages after the area sync")
        return synced

    @api.model
    def _cron_backfill_management_area(self, limit=5000):
        """Scheduled action (hourly): snapshot distrikt/kvartersvärdsområde on
        requests that lack one (created before the feature or while OneCore
        was down). Display only — never changes Resursgrupp/Resurs.

        The batch is large because the cost is the cost-center trees, fetched
        once per run, not per request."""
        return ManagementAreaService(self.env).backfill_batch(limit=limit)

    @api.model
    def _cron_sync_pest_control(self):
        """Refresh "Spärr skadedjur" on every open request.

        Two fixed OneCore calls per run regardless of case volume - flat API
        cost, so the interval can be short, though the run itself is still one
        wide SELECT over all open requests: a spärr added after the case was
        created has to reach the case (MIM-1959).
        """
        return OneCoreFlagSyncService(self.env).sync_pest_control()

    @api.model
    def _cron_sync_special_attention(self):
        """Refresh "Viktig kundinfo" on the tenants of every open request.

        Hourly rather than quarter-hourly: specialAttention is a hand-set flag
        in Xpand that changes very rarely, and this run costs one call per 200
        distinct contact codes.
        """
        return OneCoreFlagSyncService(self.env).sync_special_attention()

    @api.model
    def _cron_sync_lease_status(self):
        """Refresh kontraktsstatus and sista debiteringsdatum on every open
        request's lease (MIM-1954).

        Hourly, like special attention: a contract's status changes about as
        often as that flag does, and a run costs one call per 100 distinct
        lease ids rather than one per open request.
        """
        return OneCoreFlagSyncService(self.env).sync_lease_status()

    @api.model
    def _cron_refetch_missing_tenants(self):
        """Scheduled action (hourly): attach the lease and tenant OneCore now
        has to open requests that have none."""
        return OneCoreFlagSyncService(self.env).refetch_missing_tenants()

    @api.model
    def _cron_expire_recently_added_tenants(self):
        """Scheduled action (nightly): clear "Ny hyresgäst" after 14 days."""
        return OneCoreFlagSyncService(self.env).expire_recently_added_tenants()

    @api.model
    def _cron_backfill_ordering_department(self, limit=5000):
        """Scheduled action (hourly): stamp "Beställande avdelning" on
        requests that have none, from the orderer's AD department today.

        One-off in practice: the domain is self-consuming, so once the backlog
        is stamped this is a query that returns nothing. Writes only the
        ordering_* fields — never Resursgrupp, Resurs or Steg."""
        return OrderingDepartmentService(self.env).backfill_batch(limit=limit)
