"""Constants and configurations for maintenance requests."""

from datetime import timedelta

from ...onecore_api.core_api import MAINTENANCE_UNIT_TYPES

# How long a component outcome may wait for its send to OneCore before the
# ärende shows "Komponent ej synkad", counted from the row's last write. The
# sync cron runs every 15 minutes.
COMPONENT_SYNC_GRACE = timedelta(minutes=15)

# Lease status labels
LEASE_STATUS_LABELS = {
    0: "Gällande",
    1: "Kommande",
    2: "Uppsagt",
    3: "Upphört",
    4: "Okänd status",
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
    ("Skyddsrum", "Skyddsrum"),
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

# Priority options with time periods
PRIORITY_OPTIONS = [
    ("0", "Akut"),
    ("1", "1 dag"),
    ("5", "5 dagar"),
    ("7", "7 dagar"),
    ("10", "10 dagar"),
    ("14", "2 veckor"),
    ("21", "3 veckor"),
    ("28", "4 veckor"),
    ("35", "5 veckor"),
    ("42", "6 veckor"),
    ("56", "8 veckor"),
    ("183", "6 månader"),
    ("365", "mer än 1 år"),
]

# Creation origin options
CREATION_ORIGINS = [("mimer-nu", "Mimer.nu"), ("internal", "Internt")]

# Form state options
FORM_STATES = [
    ("rental-property", "Bostad"),
    ("property", "Fastighet"),
    ("building", "Byggnad"),
    ("parking-space", "Bilplats"),
    ("maintenance-unit", "Underhållsenhet"),
    ("facility", "Lokal"),
]

# The form state of each Utrymme. Any other caption, or none, falls back to
# rental-property.
FORM_STATE_BY_SPACE = {
    "Bilplats": "parking-space",
    "Fastighet": "property",
    **dict.fromkeys(BUILDING_SPACE_TYPES, "building"),
    **dict.fromkeys(MAINTENANCE_UNIT_TYPES, "maintenance-unit"),
    "Lokal": "facility",
    "Lägenhet": "rental-property",
}

# Where an ärende's room grid loads components from: an apartment's rooms, a
# maintenance unit as one room, or a facility's rooms
COMPONENT_SOURCE_KINDS = [
    ("rental", "Lägenhet"),
    ("unit", "Underhållsenhet"),
    ("facility", "Lokal"),
]

# The OneCore component types (componentType.typeName) that a Mina sidor
# equipment code ticks on an apartment. A fridge or freezer code also ticks a
# combined unit. SD and DJUR stand for no component.
EQUIPMENT_CODE_COMPONENT_TYPES = {
    "DM": ("Diskmaskin",),
    "SP": ("Spis", "Ugn"),
    "KY": ("Kyl", "Kombiskåp"),
    "FR": ("Frys", "Kombiskåp"),
    "KF": ("Kyl", "Frys", "Kombiskåp"),
    "MU": ("Mikro",),
    "TM": ("Tvättmaskin", "Kombinerad Tvätt/Tork"),
    "TT": ("Torktumlare", "Kombinerad Tvätt/Tork"),
    "TS": ("Torkskåp",),
    "TÅ": ("Torkskåp",),
    "MA": ("Mangel",),
}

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
