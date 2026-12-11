"""The overview's numbers: a box per district and one per kvartersvärdsområde.

A district box counts what is in the district: Väntar på handläggning at the
district's own team (QUEUE_BUCKETS "waiting"), and on cost_center_code at any
team Aktiva (DISTRICT_ACTIVE, i.e. is_active_status), Ny kundinfo
(QUEUE_BUCKETS "new_info") and Förfallna (CONDITION_BUCKETS "overdue", i.e.
is_overdue).

The user's districts are SearchFieldsMixin._my_district_codes, the same as
"I mitt distrikt"; one box per code.

An area box counts the area's kvartersvärd as a person, in two parts.

Att göra (STEWARD_BUCKETS): Aktiva is what they are Resurs on in any active
stage (is_active_status, Väntar på handläggning and Återsänd included), plus
what they ordered that is Återsänd, each request counted once. Ny kundinfo is
any open request they are Resurs on, or ordered and got back (Återsänd), with
something new from the customer. Förfallna is Aktiva that is is_overdue.

Beställningar is what they ordered that sits with someone else: the Resurs is
empty or not one of the steward's users, and the stage is not Återsänd. Aktiva
is ORDERED_BUCKETS "active" (not Utförd or Avslutad), Ny kundinfo any open one
with something new from the customer, Meddelande från leverantör and Förfallna
the CONDITION_BUCKETS of the same names. Utförda is wider: everything they
ordered that is Utförd, also when they are the Resurs.

A steward with several areas is split on kvv_area_code: a request goes to the
area whose code it carries, and to the steward's first area by code when it
carries none of theirs. The counts here and the search-only fields
steward_assigned_area_id / steward_ordered_area_id /
steward_ordered_elsewhere_area_id behind the lists share that split
(_area_for_code).

Counts run in the caller's env, so they only count what the user may read;
sudo is used for users, the kvv-area master and team membership.
"""
from collections import defaultdict

from odoo.fields import Domain

from ..request_buckets import (
    CONDITION_BUCKETS,
    DISTRICT_ACTIVE,
    DISTRICT_LIST_BUCKETS,
    NEW_INFO_FLAGS,
    ORDERED_BUCKETS,
    OVERDUE_BUCKET,
    QUEUE_BUCKETS,
    STEWARD_BUCKETS,
    STEWARD_LIST_BUCKETS,
    SUPPLIER_MESSAGE_BUCKET,
)
from .management_area_service import ManagementAreaService

DISTRICT_COUNT_KEYS = ("waiting", *DISTRICT_LIST_BUCKETS)
STEWARD_ROLE_FIELDS = {
    "assigned": "user_id",
    "ordered": "owner_user_id",
    "ordered_elsewhere": "owner_user_id",
}


def _area_for_code(steward_areas, code):
    """The area of ``steward_areas`` (one steward's, ordered by code) that a
    request with kvv_area_code ``code`` belongs to."""
    for area in steward_areas:
        if code and area.code == code:
            return area
    return steward_areas[:1]


class AreaOverviewService:
    """District and kvv-area numbers of the overview."""

    def __init__(self, env):
        self.env = env

    # ------------------------------------------------------------------
    # Stewards
    # ------------------------------------------------------------------
    def _areas_of_stewards(self, keycloak_ids):
        """{keycloak id: that steward's kvv areas, ordered by code}."""
        keycloak_ids = sorted({kid for kid in keycloak_ids if kid})
        Area = self.env["maintenance.kvv.area"].sudo()
        if not keycloak_ids:
            return {}
        areas = Area.search(
            [("responsible_keycloak_id", "in", keycloak_ids)], order="code, id"
        )
        result = defaultdict(Area.browse)
        for area in areas:
            result[area.responsible_keycloak_id] |= area
        return result

    def steward_domain(self, area, role):
        """Requests of ``area``'s steward in ``role`` ("assigned" = Resurs,
        "ordered" = Beställare, "ordered_elsewhere" = Beställare of a request
        that is not Återsänd and whose Resurs is empty or someone else), split
        between the steward's areas on kvv_area_code. No steward, or no active
        Odoo user, matches nothing."""
        field = STEWARD_ROLE_FIELDS[role]
        area = area.sudo()
        keycloak_id = area.responsible_keycloak_id
        if not keycloak_id:
            return Domain(False)
        users = ManagementAreaService(self.env).steward_users([keycloak_id]).get(
            keycloak_id
        )
        if not users:
            return Domain(False)
        domain = Domain(field, "in", users.ids)
        if role == "ordered_elsewhere":
            returned = self.env["maintenance.team"]._bucket_domain(
                STEWARD_BUCKETS, "returned"
            )
            domain &= (
                Domain("user_id", "=", False) | Domain("user_id", "not in", users.ids)
            ) & ~returned
        steward_areas = self._areas_of_stewards([keycloak_id])[keycloak_id]
        if len(steward_areas) <= 1:
            return domain
        if area == _area_for_code(steward_areas, False):
            other_codes = [a.code for a in steward_areas if a != area and a.code]
            return domain & (
                Domain("kvv_area_code", "=", False)
                | Domain("kvv_area_code", "not in", other_codes)
            )
        return domain & Domain("kvv_area_code", "=", area.code)

    # ------------------------------------------------------------------
    # Which districts and areas
    # ------------------------------------------------------------------
    def _my_areas(self):
        return self.env["maintenance.request"]._my_kvv_areas()

    def my_district_teams(self):
        """One team per district of the user (_my_district_codes): when
        several teams share a code, the active one with the lowest id, else
        the archived one with the lowest id. sudo."""
        codes = self.env["maintenance.request"]._my_district_codes()
        if not codes:
            return self.env["maintenance.team"].sudo().browse()
        teams = (
            self.env["maintenance.team"]
            .sudo()
            .with_context(active_test=False)
            .search([("cost_center_code", "in", codes)], order="active desc, id")
        )
        by_code = {}
        for team in teams:
            by_code.setdefault(team.cost_center_code, team)
        return teams.browse([by_code[code].id for code in sorted(by_code)])

    # ------------------------------------------------------------------
    # Counts
    # ------------------------------------------------------------------
    def district_counts(self, teams):
        """{team id: {"waiting", "active", "new_info", "overdue": int}}."""
        result = {team.id: dict.fromkeys(DISTRICT_COUNT_KEYS, 0) for team in teams}
        if not teams:
            return result
        Team = self.env["maintenance.team"]
        team_ids = teams.ids
        codes = sorted({team.cost_center_code for team in teams} - {False})
        in_codes = Domain("cost_center_code", "in", codes)
        buckets = {
            "waiting": QUEUE_BUCKETS["waiting"],
            "new_info": QUEUE_BUCKETS["new_info"],
        }
        counts = Team._count_requests_by_bucket(
            Domain("maintenance_team_id", "in", team_ids) | in_codes,
            ["maintenance_team_id", "cost_center_code"],
            buckets,
        )
        active = Team._count_requests_matching(
            in_codes, ["cost_center_code"], DISTRICT_ACTIVE
        )
        overdue = Team._count_requests_matching(
            in_codes, ["cost_center_code"], CONDITION_BUCKETS[OVERDUE_BUCKET]
        )
        for team in teams:
            team_counts = result[team.id]
            for (at_team_id, code), bucket_counts in counts.items():
                if at_team_id == team.id:
                    team_counts["waiting"] += bucket_counts["waiting"]
                if code and code == team.cost_center_code:
                    team_counts["new_info"] += bucket_counts["new_info"]
            team_counts["active"] = active.get((team.cost_center_code,), 0)
            team_counts["overdue"] = overdue.get((team.cost_center_code,), 0)
        return result

    def steward_counts(self, areas):
        """{area id: {each of STEWARD_LIST_BUCKETS: int}}."""
        result = {area.id: dict.fromkeys(STEWARD_LIST_BUCKETS, 0) for area in areas}
        keycloak_ids = {area.sudo().responsible_keycloak_id for area in areas}
        users_by_steward = ManagementAreaService(self.env).steward_users(keycloak_ids)
        if not users_by_steward:
            return result
        areas_by_steward = self._areas_of_stewards(users_by_steward)
        steward_of_user = {
            user.id: keycloak_id
            for keycloak_id, users in users_by_steward.items()
            for user in users
        }
        user_ids = sorted(steward_of_user)
        domain = (
            Domain("user_id", "in", user_ids) | Domain("owner_user_id", "in", user_ids)
        ) & Domain("archive", "=", False)
        # "performed" and "new_info" are the same stages in both dicts.
        stage_ids = self.env["maintenance.team"]._bucket_stage_ids(
            {**STEWARD_BUCKETS, **ORDERED_BUCKETS}
        )
        Request = self.env["maintenance.request"]
        groupby = ["user_id", "owner_user_id", "kvv_area_code", "stage_id"]
        rows = Request._read_group(domain, [*groupby, *NEW_INFO_FLAGS], ["__count"])
        overdue_rows = Request._read_group(
            domain & CONDITION_BUCKETS[OVERDUE_BUCKET], groupby, ["__count"]
        )
        supplier_message_rows = Request._read_group(
            domain & CONDITION_BUCKETS[SUPPLIER_MESSAGE_BUCKET], groupby, ["__count"]
        )

        def roles(user, owner, code):
            """{role: id of the area the request counts for in that role}."""
            found = {}
            for role, person in (("assigned", user), ("ordered", owner)):
                keycloak_id = steward_of_user.get(person.id)
                if keycloak_id:
                    found[role] = _area_for_code(
                        areas_by_steward[keycloak_id], code
                    ).id
            return found

        def active_areas(found, stage_id):
            """Areas whose Aktiva holds the request, each once."""
            hit = set()
            if "assigned" in found and stage_id in stage_ids["assigned"]:
                hit.add(found["assigned"])
            if "ordered" in found and stage_id in stage_ids["returned"]:
                hit.add(found["ordered"])
            return hit

        def elsewhere_area(found, user, owner, stage_id):
            """The area whose Beställningar holds the request, or None."""
            if "ordered" not in found or stage_id in stage_ids["returned"]:
                return None
            if steward_of_user.get(user.id) == steward_of_user[owner.id]:
                return None
            return found["ordered"]

        def add(area_id, bucket, count):
            if area_id in result:
                result[area_id][bucket] += count

        size = len(groupby)
        for row in rows:
            user, owner, code, stage = row[:size]
            flags, count = row[size:-1], row[-1]
            found = roles(user, owner, code)
            ordered_area_id = elsewhere_area(found, user, owner, stage.id)
            for area_id in active_areas(found, stage.id):
                add(area_id, "active", count)
            if stage.id in stage_ids["active"]:
                add(ordered_area_id, "ordered_active", count)
            if stage.id in stage_ids["performed"]:
                add(found.get("ordered"), "performed", count)
            if any(flags) and stage.id in stage_ids["new_info"]:
                new_info_areas = {found.get("assigned")}
                if stage.id in stage_ids["returned"]:
                    new_info_areas.add(found.get("ordered"))
                for area_id in new_info_areas:
                    add(area_id, "new_info", count)
                add(ordered_area_id, "ordered_new_info", count)
        for user, owner, code, stage, count in overdue_rows:
            found = roles(user, owner, code)
            for area_id in active_areas(found, stage.id):
                add(area_id, "overdue", count)
            ordered_area_id = elsewhere_area(found, user, owner, stage.id)
            add(ordered_area_id, "ordered_overdue", count)
        for user, owner, code, stage, count in supplier_message_rows:
            found = roles(user, owner, code)
            ordered_area_id = elsewhere_area(found, user, owner, stage.id)
            add(ordered_area_id, "ordered_supplier_message", count)
        return result

    # ------------------------------------------------------------------
    # The overview
    # ------------------------------------------------------------------
    def overview(self):
        """[{"team_id", "name", "cost_center_code", "counts", "areas": [...]}]
        for every district of the user; areas are every kvv area with the
        district's code, the user's own first, then by code."""
        teams = self.my_district_teams()
        if not teams:
            return []
        codes = sorted({team.cost_center_code for team in teams})
        areas = (
            self.env["maintenance.kvv.area"]
            .sudo()
            .search([("cost_center_code", "in", codes)], order="code, id")
        )
        my_area_ids = set(self._my_areas().ids)
        district_counts = self.district_counts(teams)
        steward_counts = self.steward_counts(areas)
        areas_by_code = defaultdict(list)
        for area in areas.sorted(lambda a: (a.id not in my_area_ids, a.code, a.id)):
            areas_by_code[area.cost_center_code].append(
                {
                    "id": area.id,
                    "code": area.code,
                    "name": area.name,
                    "responsible_name": area.responsible_name,
                    "is_mine": area.id in my_area_ids,
                    "counts": steward_counts[area.id],
                }
            )
        return [
            {
                "team_id": team.id,
                "name": team.name,
                "cost_center_code": team.cost_center_code,
                "counts": district_counts[team.id],
                "areas": [
                    dict(a, counts=dict(a["counts"]))
                    for a in areas_by_code[team.cost_center_code]
                ],
            }
            for team in teams
        ]
