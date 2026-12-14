from collections.abc import Collection

from odoo import fields, models
from odoo.exceptions import UserError
from odoo.fields import Domain

from ..constants import SEARCH_TYPES
from ..request_buckets import NEW_INFO_CONDITION
from ..services.area_overview_service import AreaOverviewService
from ..services.ordering_department_service import clean_department


class SearchFieldsMixin(models.AbstractModel):
    """Mixin for search functionality fields."""

    _name = "maintenance.search.fields.mixin"
    _description = "Search Fields Mixin"

    # ============================================================================
    # PER-USER FILTERS — "mitt distrikt", "mina områden"
    # ============================================================================
    # Search-only booleans that resolve to a domain for the *current* user at
    # search time: which department they belong to (AD), which resource groups
    # they are a member of, which kvv areas they are the steward of. They make
    # the shipped favorites (data/ir_filters.xml) and the "Mitt distrikt" menu
    # one record each instead of one per district, and they need no per-user
    # configuration. Never stored, never computed: reading one gives False.
    #
    # Odoo 19 rewrites ('f', '=', True) to ('f', 'in', [True]) and both
    # ('f', '=', False) and ('f', '!=', True) to ('f', 'not in', [True]) before
    # the search method runs, so favorites can negate any of them.
    ordered_by_my_department = fields.Boolean(
        "Beställt av min enhet",
        store=False,
        search="_search_ordered_by_my_department",
        help="Ärenden vars beställande enhet är min enhet enligt AD.",
    )
    in_my_district = fields.Boolean(
        "I mitt distrikt",
        store=False,
        search="_search_in_my_district",
        help="Ärenden i de distrikt (kostnadsställen) vars resursgrupper jag "
        "är medlem i, där jag är distriktschef eller biträdande, eller där "
        "jag är kvartersvärd, oavsett vilken resursgrupp ärendet ligger hos.",
    )
    at_my_teams = fields.Boolean(
        "Hos mina resursgrupper",
        store=False,
        search="_search_at_my_teams",
        help="Ärenden som ligger hos en resursgrupp jag är medlem i.",
    )
    in_my_kvv_areas = fields.Boolean(
        "I mina kvartersvärdsområden",
        store=False,
        search="_search_in_my_kvv_areas",
        help="Ärenden i de kvartersvärdsområden där jag är kvartersvärd "
        "enligt OneCore.",
    )
    is_performed = fields.Boolean(
        "Utförd",
        store=False,
        search="_search_is_performed",
        help="Ärenden i steget Utförd (klara men inte avslutade).",
    )
    # The one definition of "active" the search filters share (Aktiva,
    # Förfallna, Blockerat, Klart, Ej schemalagt): Utförd is not a done
    # stage, so "not done" alone would count it.
    is_active_status = fields.Boolean(
        "Aktiv",
        store=False,
        search="_search_is_active_status",
        help="Ärenden som varken är utförda eller avslutade. Väntar på "
        "handläggning och Återsänd räknas som aktiva.",
    )
    # Past due and still active: the Förfallna filter and the resource group
    # card's Förfallna numbers. Requests without a due date never count.
    is_overdue = fields.Boolean(
        "Förfallen",
        store=False,
        search="_search_is_overdue",
        help="Ärenden vars förfallodatum har passerat och som inte är utförda "
        "eller avslutade.",
    )
    # Something new from or about the customer: an unacknowledged message, a
    # Ny kundinfo mark or a newly added tenant (request_buckets.NEW_INFO_FLAGS).
    # The Ny kundinfo filter adds "open".
    has_new_customer_info = fields.Boolean(
        "Ny kundinfo",
        store=False,
        search="_search_has_new_customer_info",
        help="Ärenden med ett okvitterat meddelande från kund, en markering "
        "om ny kundinfo eller en nyligen tillagd hyresgäst.",
    )
    # The domain behind the resource group card's "Bevakning" numbers
    # (maintenance.team._ordered_domain). Not in the search view: nobody
    # types a team id.
    ordered_by_team_id = fields.Integer(
        "Beställt av resursgrupp",
        store=False,
        search="_search_ordered_by_team_id",
        help="Ärenden beställda av någon av resursgruppens medlemmars "
        "avdelningar.",
    )
    # The domains behind the overview's numbers (AreaOverviewService). Not in
    # the search view: nobody types a team or area id.
    in_district_of_team_id = fields.Integer(
        "I resursgruppens distrikt",
        store=False,
        search="_search_in_district_of_team_id",
        help="Ärenden med resursgruppens kostnadsställe, oavsett vilken "
        "resursgrupp ärendet ligger hos.",
    )
    steward_assigned_area_id = fields.Integer(
        "Kvartersvärden är resurs",
        store=False,
        search="_search_steward_assigned_area_id",
        help="Ärenden där kvartersvärdsområdets kvartersvärd är resurs.",
    )
    steward_ordered_area_id = fields.Integer(
        "Kvartersvärden är beställare",
        store=False,
        search="_search_steward_ordered_area_id",
        help="Ärenden som kvartersvärdsområdets kvartersvärd har beställt.",
    )
    steward_ordered_elsewhere_area_id = fields.Integer(
        "Kvartersvärdens beställning hos någon annan",
        store=False,
        search="_search_steward_ordered_elsewhere_area_id",
        help="Ärenden som kvartersvärdsområdets kvartersvärd har beställt, som "
        "inte är återsända och där någon annan eller ingen är resurs.",
    )
    # The stage condition behind one number on the resource group card, e.g.
    # "queue:active" or "ordered:new_info" (maintenance.team._card_bucket_domain).
    # Lets the card's drilldown actions, which are XML records, filter on the
    # same definition the count uses.
    card_bucket = fields.Char(
        "Siffra på resursgruppskortet",
        store=False,
        search="_search_card_bucket",
    )

    # ------------------------------------------------------------------
    # What the current user is
    # ------------------------------------------------------------------
    # sudo: a contractor's env cannot read other users, teams' members or
    # the kvv-area master; the answers are about the current user only.
    def _my_department(self):
        """The current user's AD department in the form stamped on requests."""
        return clean_department(self.env.user.sudo().ad_office_location)

    def _my_teams(self):
        """Teams the current user is a member of, archived ones included.

        District teams are archived in prod until kvartersvärdarna start
        working in Odoo, yet they carry the cost_center_code that says which
        district the user belongs to.
        """
        return (
            self.env["maintenance.team"]
            .sudo()
            .with_context(active_test=False)
            .search([("member_ids", "in", [self.env.user.id])])
        )

    def _my_kvv_areas(self):
        """The kvv areas the current user is the steward of, by code."""
        Area = self.env["maintenance.kvv.area"].sudo()
        keycloak_id = self.env.user.sudo().oauth_uid
        if not keycloak_id:
            return Area.browse()
        return Area.search(
            [("responsible_keycloak_id", "=", keycloak_id)], order="code, id"
        )

    def _my_kvv_area_codes(self):
        """Codes of the kvv areas the current user is the steward of."""
        return [area.code for area in self._my_kvv_areas() if area.code]

    def _my_led_cost_center_codes(self):
        """Codes of the districts the current user leads or deputises."""
        keycloak_id = self.env.user.sudo().oauth_uid
        if not keycloak_id:
            return []
        cost_centers = (
            self.env["maintenance.cost.center"]
            .sudo()
            .search(
                [
                    "|",
                    ("lead_keycloak_id", "=", keycloak_id),
                    ("deputy_keycloak_id", "=", keycloak_id),
                ]
            )
        )
        return [cost_center.code for cost_center in cost_centers if cost_center.code]

    def _my_district_codes(self):
        """Codes of the current user's districts: those of their teams, those
        they lead or deputise, and those of the kvv areas they are the
        steward of. Sorted."""
        codes = {team.cost_center_code for team in self._my_teams()}
        codes.update(self._my_led_cost_center_codes())
        codes.update(area.cost_center_code for area in self._my_kvv_areas())
        return sorted(codes - {False, None, ""})

    # ------------------------------------------------------------------
    # Search methods
    # ------------------------------------------------------------------
    @staticmethod
    def _boolean_search_domain(operator, value, domain):
        """Map a boolean search condition onto ``domain`` (the True case).

        Handles the normalised ``in``/``not in`` the ORM sends (see the field
        comment above); anything else is left to the ORM, which then retries
        with the inverse operator and negates the result.
        """
        if operator not in ("in", "not in"):
            return NotImplemented
        wanted = {bool(v) for v in value}
        if not wanted:
            return Domain(operator != "in")
        if wanted == {True, False}:
            return Domain(operator == "in")
        positive = (operator == "in") == (True in wanted)
        return Domain(domain) if positive else ~Domain(domain)

    def _search_ordered_by_my_department(self, operator, value):
        department = self._my_department()
        domain = (
            Domain("ordering_department", "=", department)
            if department
            else Domain(False)
        )
        return self._boolean_search_domain(operator, value, domain)

    def _search_in_my_district(self, operator, value):
        codes = self._my_district_codes()
        domain = Domain("cost_center_code", "in", codes) if codes else Domain(False)
        return self._boolean_search_domain(operator, value, domain)

    def _search_at_my_teams(self, operator, value):
        team_ids = self._my_teams().ids
        domain = (
            Domain("maintenance_team_id", "in", team_ids) if team_ids else Domain(False)
        )
        return self._boolean_search_domain(operator, value, domain)

    def _search_in_my_kvv_areas(self, operator, value):
        codes = self._my_kvv_area_codes()
        domain = Domain("kvv_area_code", "in", codes) if codes else Domain(False)
        return self._boolean_search_domain(operator, value, domain)

    def _search_has_new_customer_info(self, operator, value):
        return self._boolean_search_domain(operator, value, NEW_INFO_CONDITION)

    def _search_is_performed(self, operator, value):
        # By xml-id, never by name: stage names are translated and renameable
        # stage_5 = Utförd, owned by us under the stock xml-id.
        stage = self.env.ref("maintenance.stage_5", raise_if_not_found=False)
        domain = Domain("stage_id", "=", stage.id) if stage else Domain(False)
        return self._boolean_search_domain(operator, value, domain)

    def _active_status_domain(self):
        domain = Domain("stage_id.done", "=", False)
        stage = self.env.ref("maintenance.stage_5", raise_if_not_found=False)
        if stage:
            domain &= Domain("stage_id", "!=", stage.id)
        return domain

    def _search_is_active_status(self, operator, value):
        return self._boolean_search_domain(
            operator, value, self._active_status_domain()
        )

    def _search_is_overdue(self, operator, value):
        domain = (
            Domain("due_date", "<", fields.Date.context_today(self))
            & self._active_status_domain()
        )
        return self._boolean_search_domain(operator, value, domain)

    def _search_card_bucket(self, operator, value):
        if operator in ("in", "not in") and not isinstance(value, str):
            keys = list(value)
        elif operator in ("=", "!="):
            keys = [value]
        else:
            return NotImplemented
        Team = self.env["maintenance.team"]
        domain = Domain.OR(Team._card_bucket_domain(key) for key in keys)
        return ~domain if operator in ("!=", "not in") else domain

    def _search_ordered_by_team_id(self, operator, value):
        """Requests ordered by any department a member of the team belongs to
        (see maintenance.team._member_departments)."""
        parsed = self._id_search_values(operator, value)
        if parsed is None:
            return NotImplemented
        team_ids, negate = parsed
        # browse, not search: archived teams still have members with
        # departments.
        departments = self.env["maintenance.team"].browse(team_ids)._member_departments()
        domain = (
            Domain("ordering_department", "in", sorted(departments))
            if departments
            else Domain(False)
        )
        return ~domain if negate else domain

    @staticmethod
    def _id_search_values(operator, value):
        """(ids, negate) for an Integer id search field, or None when the
        operator is not handled. Raises UserError for a value that is not a
        number."""
        if operator in ("=", "in"):
            negate = False
        elif operator in ("!=", "not in"):
            negate = True
        else:
            return None
        if isinstance(value, Collection) and not isinstance(value, str):
            values = value
        else:
            values = [value]
        ids = []
        for v in values:
            if not v:
                continue
            try:
                ids.append(int(v))
            except (TypeError, ValueError, OverflowError):
                raise UserError(
                    f"Ogiltigt sökvärde {v!r}: ange ett id (ett heltal)."
                )
        return ids, negate

    def _search_in_district_of_team_id(self, operator, value):
        """Requests with the cost center code of the team(s), at any team."""
        parsed = self._id_search_values(operator, value)
        if parsed is None:
            return NotImplemented
        team_ids, negate = parsed
        # browse, not search: archived district teams carry the code too.
        codes = sorted(
            set(
                self.env["maintenance.team"]
                .sudo()
                .browse(team_ids)
                .exists()
                .mapped("cost_center_code")
            )
            - {False}
        )
        domain = Domain("cost_center_code", "in", codes) if codes else Domain(False)
        return ~domain if negate else domain

    def _search_steward_area(self, role, operator, value):
        parsed = self._id_search_values(operator, value)
        if parsed is None:
            return NotImplemented
        area_ids, negate = parsed
        service = AreaOverviewService(self.env)
        areas = self.env["maintenance.kvv.area"].sudo().browse(area_ids).exists()
        domain = Domain.OR(service.steward_domain(area, role) for area in areas)
        return ~domain if negate else domain

    def _search_steward_assigned_area_id(self, operator, value):
        return self._search_steward_area("assigned", operator, value)

    def _search_steward_ordered_area_id(self, operator, value):
        return self._search_steward_area("ordered", operator, value)

    def _search_steward_ordered_elsewhere_area_id(self, operator, value):
        return self._search_steward_area("ordered_elsewhere", operator, value)

    # Search inputs
    search_value = fields.Char("Search", store=True)
    search_type = fields.Selection(
        SEARCH_TYPES,
        string="Search Type",
        default="pnr",
        required=True,
        store=True,
    )

    # Search option fields (populated by handlers, transient - not stored)
    property_option_id = fields.Many2one(
        "maintenance.property.option",
        string="Property Option Id",
        store=False,
        domain=lambda self: [("user_id", "=", self.env.user.id)],
        readonly=False,
    )
    building_option_id = fields.Many2one(
        "maintenance.building.option",
        string="Building Option Id",
        store=False,
        domain=lambda self: [("user_id", "=", self.env.user.id)],
        readonly=False,
    )
    rental_property_option_id = fields.Many2one(
        "maintenance.rental.property.option",
        string="Rental Property Option Id",
        store=False,
        domain=lambda self: [("user_id", "=", self.env.user.id)],
        readonly=False,
    )
    maintenance_unit_option_id = fields.Many2one(
        "maintenance.maintenance.unit.option",
        string="Maintenance Unit Option",
        store=False,
        domain=lambda self: [("user_id", "=", self.env.user.id)],
        readonly=False,
    )
    tenant_option_id = fields.Many2one(
        "maintenance.tenant.option",
        string="Tenant",
        store=False,
        domain=lambda self: [("user_id", "=", self.env.user.id)],
        readonly=False,
    )
    lease_option_id = fields.Many2one(
        "maintenance.lease.option",
        string="Lease",
        store=False,
        domain=lambda self: [("user_id", "=", self.env.user.id)],
        readonly=False,
    )
    parking_space_option_id = fields.Many2one(
        "maintenance.parking.space.option",
        string="Parking Space",
        store=False,
        domain=lambda self: [("user_id", "=", self.env.user.id)],
        readonly=False,
    )
    facility_option_id = fields.Many2one(
        "maintenance.facility.option",
        string="Facility",
        store=False,
        domain=lambda self: [("user_id", "=", self.env.user.id)],
        readonly=False,
    )
