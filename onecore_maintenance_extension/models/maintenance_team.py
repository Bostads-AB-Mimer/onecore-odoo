from collections import defaultdict

from odoo import api, fields, models
from odoo.exceptions import UserError
from odoo.fields import Domain
from odoo.orm.utils import parse_field_expr
from odoo.tools import SQL

from .constants import SWEDISH_COLLATION

from .request_buckets import (
    BUCKET_LABELS,
    CARD_BLOCKS,
    CONDITION_BUCKETS,
    DISTRICT_LIST_BUCKETS,
    NEW_INFO_CONDITION,
    NEW_INFO_FLAGS,
    ORDERED_BUCKETS,
    OVERDUE_BUCKET,
    QUEUE_BUCKETS,
    SUPPLIER_MESSAGE_BUCKET,
)
from .services.maintenance_workflow_service import MaintenanceStageManager
from .services.ordering_department_service import OrderingDepartmentService
from .utils.sql_collation import collate_if_available


class MaintenanceTeam(models.Model):
    _inherit = 'maintenance.team'
    # By name, in Swedish letter order (_order_field_to_sql). An automatic pick
    # that must not follow the names passes order="id".
    _order = "name, id"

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

    def _order_field_to_sql(self, alias, field_name, direction, nulls, query):
        if parse_field_expr(field_name) != ("name", None):
            return super()._order_field_to_sql(
                alias, field_name, direction, nulls, query
            )
        expr = collate_if_available(
            self.env.cr,
            self._field_to_sql(alias, "name", query),
            SWEDISH_COLLATION,
        )
        # A grouped query must also group by what it orders on.
        query._order_groupby.append(expr)
        return SQL("%s %s %s", expr, direction, nulls)

    # ------------------------------------------------------------------
    # Who the team's people are
    # ------------------------------------------------------------------
    def _orderer_team_ids(self):
        """{user id: team id} for the members of ``self`` whose orders count
        on a team in ``self``: each person counts on one group only, their
        Huvudgrupp or else the lowest-id group they are in
        (MaintenanceStageManager.resolve_orderer_teams).

        A resource group is a work queue and orders nothing itself; what it
        ordered is what its people ordered. sudo: a contractor cannot read
        other users. Archived users still in a group are included.
        """
        members = self.sudo().with_context(active_test=False).member_ids
        resolved = MaintenanceStageManager(self.env).resolve_orderer_teams(members)
        return {
            user_id: team.id for user_id, team in resolved.items() if team in self
        }

    @api.model
    def _ordered_domain(self, user_ids):
        """Requests ordered by ``user_ids``: the owner, or the creator when
        there is no owner, and a department that names a real orderer
        (OrderingDepartmentService.ordered_by_domain). False when there are
        no users."""
        if not user_ids:
            return False
        return OrderingDepartmentService(self.env).ordered_by_domain(
            self.env["res.users"].browse(list(user_ids))
        )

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
            domain &= NEW_INFO_CONDITION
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
            [*groupby, "stage_id", *NEW_INFO_FLAGS],
            ["__count"],
        )
        size = len(groupby)
        for row in rows:
            keys, stage = row[:size], row[size]
            flags, count = row[size + 1 : -1], row[-1]
            key = tuple(k.id if isinstance(k, models.BaseModel) else k for k in keys)
            for bucket, xml_ids in buckets.items():
                if stage.id not in stage_ids[bucket]:
                    continue
                if xml_ids is None and not any(flags):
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
        orderer_team = self._orderer_team_ids()
        ordered_domain = self._ordered_domain(list(orderer_team))
        zero = dict.fromkeys(ORDERED_BUCKETS, 0)
        if ordered_domain is False:
            for team in self:
                team.ordered_active_count = 0
                team.ordered_performed_count = 0
                team.ordered_new_info_count = 0
                team.ordered_overdue_count = 0
                team.ordered_supplier_message_count = 0
            return
        groupby = ["owner_user_id", "create_uid", "maintenance_team_id"]
        counts = self._count_requests_by_bucket(ordered_domain, groupby, ORDERED_BUCKETS)
        overdue, supplier_message = (
            self._count_requests_matching(
                ordered_domain, groupby, CONDITION_BUCKETS[bucket]
            )
            for bucket in (OVERDUE_BUCKET, SUPPLIER_MESSAGE_BUCKET)
        )

        def counted_on(key):
            """The group the request's orderer counts on, when the request
            sits with another team; what sits with the team itself is
            already in its own queue."""
            owner_id, creator_id, at_team_id = key
            team_id = orderer_team.get(owner_id or creator_id)
            return team_id if team_id != at_team_id else None

        bucket_totals = defaultdict(lambda: dict(zero))
        for key, bucket_counts in counts.items():
            team_id = counted_on(key)
            if team_id:
                for bucket, count in bucket_counts.items():
                    bucket_totals[team_id][bucket] += count
        overdue_totals = defaultdict(int)
        supplier_message_totals = defaultdict(int)
        for source, target in (
            (overdue, overdue_totals),
            (supplier_message, supplier_message_totals),
        ):
            for key, count in source.items():
                team_id = counted_on(key)
                if team_id:
                    target[team_id] += count

        for team in self:
            totals = bucket_totals.get(team.id, zero)
            team.ordered_overdue_count = overdue_totals[team.id]
            team.ordered_supplier_message_count = supplier_message_totals[team.id]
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
        title = f"{self.name}, hela distriktet: {BUCKET_LABELS[bucket]}"
        action.update(name=title, display_name=title)
        return action
