"""Beställande avdelning on maintenance requests (MIM-1970, MIM-2011).

Who *ordered* the request, as opposed to who it currently sits with
(``maintenance_team_id``). The orderer is a person, and every Mimer employee
belongs to exactly one unit in AD (Entra ID ``officeLocation``), so the
department is read straight off the orderer's user record — written there at
every SSO login by onecore_auth, or by the seed import for the password users.
No mapping table and no resource-group membership: a department is an
attribute of the person, not a work queue, and it is what the follow-up views
(MIM-1975/1976/1977) filter and group on. Resource groups stay what they are:
where a request sits, and where Återsänd hands it back to.

Stamped at create and never recomputed on read:

* A report that derives the orderer at read time rewrites history: "ordered by
  Distrikt Öst in March" must not become a different answer in May because
  somebody changed department.
* Mina sidor-ärenden are created over XML-RPC with a technical integration
  user as ``create_uid``, which has no department. Those are stamped from
  ``creation_origin`` with the value of a system parameter instead ("Mina
  sidor" in prod): a tenant ordered them, and Kundcenter only distributes them.

Kundcenter distributes requests without ordering them. A request a member of
Kundcenter creates is stamped "Förmedlat av Kundcenter", except in the
categories Kundcenter orders in (keys), and Kundcenter's moves never make it
the orderer. A request without a real orderer (Mina sidor, mediated by
Kundcenter, an orderer who has left or nobody can follow up, or one who took
it over) gets one when someone else passes it on to another resource group
(pass_on). A real orderer, who created the request, is kept.

Write path only: create(), the backfill cron and pass_on(). The read path
stays free of work.
"""

import logging

from markupsafe import Markup
from odoo import fields
from odoo.fields import Domain

from ..constants import MIMER_NU_ORIGIN
from .external_contractor_service import ExternalContractorService
from .maintenance_workflow_service import FieldChangeTracker, MaintenanceStageManager

_logger = logging.getLogger(__name__)

# ir.config_parameter key for the department stamped on Mina sidor requests.
# The default matches no AD unit; placeholder departments are never counted as
# ordered by a resource group's members.
# A parameter, so changing it does not take a release.
MIMER_NU_DEPARTMENT_PARAM = "onecore_maintenance_extension.mimer_nu_ordering_department"
MIMER_NU_DEPARTMENT_DEFAULT = "Mina sidor"

# Stamped on requests a member of Kundcenter creates outside the categories
# Kundcenter orders in (maintenance.request.category.kundcenter_orders):
# Kundcenter passes those on without ordering them. Matches no AD unit and is
# never counted as ordered by a resource group's members.
KUNDCENTER_MEDIATED_DEPARTMENT = "Förmedlat av Kundcenter"


def clean_department(value):
    """The stored form of an AD unit: stripped, or False when empty.

    Shared by the create path and the backfill so the two can never
    disagree. Nothing beyond the strip: AD is being cleaned up to one
    spelling per unit, and the value is shown as-is in the search facet.
    """
    if not value:
        return False
    return str(value).strip() or False


class OrderingDepartmentService:
    """Resolve, stamp and backfill the ordering department of a request."""

    def __init__(self, env):
        self.env = env
        self._kundcenter_ids = None

    # ------------------------------------------------------------------
    # Resolution
    # ------------------------------------------------------------------
    def kundcenter_member_ids(self):
        """Ids of Kundcenter's members, looked up once per service."""
        if self._kundcenter_ids is None:
            team = MaintenanceStageManager(self.env).kundcenter_team()
            self._kundcenter_ids = set(team.member_ids.ids) if team else set()
        return self._kundcenter_ids

    @staticmethod
    def ordered_by_tenant(request):
        """A Mina sidor request nobody has passed on: its orderer is still the
        integration user who created it, standing in for the tenant."""
        return request.creation_origin == MIMER_NU_ORIGIN and (
            not request.owner_user_id or request.owner_user_id == request.create_uid
        )

    def mediated_by_kundcenter(self, request):
        """Created by a member of Kundcenter in a category Kundcenter does not
        order in: Kundcenter passes the request on without ordering it."""
        orderer = request.owner_user_id or request.create_uid
        return (
            orderer.id in self.kundcenter_member_ids()
            and not request.maintenance_request_category_id.kundcenter_orders
        )

    @staticmethod
    def department_may_arrive(active, oauth_uid):
        """An orderer without a department may still get one: an active user
        linked to Keycloak, whose unit is written at their next SSO login."""
        return bool(active and oauth_uid)

    def placeholder_departments(self):
        """Departments that name no orderer. A blank parameter adds nothing,
        so an empty department is never a placeholder."""
        return {self.mimer_nu_department(), KUNDCENTER_MEDIATED_DEPARTMENT} - {False}

    def has_real_orderer(self, request, placeholders):
        """Whether somebody ordered ``request`` who follows it up.

        Only the user who created a request can be its real orderer. No real
        orderer: no owner; an owner who took the request over (not its
        creator); an archived owner, who has left; a Mina sidor request still
        owned by the integration user, whatever its stamp; a placeholder
        department (``placeholders``, from placeholder_departments); an
        unstamped request the backfill has given up on, would stamp mediated,
        or whose owner can never get a department (not linked to Keycloak).
        An owner whose unit is pending is a real orderer: the backfill fills
        in their department.
        """
        owner = request.owner_user_id
        if (
            not owner
            or owner != request.create_uid
            or self.ordered_by_tenant(request)
        ):
            return False
        # sudo: called in the mover's env, which may be denied the owner's
        # oauth_uid.
        owner = owner.sudo()
        if not owner.active:
            return False
        if request.ordering_department:
            return request.ordering_department not in placeholders
        if request.ordering_backfilled_at or self.mediated_by_kundcenter(request):
            return False
        return self.may_have_department(owner)

    def may_have_department(self, user):
        """``user`` has a department, or may still get one
        (department_may_arrive). Nobody else can be the real orderer of a
        request without a department."""
        user = user.sudo()
        return bool(self.department_of(user)) or self.department_may_arrive(
            user.active, user.oauth_uid
        )

    def ordered_by_domain(self, users):
        """Requests ``users`` ordered, for "Bevakning av beställningar".

        The orderer is the owner, or the creator when there is no owner, and
        is one of ``users``. The department must name a real orderer by the
        rule of has_real_orderer: a stamped department that is no
        placeholder, or none yet while the backfill may still fill it in
        (not given up, not mediated by Kundcenter, and an orderer who
        may_have_department). So nothing the integration account creates
        (Mina sidor, Besiktning) counts as ordered by it.

        Unlike has_real_orderer, the orderer is whoever is Beställare now: an
        owner who took the request over or had it passed on, and an archived
        user, still count.
        """
        users = users.sudo().with_context(active_test=False)
        if not users:
            return Domain.FALSE
        pending = users.filtered(self.may_have_department)
        kundcenter_ids = self.kundcenter_member_ids()
        in_kundcenter = pending.filtered(lambda user: user.id in kundcenter_ids)
        kundcenter_categories = (
            self.env["maintenance.request.category"]
            .sudo()
            .with_context(active_test=False)
            .search([("kundcenter_orders", "=", True)])
        )
        stamped = Domain("ordering_department", "!=", False) & Domain(
            "ordering_department", "not in", sorted(self.placeholder_departments())
        )
        unstamped = Domain("ordering_department", "=", False) & Domain(
            "ordering_backfilled_at", "=", False
        )
        return (
            (self._ordered_by(users) & stamped)
            | (self._ordered_by(pending - in_kundcenter) & unstamped)
            | (
                self._ordered_by(in_kundcenter)
                & unstamped
                & Domain("maintenance_request_category_id", "in", kundcenter_categories.ids)
            )
        )

    @staticmethod
    def _ordered_by(users):
        """Requests whose owner, or creator when there is no owner, is one
        of ``users``."""
        if not users:
            return Domain.FALSE
        return Domain("owner_user_id", "in", users.ids) | (
            Domain("owner_user_id", "=", False) & Domain("create_uid", "in", users.ids)
        )

    def mimer_nu_department(self):
        """The department stamped on tenant (Mina sidor) requests."""
        value = (
            self.env["ir.config_parameter"]
            .sudo()
            .get_param(MIMER_NU_DEPARTMENT_PARAM, MIMER_NU_DEPARTMENT_DEFAULT)
        )
        return clean_department(value)

    def department_of(self, user):
        """``user``'s AD unit, or False."""
        if not user:
            return False
        # sudo: the orderer may be read from a contractor's or the RPC
        # integration user's env, which has no business reading res.users.
        return clean_department(user.sudo().ad_office_location)

    def resolve_ordering_department(self, request):
        """The department that ordered ``request``, or False."""
        if self.ordered_by_tenant(request):
            # create_uid is the technical integration user, whose own AD unit
            # (if any) says nothing about who ordered.
            return self.mimer_nu_department()
        if self.mediated_by_kundcenter(request):
            return KUNDCENTER_MEDIATED_DEPARTMENT
        return self.department_of(request.owner_user_id or request.create_uid)

    # ------------------------------------------------------------------
    # create()
    # ------------------------------------------------------------------
    def populate(self, request):
        """Stamp the ordering department on ``request``. Returns True when written.

        A request that already carries a department is left alone, so a
        caller that stamped the field itself (core over XML-RPC, later
        MIM-1971) wins over the derivation — same contract as the district
        snapshot in ManagementAreaService.populate.

        An orderer without an AD value leaves the field empty *and unstamped*.
        The value on the user arrives late by design — it is written at the
        person's first SSO login after the Keycloak mapper went live — and a
        department is a stable fact, not a membership that may since have
        changed. So the backfill is allowed to come back for the request once
        the value is there; it stamps ordering_backfilled_at itself when it
        gives up (backfill_batch).
        """
        request.ensure_one()
        if request.ordering_department:
            return False
        department = self.resolve_ordering_department(request)
        if not department:
            return False
        # sudo: creators over RPC (mimer.nu) and contractors must not be
        # blocked by record rules when the stamp is written.
        request.sudo().write({"ordering_department": department})
        return True

    # ------------------------------------------------------------------
    # Passing a request on to another resource group
    # ------------------------------------------------------------------
    def passes_on(self):
        """Whether moving a request to another resource group makes the
        current user its orderer.

        Not the superuser: crons run as it, and the Återsänd handback writes
        the team under sudo(). Not external contractors, and not members of
        Kundcenter, who distribute requests without ordering them. Not
        someone in no resource group: Återsänd hands a request back to its
        orderer's Huvudgrupp or lowest-id resource group, so theirs would
        land at Kundcenter instead of where it came from.
        """
        return self._passes_on(MaintenanceStageManager(self.env).kundcenter_team())

    def _passes_on(self, kundcenter):
        user = self.env.user
        if self.env.is_superuser() or not user._is_internal():
            return False
        if ExternalContractorService(self.env).is_external_contractor():
            return False
        if kundcenter and user in kundcenter.member_ids:
            return False
        return bool(MaintenanceStageManager(self.env).resolve_orderer_team(user))

    def pass_on(self, requests):
        """Make the current user the orderer of ``requests`` that have no real
        orderer (has_real_orderer), which they have just moved to another
        resource group.

        Left alone: archived (cancelled) and closed requests, a request sent
        to Kundcenter, and a request moved into a group the user is a member
        of. Those are not passed on: Kundcenter only distributes, and taking
        a request into your own group is not ordering it from someone else.
        Also left alone: a request with a real orderer. Who ordered it stays
        its orderer, also when their department is still waiting for the
        backfill, and also when they are in no resource group: Återsänd then
        hands it to Kundcenter (resolve_return_team), not to the group that
        passed it on. A user who took a request over is no real orderer: the
        next user who passes it on takes it over in turn.

        The department becomes the user's AD unit. Without one it is left
        empty, and unstamped, for the backfill to fill in once the user's unit
        arrives at their next SSO login. Each change is logged on the request.
        """
        if not requests:
            return
        kundcenter = MaintenanceStageManager(self.env).kundcenter_team()
        if not self._passes_on(kundcenter):
            return
        placeholders = self.placeholder_departments()
        user = self.env.user
        department = self.department_of(user)
        changed = requests.filtered(
            lambda request: not request.archive
            and not request.stage_id.done
            and request.maintenance_team_id
            and request.maintenance_team_id != kundcenter
            and user not in request.maintenance_team_id.sudo().member_ids
            and not self.has_real_orderer(request, placeholders)
            and (
                request.owner_user_id != user
                or request.ordering_department != department
            )
        )
        if not changed:
            return
        before = {
            request.id: (request.owner_user_id, request.ordering_department)
            for request in changed
        }
        vals = {
            "owner_user_id": user.id,
            "ordering_department": department,
            "ordering_backfilled_at": False,
        }
        # sudo: the orderer is set by the server, not through the user's own
        # access to the field. No change note: the log line below is it.
        changed.sudo().with_context(skip_change_tracking=True).write(vals)

        tracker = FieldChangeTracker(self.env)
        bodies = {}
        for request in changed:
            line = tracker.format_orderer_change(
                *before[request.id], request.owner_user_id, request.ordering_department
            )
            if line:
                bodies[request.id] = Markup("<div>%s</div>") % line
        if bodies:
            changed.browse(list(bodies))._message_log_batch(bodies=bodies)

    # ------------------------------------------------------------------
    # Backfill (cron) — ordering fields only, never team/resource/stage
    # ------------------------------------------------------------------
    def backfill_batch(self, limit=5000):
        """Stamp up to ``limit`` requests that have no ordering department.

        Two populations share the domain: requests created before the field
        existed, and requests whose orderer had no AD value at create time.
        Both get the orderer's department *as it is today* — the best that can
        be reconstructed after the fact. ``ordering_backfilled_at`` marks it as
        exactly that, so guessed rows stay distinguishable from the ones
        stamped at create.

        Pure DB work, no HTTP, hence the large batch.

        The department reaches res.users only through the Keycloak login hook,
        at each person's next SSO login after the mapper went live (no seed
        import: password users are contractors, who never order). So an
        orderer without a value today is one of two things, and the two are
        treated differently:

        * an active user with an OAuth link — they simply have not logged in
          yet. The request is left alone, unstamped, and the next run tries
          again. Giving up here would strand every legacy request in the
          weeks after release, and reopening them afterwards is a manual SQL
          job nobody should have to remember.
        * anyone else — archived (left the company), or never linked to
          Keycloak (service accounts, contractors). A value will never come.
          The request is stamped with the timestamp alone and keeps an empty
          department: the truthful answer, and what keeps the domain
          self-consuming so those rows do not come back every hour forever.
          Same pattern as ManagementAreaService.backfill_batch stamping
          unresolvable requests.

        Pending rows still match the domain, so they occupy the batch window
        until their orderer logs in. That converges on its own; it is why the
        cron can ship inactive and be switched on as soon as the mapper is
        live, in any order.
        """
        Request = self.env["maintenance.request"].sudo()
        records = Request.search(
            [
                ("ordering_department", "=", False),
                ("ordering_backfilled_at", "=", False),
            ],
            order="id desc",
            limit=limit,
        )
        if not records:
            return 0

        mimer_nu = self.mimer_nu_department()
        user_departments, pending_user_ids = self._user_department_maps()
        now = fields.Datetime.now()
        groups = {}  # department (or False when given up) -> request ids
        pending = 0
        for record in records:
            # Same order as resolve_ordering_department, with the users'
            # departments read once for the batch.
            if self.ordered_by_tenant(record):
                department = mimer_nu
            elif self.mediated_by_kundcenter(record):
                department = KUNDCENTER_MEDIATED_DEPARTMENT
            else:
                orderer = record.owner_user_id or record.create_uid
                department = user_departments.get(orderer.id) if orderer else False
                if not department and orderer and orderer.id in pending_user_ids:
                    pending += 1
                    continue
            groups.setdefault(department or False, []).append(record.id)

        resolved = 0
        for department, ids in groups.items():
            vals = {"ordering_backfilled_at": now}
            if department:
                vals["ordering_department"] = department
                resolved += len(ids)
            Request.browse(ids).write(vals)

        _logger.info(
            "Ordering-department backfill: %s requests processed, %s resolved, "
            "%s left for a later run (orderer has not logged in yet)",
            len(records),
            resolved,
            pending,
        )
        return len(records)

    def _user_department_maps(self):
        """(user id -> department, ids of users whose value may still come).

        One query for the batch instead of one read per request.
        active_test=False: the creators of old requests may well have left
        the company since, and their department is still the truthful answer
        for what they ordered back then. Those archived users are never
        "pending", nor is anyone without an OAuth link — nothing will ever
        write a department for them.
        """
        rows = (
            self.env["res.users"]
            .sudo()
            .with_context(active_test=False)
            .search_read(
                [("share", "=", False)],
                ["ad_office_location", "active", "oauth_uid"],
            )
        )
        mapping = {}
        pending = set()
        for row in rows:
            department = clean_department(row["ad_office_location"])
            # A whitespace-only value is "no department", same as on the
            # create path.
            if department:
                mapping[row["id"]] = department
            elif self.department_may_arrive(row["active"], row["oauth_uid"]):
                pending.add(row["id"])
        return mapping, pending
