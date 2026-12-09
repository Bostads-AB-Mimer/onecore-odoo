from collections import defaultdict

from odoo import fields, models
from odoo.exceptions import UserError
from odoo.fields import Domain

from .services.ordering_department_service import clean_department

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
# "Bevakning av beställningar": what the team's people ordered that sits with
# someone else. Active is everything not Utförd or Avslutad, so Väntar på
# handläggning counts (the order is still out, picked up or not), and so does
# Återsänd: a request returned to a third team, e.g. Kundcenter because the
# orderer is in no resource group, is still open with someone else.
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
# AreaOverviewService). "assigned" is what they are Resurs on, "returned" and
# "performed" what they ordered that came back or was done. The area's Aktiva
# number is assigned on their Resurs side plus returned on their orderer side.
STEWARD_BUCKETS = {
    "assigned": (
        "maintenance.stage_0",
        "maintenance.stage_1",
        "maintenance.stage_3",
        "maintenance.stage_4",
    ),
    "returned": ("onecore_maintenance_extension.stage_atersand",),
    "performed": ("maintenance.stage_5",),
    "new_info": None,
}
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
# queue list.
DISTRICT_LIST_BUCKETS = ("active", "new_info", OVERDUE_BUCKET)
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


class MaintenanceTeam(models.Model):
    _inherit = 'maintenance.team'

    # Väntar på handläggning. Name kept from before the card had more numbers.
    first_column_request_count = fields.Integer(
        compute='_compute_queue_request_counts',
        string="First Column Requests"
    )
    active_request_count = fields.Integer(
        "Aktiva", compute="_compute_queue_request_counts"
    )
    performed_request_count = fields.Integer(
        "Utförda", compute="_compute_queue_request_counts"
    )
    returned_request_count = fields.Integer(
        "Återsända", compute="_compute_queue_request_counts"
    )
    new_info_request_count = fields.Integer(
        "Ny kundinfo", compute="_compute_queue_request_counts"
    )
    overdue_request_count = fields.Integer(
        "Förfallna", compute="_compute_queue_request_counts"
    )
    supplier_message_request_count = fields.Integer(
        "Meddelande från leverantör", compute="_compute_queue_request_counts"
    )
    ordered_active_count = fields.Integer(
        "Beställda, aktiva", compute="_compute_ordered_request_counts"
    )
    ordered_performed_count = fields.Integer(
        "Beställda, utförda", compute="_compute_ordered_request_counts"
    )
    ordered_new_info_count = fields.Integer(
        "Beställda, ny kundinfo", compute="_compute_ordered_request_counts"
    )
    ordered_overdue_count = fields.Integer(
        "Beställda, förfallna", compute="_compute_ordered_request_counts"
    )
    ordered_supplier_message_count = fields.Integer(
        "Beställda, meddelande från leverantör",
        compute="_compute_ordered_request_counts",
    )
    # OneCore cost center (= distrikt) this team is responsible for, e.g.
    # "61140" for Distrikt Väst. "Tilldela resursgrupp" on a request pairs
    # request.cost_center_code with this field — never with the (translatable,
    # renameable) team name. Seeded from data/maintenance.team.csv.
    cost_center_code = fields.Char(
        string="Kostnadsställe (distrikt)",
        index=True,
        help="Kod för kostnadsstället/distriktet i OneCore, t.ex. 61140 för "
        "Distrikt Väst. Används av knappen 'Tilldela resursgrupp' på ärenden. "
        "För de förvalda resursgrupperna underhålls kopplingen i "
        "data/maintenance.team.csv och skrivs om därifrån vid varje "
        "moduluppgradering — ändringar här överlever bara till nästa release.",
    )

    # ------------------------------------------------------------------
    # Who the team's people are
    # ------------------------------------------------------------------
    def _member_departments(self):
        """AD departments of the members, in the form stamped on requests.

        A resource group is a work queue and orders nothing itself; what it
        ordered is what its people's departments ordered. sudo: a contractor
        cannot read other users. Active members only (the relation hides
        archived users) — an ex-member's department did not order on the
        team's behalf.
        """
        return {
            clean_department(member.ad_office_location)
            for member in self.sudo().member_ids
        } - {False}

    # ------------------------------------------------------------------
    # Counting, shared by the card numbers and the lists they open
    # ------------------------------------------------------------------
    def _bucket_stage_ids(self, buckets):
        """{bucket: stage ids}. new_info counts in every open stage."""
        open_stage_ids = set(self.env["maintenance.stage"].search([("done", "=", False)]).ids)
        result = {}
        for bucket, xml_ids in buckets.items():
            if xml_ids is None:
                result[bucket] = open_stage_ids
                continue
            stages = [self.env.ref(xml_id, raise_if_not_found=False) for xml_id in xml_ids]
            result[bucket] = {stage.id for stage in stages if stage}
        return result

    def _bucket_domain(self, buckets, bucket):
        domain = Domain("stage_id", "in", sorted(self._bucket_stage_ids(buckets)[bucket]))
        if buckets[bucket] is None:
            domain &= Domain("customer_message_unread", "=", True) | Domain(
                "recently_added_tenant", "=", True
            )
        return domain

    def _card_bucket_domain(self, key):
        """The stage condition behind one card number, e.g. "ordered:active".

        The drilldown actions filter on it through the search-only
        card_bucket field, so the stages behind a number are defined once,
        here, for both the count and the list it opens.
        """
        block, _sep, bucket = (key or "").partition(":")
        buckets = CARD_BLOCKS.get(block, {})
        if block in CARD_BLOCKS and bucket in CONDITION_BUCKETS:
            return CONDITION_BUCKETS[bucket]
        if bucket not in buckets:
            raise ValueError(f"Unknown card bucket: {key!r}")
        return self._bucket_domain(buckets, bucket)

    def _count_requests_by_bucket(self, domain, groupby, buckets):
        """Count active requests matching ``domain`` per bucket and group.

        One query whatever the number of groups. Returns
        {group key: {bucket: count}}, the key being a tuple of the
        ``groupby`` values (ids for relations). Not tied to teams: the same
        call keyed on cost_center_code or kvv_area_code gives the numbers
        for a district or a kvv area.
        """
        stage_ids = self._bucket_stage_ids(buckets)
        counts = defaultdict(lambda: dict.fromkeys(buckets, 0))
        rows = self.env["maintenance.request"]._read_group(
            Domain(domain) & Domain("archive", "=", False),
            [*groupby, "stage_id", "customer_message_unread", "recently_added_tenant"],
            ["__count"],
        )
        for *keys, stage, message_unread, new_tenant, count in rows:
            key = tuple(k.id if isinstance(k, models.BaseModel) else k for k in keys)
            for bucket, xml_ids in buckets.items():
                if stage.id not in stage_ids[bucket]:
                    continue
                if xml_ids is None and not (message_unread or new_tenant):
                    continue
                counts[key][bucket] += count
        return counts

    def _count_requests_matching(self, domain, groupby, condition):
        """Count non-archived requests matching ``domain`` and ``condition``.

        One query. Returns {group key: count}, keyed like
        ``_count_requests_by_bucket``.
        """
        rows = self.env["maintenance.request"]._read_group(
            Domain(domain) & Domain("archive", "=", False) & Domain(condition),
            groupby,
            ["__count"],
        )
        counts = defaultdict(int)
        for *keys, count in rows:
            key = tuple(k.id if isinstance(k, models.BaseModel) else k for k in keys)
            counts[key] += count
        return counts

    def _compute_queue_request_counts(self):
        counts = self._count_requests_by_bucket(
            [("maintenance_team_id", "in", self.ids)],
            ["maintenance_team_id"],
            QUEUE_BUCKETS,
        )
        overdue, supplier_message = (
            self._count_requests_matching(
                [("maintenance_team_id", "in", self.ids)],
                ["maintenance_team_id"],
                CONDITION_BUCKETS[bucket],
            )
            for bucket in (OVERDUE_BUCKET, SUPPLIER_MESSAGE_BUCKET)
        )
        for team in self:
            team_counts = counts[(team.id,)]
            team.overdue_request_count = overdue[(team.id,)]
            team.supplier_message_request_count = supplier_message[(team.id,)]
            team.first_column_request_count = team_counts["waiting"]
            team.active_request_count = team_counts["active"]
            team.performed_request_count = team_counts["performed"]
            team.returned_request_count = team_counts["returned"]
            team.new_info_request_count = team_counts["new_info"]

    def _compute_ordered_request_counts(self):
        departments = {team.id: team._member_departments() for team in self}
        ordered_domain = [
            ("ordering_department", "in", sorted(set().union(*departments.values())))
        ]
        groupby = ["ordering_department", "maintenance_team_id"]
        counts = self._count_requests_by_bucket(ordered_domain, groupby, ORDERED_BUCKETS)
        overdue, supplier_message = (
            self._count_requests_matching(
                ordered_domain, groupby, CONDITION_BUCKETS[bucket]
            )
            for bucket in (OVERDUE_BUCKET, SUPPLIER_MESSAGE_BUCKET)
        )
        for team in self:
            totals = dict.fromkeys(ORDERED_BUCKETS, 0)
            team.ordered_overdue_count = sum(
                count
                for (department, at_team_id), count in overdue.items()
                if department in departments[team.id] and at_team_id != team.id
            )
            team.ordered_supplier_message_count = sum(
                count
                for (department, at_team_id), count in supplier_message.items()
                if department in departments[team.id] and at_team_id != team.id
            )
            for (department, at_team_id), bucket_counts in counts.items():
                # Ordered by the team's people and sitting with someone else;
                # what sits with the team is already in its own queue.
                if department in departments[team.id] and at_team_id != team.id:
                    for bucket, count in bucket_counts.items():
                        totals[bucket] += count
            team.ordered_active_count = totals["active"]
            team.ordered_performed_count = totals["performed"]
            team.ordered_new_info_count = totals["new_info"]

    # ------------------------------------------------------------------
    # Card drilldown
    # ------------------------------------------------------------------
    # One ir.actions.act_window record per number (maintenance_team_view.xml),
    # and a second one per number for district teams (a cost center code), which
    # groups the list differently. Each has its own path and a domain and
    # context on active_id. The URL keeps path and team, so the list and its
    # grouping survive a new tab, a shared link or browser Back; an action
    # built here as a dict would fall back to the stock action or to an
    # unfiltered list.
    def _open_requests(self, block, heading):
        self.ensure_one()
        bucket = self.env.context.get("request_bucket")
        if bucket not in CARD_BLOCKS[block] and bucket not in CONDITION_BUCKETS:
            raise ValueError(f"Unknown request bucket: {bucket!r}")
        suffix = "_district" if self.cost_center_code else ""
        action = self.env["ir.actions.act_window"]._for_xml_id(
            f"onecore_maintenance_extension.action_team_{block}_{bucket}{suffix}"
        )
        label = BUCKET_LABELS[bucket]
        title = f"{self.name}: {heading}{label.lower() if heading else label}"
        # The web client shows display_name before name. Only the click gets
        # the team in the title; a restored URL shows the record's own name.
        action.update(name=title, display_name=title)
        return action

    def action_open_queue_requests(self):
        """The requests behind one "Att göra" number (context: request_bucket)."""
        return self._open_requests("queue", "")

    def action_open_ordered_requests(self):
        """The requests behind one "Bevakning" number (context: request_bucket)."""
        return self._open_requests("ordered", "Beställda, ")

    def action_open_district_requests(self):
        """The requests behind one number of the overview's district box
        (context: request_bucket), on the team's cost center at any team."""
        self.check_access("read")
        self.ensure_one()
        bucket = self.env.context.get("request_bucket")
        if bucket not in DISTRICT_LIST_BUCKETS:
            raise UserError(f"Okänd siffra i distriktet: {bucket!r}.")
        action = self.env["ir.actions.act_window"]._for_xml_id(
            f"onecore_maintenance_extension.action_district_{bucket}"
        )
        title = f"{self.name}: {BUCKET_LABELS[bucket]}"
        action.update(name=title, display_name=title)
        return action
