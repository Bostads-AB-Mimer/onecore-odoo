"""Constants and configurations for maintenance requests."""

# Lease status labels
LEASE_STATUS_LABELS = {
    0: "Gällande",
    1: "Kommande",
    2: "Uppsagt",
    3: "Upphört",
    4: "Okänd status",
    5: "Preliminärt uppsagt",
    6: "Väntar på signering",
    7: "Ej skickat",
}

# The Utrymme that holds each object kind (core_api.FORM_ITEM_OBJECT_KEYS).
OBJECT_KIND_SPACE_CAPTIONS = {
    "residence": "Lägenhet",
    "parking": "Bilplats",
    "facility": "Lokal",
}

# Space types available for maintenance requests
SPACES = [
    ("Byggnad", "Byggnad"),
    ("Fastighet", "Fastighet"),
    ("Lägenhet", "Lägenhet"),
    ("Tvättstuga", "Tvättstuga"),
    ("Uppgång", "Uppgång"),  # saknas typ i maintenance_unit
    ("Miljöbod", "Miljöbod"),
    ("Lekplats", "Lekplats"),
    ("Lokal", "Lokal"),
    ("Bilplats", "Bilplats"),
    ("Vind", "Vind"),  # saknas typ i maintenance_unit
    ("Källare", "Källare"),  # saknas typ i maintenance_unit
    ("Cykelförråd", "Cykelförråd"),  # saknas typ i maintenance_unit
    ("Övrigt", "Övrigt"),
    ("Gården/Utomhus", "Gården/Utomhus"),
]

SORTED_SPACES = sorted(SPACES)

# Building-related space types
BUILDING_SPACE_TYPES = [
    "Byggnad",
    "Uppgång",
    "Vind",
    "Källare",
    "Cykelförråd",
    "Gården/Utomhus",
    "Övrigt",
]

# Search type options
SEARCH_TYPES = [
    ("leaseId", "Kontraktsnummer"),
    ("rentalObjectId", "Hyresobjekt"),
    ("contactCode", "Kundnummer"),
    ("pnr", "Personnummer (12 siffror)"),
    ("buildingCode", "Byggnadskod"),
    ("propertyName", "Fastighetsnamn"),
]

# The category onecore's work-order odoo-adapter files inspection ärenden
# under. It has no xml-id, so both sides find it by this name.
INSPECTION_CATEGORY_NAME = "Besiktning"

PRIORITY_CUSTOM = "custom"

# Prioritet presets. The value of every non-custom entry IS the number of days
# to förfallodatum — see models/utils/priority.py. PRIORITY_CUSTOM is the
# escape hatch (MIM-2038): the day count then comes from priority_weeks.
# '7' must stay a valid value: onecore's work-order odoo-adapter writes it
# over XML-RPC when creating besiktning requests.
PRIORITY_PRESETS = [
    ("0", "Akut"),
    ("1", "1 dag"),
    ("7", "7 dagar"),
    (PRIORITY_CUSTOM, "Antal veckor"),
]

PRIORITY_MAX_WEEKS = 52

# Legacy Selection values MIM-2038 retired, mapped to the weeks that replace
# them. Consumed by migrations/19.0.1.0.12/pre-migration.py.
LEGACY_PRIORITY_WEEKS = {
    "14": 2,
    "21": 3,
    "28": 4,
    "35": 5,
    "42": 6,
    "56": 8,
    "183": 26,
    "365": 52,
}

# Creation origin options. MIMER_NU_ORIGIN is the tenant self-service inflow;
# OrderingDepartmentService keys its Kundcenter rule on it.
MIMER_NU_ORIGIN = "mimer-nu"
CREATION_ORIGINS = [(MIMER_NU_ORIGIN, "Mimer.nu"), ("internal", "Internt")]

# Form state options
FORM_STATES = [
    ("rental-property", "Bostad"),
    ("property", "Fastighet"),
    ("building", "Byggnad"),
    ("parking-space", "Bilplats"),
    ("maintenance-unit", "Underhållsenhet"),
    ("facility", "Lokal"),
]

# Mail message types on the tenant <-> case channel.
# CUSTOMER_MESSAGE_TYPE is written by onecore's work-order service
# (odoo-adapter.addMessageToWorkOrder) when it forwards a Mina-sidor message.
# RECEIPT_TO_TENANT_MESSAGE_TYPE is our reply confirming receipt; the selection
# value itself is declared on mail.message in onecore_mail_extension, which
# cannot import this module. Keep the two strings in sync.
CUSTOMER_MESSAGE_TYPE = "from_tenant"
RECEIPT_TO_TENANT_MESSAGE_TYPE = "receipt_to_tenant"

# MIM-2036 — the tenant asks for the case to be closed; an Odoo user declines.
# Same rule as above: the selection values live on mail.message in
# onecore_mail_extension, which cannot import this module. Keep in sync.
CLOSE_REQUEST_FROM_TENANT_MESSAGE_TYPE = "close_request_from_tenant"
CLOSE_REQUEST_DECLINED_MESSAGE_TYPE = "close_request_declined"
# Every refusal from request_close_from_tenant starts with this, followed by
# already_pending, closed or hidden. onecore's work-order service matches on it
# to answer 409, so it is part of the cross-repo contract — never reword it.
CLOSE_REQUEST_CONFLICT_PREFIX = "close_request_conflict:"

# Stored on a snapshot when OneCore sends no name (search handlers, tenants).
MISSING_NAME_PLACEHOLDER = "Namn saknas"

# The ärende's links to its location snapshots.
LOCATION_LINK_FIELDS = (
    "rental_property_id",
    "parking_space_id",
    "staircase_id",
    "maintenance_unit_id",
    "facility_id",
    "building_id",
    "property_id",
)

# The ärende's links to the snapshots it owns: its places, contract and tenant.
SNAPSHOT_LINK_FIELDS = LOCATION_LINK_FIELDS + ("lease_id", "tenant_id")

# Utrymmen whose new ärenden can be saved without a location link.
PLACE_OPTIONAL_SPACES = ("Övrigt", "Gården/Utomhus")

# The sort term that promotes an unread supplier message. Mimer's lists sort
# on it; an external contractor's list never does, since the message is their
# own (maintenance.request._order_to_sql).
SUPPLIER_MESSAGE_SORT_FIELD = "supplier_message_unread"

# The ärende's supplier message stamps and flag, and the Ny kundinfo mark.
# Only the server sets them: create() and write() on maintenance.request
# ignore them from anyone else.
SERVER_SET_FIELDS = (
    "last_supplier_message_at",
    "supplier_message_unread",
    "supplier_dialog_ack_at",
    "customer_info_marked",
)

# Context key on the resource group card's actions: their grouped views open
# every group on the page (maintenance.request._open_groups).
OPEN_ALL_GROUPS_CONTEXT_KEY = "onecore_open_all_groups"

# Context key the desktop kanban sends to get the virtual "Makulerade" column
# (maintenance.request.web_read_group). It only shapes the grouping.
CANCELLED_COLUMN_CONTEXT_KEY = "onecore_cancelled_column"
# The column's stage_id group value, an id no stage can have.
CANCELLED_COLUMN_VALUE = -1
CANCELLED_COLUMN_LABEL = "Makulerade"

# Swedish letter order, with digit runs compared as numbers. Used by the Adress
# column (maintenance.request.init), the ärende list's sorts and the resource
# groups' own order (maintenance.team).
SWEDISH_COLLATION = "sv_natural"
SWEDISH_COLLATION_ICU_LOCALE = "sv-u-kn-true"

# Many2one columns of the ärende list that sort on these fields of the linked
# record instead of the comodel's _order.
NAME_SORTED_MANY2ONES = {
    "maintenance_team_id": ("name",),
    "maintenance_request_category_id": ("name",),
    "rental_property_id": ("name",),
    "user_id": ("name", "login"),
    "owner_user_id": ("name", "login"),
}

# Field types whose columns sort in SWEDISH_COLLATION.
SWEDISH_SORTED_FIELD_TYPES = ("char", "text", "selection")
