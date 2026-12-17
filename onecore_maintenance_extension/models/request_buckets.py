"""The buckets behind the request numbers: the resource group card's
(maintenance.team) and the overview's (AreaOverviewService). Literals only;
imports no models and no services."""
from odoo.fields import Domain

# The numbers on the resource group card, by stage xml-id — stage names are
# translated and renameable. "new_info" is any open request with something
# new from or about the customer to acknowledge; it has no stages of its own.
#
# The team's own queue ("Att göra"): what sits with the team.
QUEUE_BUCKETS = {
    "waiting": ("maintenance.stage_0",),
    "active": ("maintenance.stage_1", "maintenance.stage_3", "maintenance.stage_4"),
    "performed": ("maintenance.stage_5",),
    # A returned request is handed back to the team that ordered it, so it is
    # the team's to handle again.
    "returned": ("onecore_maintenance_extension.stage_atersand",),
    "new_info": None,
}
# "Bevakning av beställningar": what the team's members ordered (each counted
# on their Huvudgrupp, else their lowest-id group) that sits with someone
# else. Active is everything not Utförd or Avslutad, so Väntar på handläggning
# counts (the order is still out, picked up or not), and so does Återsänd: a
# request returned to a third team is still open with someone else.
ORDERED_BUCKETS = {
    "active": (
        "maintenance.stage_0",
        "maintenance.stage_1",
        "maintenance.stage_3",
        "maintenance.stage_4",
        "onecore_maintenance_extension.stage_atersand",
    ),
    "performed": ("maintenance.stage_5",),
    "new_info": None,
}
# A kvartersvärd as a person (the area boxes of the overview,
# AreaOverviewService). The box has two parts. Att göra: "assigned" is what
# they are Resurs on in any active stage (is_active_status, Väntar på
# handläggning and Återsänd included), "returned" what they ordered that came
# back; its Aktiva number is assigned on their Resurs side plus returned on
# their orderer side, each request counted once. "Ordered" follows Bevakning's
# rule (OrderingDepartmentService.ordered_by_domain): the orderer is the
# Beställare, else the creator, and only real orderers count. Beställningar:
# what they ordered that sits with someone else (empty Resurs or not theirs, and not
# Återsänd), in the stages of ORDERED_BUCKETS; "performed" is its Utförda,
# everything they ordered that is Utförd.
STEWARD_BUCKETS = {
    "assigned": (
        "maintenance.stage_0",
        "maintenance.stage_1",
        "maintenance.stage_3",
        "maintenance.stage_4",
        "onecore_maintenance_extension.stage_atersand",
    ),
    "returned": ("onecore_maintenance_extension.stage_atersand",),
    "performed": ("maintenance.stage_5",),
    "new_info": None,
}
# The flags that make an open request "Ny kundinfo": an unacknowledged
# message from the tenant, a mark a handläggare set (CustomerInfoService) or
# a newly added tenant. The filter, the card and the overview all use these.
NEW_INFO_FLAGS = (
    "customer_message_unread",
    "customer_info_marked",
    "recently_added_tenant",
)
NEW_INFO_CONDITION = Domain.OR(Domain(flag, "=", True) for flag in NEW_INFO_FLAGS)
# Förfallna and Meddelande från leverantör are not sets of stages but
# conditions on the request, so they have no entry in the stage-set bucket
# dicts above and are handled explicitly, in both blocks.
OVERDUE_BUCKET = "overdue"
SUPPLIER_MESSAGE_BUCKET = "supplier_message"
CONDITION_BUCKETS = {
    OVERDUE_BUCKET: Domain("is_overdue", "=", True),
    # Open requests, Utförd included, with a supplier note Mimer has not
    # acknowledged.
    SUPPLIER_MESSAGE_BUCKET: Domain("supplier_message_unread", "=", True)
    & Domain("stage_id.done", "=", False),
}
# The numbers of a district box on the overview that have a list of their own
# (views/area_overview_views.xml); Väntar på handläggning opens the card's
# queue list. The district's Aktiva is is_active_status (Väntar på
# handläggning and Återsänd included), as in Mitt distrikt with the Aktiva
# filter; Ny kundinfo is QUEUE_BUCKETS "new_info", Förfallna is_overdue.
DISTRICT_LIST_BUCKETS = ("active", "new_info", OVERDUE_BUCKET)
DISTRICT_ACTIVE = Domain("is_active_status", "=", True)
# The numbers of a kvv-area box on the overview, each with its list and the
# list's label.
STEWARD_LIST_LABELS = {
    "active": "Aktiva",
    "new_info": "Ny kundinfo",
    "overdue": "Förfallna",
    "ordered_active": "Beställda, aktiva",
    "performed": "Beställda, utförda",
    "ordered_new_info": "Beställda, ny kundinfo",
    "ordered_supplier_message": "Beställda, meddelande från leverantör",
    "ordered_overdue": "Beställda, förfallna",
}
STEWARD_LIST_BUCKETS = tuple(STEWARD_LIST_LABELS)
CARD_BLOCKS = {
    "queue": QUEUE_BUCKETS,
    "ordered": ORDERED_BUCKETS,
    "steward": STEWARD_BUCKETS,
}
BUCKET_LABELS = {
    "waiting": "Väntar på handläggning",
    "active": "Aktiva",
    "performed": "Utförda",
    "returned": "Återsända",
    "new_info": "Ny kundinfo",
    OVERDUE_BUCKET: "Förfallna",
    SUPPLIER_MESSAGE_BUCKET: "Meddelande från leverantör",
}

