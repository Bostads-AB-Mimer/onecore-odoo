"""The person view: a district box and one box per kvartersvärdsområde.

The district box counts what is in the district (Väntar på handläggning at the
district's own team, Aktiva, Ny kundinfo and Förfallna on cost_center_code at
any team). An area box counts the area's kvartersvärd as a person: what they
are Resurs on and the orders returned to them, and apart from that what they
ordered that sits with someone else. Covered here: the search-only fields
behind both boxes, the numbers maintenance.kvv.area's get_overview serves, and
the list behind every number.
"""
from datetime import timedelta

from odoo import fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase
from odoo.tools.safe_eval import safe_eval

from ..utils.test_utils import (
    create_external_contractor_user,
    create_internal_user,
    create_maintenance_request,
    create_maintenance_team,
    create_test_user,
)
from .test_maintenance_team import CARD_ACTIONS

# Codes no seeded team or synced area carries, so only this test's data counts.
DISTRICT = "69140"
OTHER_DISTRICT = "69120"
STEWARD_SUB = "keycloak-sub-steward"
STEWARD_NAME = "Kim Testsson"

DISTRICT_BUCKETS = ("active", "new_info", "overdue")
STEWARD_BUCKETS = (
    "active",
    "new_info",
    "overdue",
    "ordered_active",
    "performed",
    "ordered_new_info",
    "ordered_supplier_message",
    "ordered_overdue",
)
ID_SEARCH_FIELDS = (
    "steward_assigned_area_id",
    "steward_ordered_area_id",
    "steward_ordered_elsewhere_area_id",
    "in_district_of_team_id",
    "ordered_by_team_id",
)
NEW_ACTIONS = (
    *(f"action_district_{bucket}" for bucket in DISTRICT_BUCKETS),
    *(f"action_steward_{bucket}" for bucket in STEWARD_BUCKETS),
)


class AreaOverviewFixture:
    """Two district teams and a contractor team, a steward S with one area in
    Distrikt Väst, another person X, a district member and kvv areas."""

    def setUp(self):
        super().setUp()
        self.today = fields.Date.context_today(self.env["maintenance.request"])
        self.yesterday = self.today - timedelta(days=1)

        self.vast = create_maintenance_team(
            self.env, name="Distrikt Väst (test)", cost_center_code=DISTRICT
        )
        self.ost = create_maintenance_team(
            self.env, name="Distrikt Öst (test)", cost_center_code=OTHER_DISTRICT
        )
        self.contractor_team = create_maintenance_team(
            self.env, name="Entreprenör (test)"
        )

        self.steward = create_internal_user(
            self.env, name=STEWARD_NAME, oauth_uid=STEWARD_SUB
        )
        self.other = create_internal_user(self.env)
        # Assigns resources and moves stages; a member of no team.
        self.viewer = create_internal_user(self.env)
        # Looks at the overview: a member of Distrikt Väst, steward of nothing.
        self.district_user = create_internal_user(self.env)
        self.vast.member_ids = [(4, self.district_user.id)]

        KvvArea = self.env["maintenance.kvv.area"].sudo()
        self.area_first = KvvArea.create(
            {
                "code": "69141",
                "name": "Väst 1",
                "cost_center_code": DISTRICT,
                "responsible_name": "Annan Kvartersvärd",
                "responsible_keycloak_id": "keycloak-sub-someone-else",
            }
        )
        self.area = KvvArea.create(
            {
                "code": "69142",
                "name": "Väst 2",
                "cost_center_code": DISTRICT,
                "responsible_name": STEWARD_NAME,
                "responsible_keycloak_id": STEWARD_SUB,
            }
        )
        self.area_vacant = KvvArea.create(
            {"code": "69143", "name": "Väst 3", "cost_center_code": DISTRICT}
        )
        self.area_ost = KvvArea.create(
            {
                "code": "69121",
                "name": "Öst 1",
                "cost_center_code": OTHER_DISTRICT,
                "responsible_name": "Öst Kvartersvärd",
                "responsible_keycloak_id": "keycloak-sub-ost",
            }
        )
        self.requests = self.env["maintenance.request"]

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _request(
        self,
        orderer,
        stage="stage_0",
        resource=None,
        team=None,
        cost_center_code=None,
        kvv_area_code=None,
        due=None,
        new_info=False,
        supplier_message=False,
    ):
        """A request ordered (created) by ``orderer``, with ``resource`` as
        Resurs, in the given stage. Due in a month unless ``due`` is given."""
        if "." not in stage:
            stage = f"maintenance.{stage}"
        vals = {"maintenance_team_id": (team or self.contractor_team).id}
        if cost_center_code:
            # Given on create, so the OneCore lookup is skipped.
            vals["cost_center_code"] = cost_center_code
        if kvv_area_code:
            vals["kvv_area_code"] = kvv_area_code
        created = create_maintenance_request(self.env(user=orderer), **vals)
        # Re-browsed: the recordset from create() carries creating_records.
        request = self.env["maintenance.request"].browse(created.id)
        if stage != "maintenance.stage_0":
            # Past Väntar a request needs a Resurs, and the assignment itself
            # moves it to Resurs tilldelad.
            request.with_user(self.viewer).write(
                {"user_id": (resource or self.viewer).id}
            )
            if stage != "maintenance.stage_1":
                request.with_user(self.viewer).write(
                    {"stage_id": self.env.ref(stage).id}
                )
        request.due_date = self.today + timedelta(days=30) if due is None else due
        if new_info:
            request.recently_added_tenant = True
        if supplier_message:
            request.sudo().write({"last_supplier_message_at": "2026-10-01 08:00:00"})
        self.requests |= request
        return request

    def _returned_with_resource(self, orderer, resource, due=None, kvv_area_code=None):
        """An Återsänd request ordered by ``orderer`` with ``resource`` as
        Resurs. The Resurs is set after the return, which clears it."""
        returned = "onecore_maintenance_extension.stage_atersand"
        request = self._request(
            orderer, returned, due=due, kvv_area_code=kvv_area_code
        )
        request.with_user(self.viewer).write({"user_id": resource.id})
        self.assertEqual(request.stage_id, self.env.ref(returned))
        self.assertEqual(request.user_id, resource)
        return request

    def _search(self, domain, user=None):
        """Search as ``user`` (the viewer), limited to this test's requests."""
        return (
            self.env["maintenance.request"]
            .with_user(user or self.viewer)
            .search(list(domain) + [("id", "in", self.requests.ids)])
        )

    def _overview(self, user):
        self.env.invalidate_all()
        return self.env["maintenance.kvv.area"].with_user(user).get_overview()

    def _district(self, overview, team):
        matches = [d for d in overview if d["team_id"] == team.id]
        self.assertEqual(len(matches), 1, overview)
        return matches[0]

    def _area_entry(self, overview, area):
        matches = [a for d in overview for a in d["areas"] if a["id"] == area.id]
        self.assertEqual(len(matches), 1, overview)
        return matches[0]

    def _district_counts(self, team, user=None):
        return self._district(self._overview(user or self.district_user), team)[
            "counts"
        ]

    def _steward_counts(self, area, user=None):
        return self._area_entry(self._overview(user or self.district_user), area)[
            "counts"
        ]

    def _expected(self, **numbers):
        """An area box's counts: ``numbers``, and 0 for every other one."""
        return {**dict.fromkeys(STEWARD_BUCKETS, 0), **numbers}

    def _mixed_requests(self):
        """District and steward requests across stages, flags and teams."""
        S, X = self.steward, self.other
        y = self.yesterday
        self._request(X, "stage_0", team=self.vast, cost_center_code=DISTRICT)
        self._request(X, "stage_0", team=self.ost, cost_center_code=DISTRICT, due=y)
        self._request(X, "stage_1", team=self.vast, cost_center_code=DISTRICT)
        self._request(X, "stage_3", team=self.ost, cost_center_code=DISTRICT, due=y)
        self._request(
            X, "stage_4", team=self.ost, cost_center_code=DISTRICT, new_info=True
        )
        self._request(
            X, "stage_5", team=self.vast, cost_center_code=DISTRICT, due=y, new_info=True
        )
        self._request(X, "stage_3", team=self.ost, cost_center_code=OTHER_DISTRICT)
        self._request(
            X, "stage_3", resource=S, cost_center_code=DISTRICT,
            kvv_area_code="69142", due=y, new_info=True,
        )
        self._request(X, "stage_1", resource=S, kvv_area_code="69141")
        self._request(S, "stage_3", resource=X, kvv_area_code="69142", new_info=True)
        self._request(S, "stage_5", resource=X, cost_center_code=DISTRICT)
        self._request(
            S, "onecore_maintenance_extension.stage_atersand", resource=X, due=y
        )
        self._request(S, "stage_3", resource=S, kvv_area_code="69142")
        self._request(X, "stage_3", resource=self.district_user, kvv_area_code="69141")
        # S's roles: ordered, overdue and with someone else is Förfallna under
        # Beställningar, not under Att göra; Resurs on an Utförd request is not
        # S's Utförda.
        self._request(S, "stage_3", resource=X, due=y)
        self._request(X, "stage_5", resource=S)
        self._request(S, "stage_3", resource=X, supplier_message=True)
        # Makulerade: overdue, flagged and Utförd, so every number would see
        # them without the archive filter.
        archived = self._request(
            S, "stage_3", resource=S, cost_center_code=DISTRICT, due=y, new_info=True
        )
        archived_performed = self._request(
            S, "stage_5", resource=X, cost_center_code=DISTRICT, kvv_area_code="69142"
        )
        (archived | archived_performed).sudo().write({"archive": True})
        self.env.invalidate_all()


@tagged("onecore")
class TestAreaOverviewSearch(AreaOverviewFixture, TransactionCase):
    """The search-only fields that resolve a district or a steward's requests."""

    # ------------------------------------------------------------------
    # steward_assigned_area_id / steward_ordered_area_id
    # ------------------------------------------------------------------
    def test_single_area_steward_finds_assigned_requests_in_any_area(self):
        in_other_area = self._request(
            self.other, "stage_3", resource=self.steward, kvv_area_code="69141"
        )
        self._request(self.other, "stage_3", resource=self.other, kvv_area_code="69142")

        self.assertEqual(
            self._search([("steward_assigned_area_id", "=", self.area.id)]),
            in_other_area,
        )

    def test_ordered_request_is_found_by_ordered_not_assigned(self):
        ordered = self._request(
            self.steward, "stage_3", resource=self.other, kvv_area_code="69142"
        )
        self.assertEqual(ordered.owner_user_id, self.steward)

        self.assertEqual(
            self._search([("steward_ordered_area_id", "=", self.area.id)]), ordered
        )
        self.assertFalse(
            self._search([("steward_assigned_area_id", "=", self.area.id)])
        )

    def test_steward_of_several_areas_splits_on_code(self):
        """Matched by kvv_area_code; the first area by code also gets codes
        that match none of the steward's areas, empty included."""
        self.area_first.responsible_keycloak_id = STEWARD_SUB
        in_second = self._request(
            self.other, "stage_3", resource=self.steward, kvv_area_code="69142"
        )
        in_first = self._request(
            self.other, "stage_3", resource=self.steward, kvv_area_code="69141"
        )
        no_code = self._request(self.other, "stage_3", resource=self.steward)
        unknown_code = self._request(
            self.other, "stage_3", resource=self.steward, kvv_area_code="69199"
        )

        self.assertEqual(
            self._search([("steward_assigned_area_id", "=", self.area.id)]),
            in_second,
        )
        self.assertEqual(
            self._search([("steward_assigned_area_id", "=", self.area_first.id)]),
            in_first | no_code | unknown_code,
        )
        self.assertEqual(
            self._search([("steward_assigned_area_id", "in", [self.area.id])]),
            in_second,
        )

    def test_area_without_steward_matches_nothing(self):
        self._request(self.other, "stage_3", resource=self.steward, kvv_area_code="69143")
        self._request(self.steward, "stage_3", resource=self.other, kvv_area_code="69143")
        for field in (
            "steward_assigned_area_id",
            "steward_ordered_area_id",
            "steward_ordered_elsewhere_area_id",
        ):
            with self.subTest(field=field):
                self.assertFalse(self._search([(field, "=", self.area_vacant.id)]))

    def test_steward_without_active_user_matches_nothing(self):
        gone = create_internal_user(self.env, oauth_uid="keycloak-sub-gone")
        area_gone = self.env["maintenance.kvv.area"].sudo().create(
            {
                "code": "69144",
                "cost_center_code": DISTRICT,
                "responsible_keycloak_id": "keycloak-sub-gone",
            }
        )
        area_unknown = self.env["maintenance.kvv.area"].sudo().create(
            {
                "code": "69145",
                "cost_center_code": DISTRICT,
                "responsible_keycloak_id": "keycloak-sub-never-logged-in",
            }
        )
        self._request(gone, "stage_3", resource=gone, kvv_area_code="69144")
        gone.active = False

        for area in area_gone | area_unknown:
            for field in (
                "steward_assigned_area_id",
                "steward_ordered_area_id",
                "steward_ordered_elsewhere_area_id",
            ):
                with self.subTest(area=area.code, field=field):
                    self.assertFalse(self._search([(field, "=", area.id)]))

    def test_every_active_user_of_the_steward_is_found(self):
        second_login = create_internal_user(self.env, oauth_uid=STEWARD_SUB)
        first = self._request(self.other, "stage_3", resource=self.steward)
        second = self._request(self.other, "stage_3", resource=second_login)

        self.assertEqual(
            self._search([("steward_assigned_area_id", "=", self.area.id)]),
            first | second,
        )

    # ------------------------------------------------------------------
    # steward_ordered_elsewhere_area_id
    # ------------------------------------------------------------------
    def _ordered_elsewhere(self, area=None, operator="="):
        return self._search(
            [("steward_ordered_elsewhere_area_id", operator, (area or self.area).id)]
        )

    def test_order_with_someone_else_as_resource_is_elsewhere(self):
        ordered = self._request(self.steward, "stage_3", resource=self.other)

        self.assertEqual(self._ordered_elsewhere(), ordered)

    def test_order_with_the_steward_as_resource_is_not_elsewhere(self):
        self._request(self.steward, "stage_3", resource=self.steward)

        self.assertFalse(self._ordered_elsewhere())

    def test_order_without_resource_is_elsewhere(self):
        ordered = self._request(self.steward, "stage_0", team=self.contractor_team)
        self.assertFalse(ordered.user_id)

        self.assertEqual(self._ordered_elsewhere(), ordered)

    def test_returned_order_is_not_elsewhere(self):
        returned = self._request(
            self.steward, "onecore_maintenance_extension.stage_atersand"
        )
        self.assertFalse(returned.user_id)
        self._returned_with_resource(self.steward, self.other)

        self.assertFalse(self._ordered_elsewhere())

    def test_performed_order_is_elsewhere(self):
        ordered = self._request(self.steward, "stage_5", resource=self.other)

        self.assertEqual(self._ordered_elsewhere(), ordered)

    def test_resource_on_someone_elses_order_is_not_elsewhere(self):
        self._request(self.other, "stage_3", resource=self.steward)

        self.assertFalse(self._ordered_elsewhere())

    def test_order_with_the_stewards_other_user_is_not_elsewhere(self):
        second_login = create_internal_user(self.env, oauth_uid=STEWARD_SUB)
        self._request(self.steward, "stage_3", resource=second_login)

        self.assertFalse(self._ordered_elsewhere())

    def test_orders_elsewhere_of_several_areas_split_on_code(self):
        self.area_first.responsible_keycloak_id = STEWARD_SUB
        in_second, in_first, no_code, unknown_code = [
            self._request(
                self.steward, "stage_3", resource=self.other, kvv_area_code=code
            )
            for code in ("69142", "69141", None, "69199")
        ]

        self.assertEqual(self._ordered_elsewhere(), in_second)
        self.assertEqual(
            self._ordered_elsewhere(self.area_first),
            in_first | no_code | unknown_code,
        )

    def test_not_ordered_elsewhere_is_the_complement(self):
        self._request(self.steward, "stage_3", resource=self.other)
        own = self._request(self.steward, "stage_3", resource=self.steward)
        not_ordered = self._request(self.other, "stage_3", resource=self.other)

        self.assertEqual(self._ordered_elsewhere(operator="!="), own | not_ordered)

    def test_order_without_beställare_is_found_for_its_creator(self):
        ordered = self._request(self.steward, "stage_3", resource=self.other)
        ordered.sudo().owner_user_id = False

        self.assertEqual(
            self._search([("steward_ordered_area_id", "=", self.area.id)]), ordered
        )
        self.assertEqual(self._ordered_elsewhere(), ordered)

    def test_stamped_request_handed_to_the_steward_by_hand_is_not_found(self):
        for department in ("Förmedlat av Kundcenter", "Mina sidor"):
            with self.subTest(department=department):
                request = self._request(self.other, "stage_3", resource=self.other)
                request.sudo().write(
                    {"owner_user_id": self.steward.id, "ordering_department": department}
                )
                self.assertFalse(
                    self._search([("steward_ordered_area_id", "=", self.area.id)])
                )
                self.assertFalse(self._ordered_elsewhere())
                request.sudo().archive = True

    def test_order_the_backfill_gave_up_on_is_not_found(self):
        ordered = self._request(self.steward, "stage_3", resource=self.other)
        ordered.sudo().write(
            {"ordering_department": False, "ordering_backfilled_at": "2026-01-01 00:00:00"}
        )

        self.assertFalse(self._search([("steward_ordered_area_id", "=", self.area.id)]))
        self.assertFalse(self._ordered_elsewhere())

    def test_order_taken_over_by_someone_else_is_not_found_for_its_creator(self):
        ordered = self._request(self.steward, "stage_3", resource=self.other)
        ordered.sudo().owner_user_id = self.other

        self.assertFalse(self._search([("steward_ordered_area_id", "=", self.area.id)]))
        self.assertFalse(self._ordered_elsewhere())

    def test_creator_as_resource_without_beställare_is_not_elsewhere(self):
        own = self._request(self.steward, "stage_3", resource=self.steward)
        own.sudo().owner_user_id = False

        self.assertFalse(self._ordered_elsewhere())

    # ------------------------------------------------------------------
    # in_district_of_team_id
    # ------------------------------------------------------------------
    def test_district_of_team_is_its_cost_center_at_any_team(self):
        at_vast = self._request(
            self.other, "stage_3", team=self.vast, cost_center_code=DISTRICT
        )
        at_ost = self._request(
            self.other, "stage_3", team=self.ost, cost_center_code=DISTRICT
        )
        self._request(
            self.other, "stage_3", team=self.vast, cost_center_code=OTHER_DISTRICT
        )
        self._request(self.other, "stage_3", team=self.vast)

        self.assertEqual(
            self._search([("in_district_of_team_id", "=", self.vast.id)]),
            at_vast | at_ost,
        )

    def test_district_of_an_archived_team(self):
        """District teams are archived in prod until kvartersvärdarna start."""
        at_ost = self._request(
            self.other, "stage_3", team=self.vast, cost_center_code=OTHER_DISTRICT
        )
        self._request(self.other, "stage_3", team=self.ost, cost_center_code=DISTRICT)
        self.ost.active = False

        self.assertEqual(
            self._search([("in_district_of_team_id", "=", self.ost.id)]), at_ost
        )

    def test_team_without_cost_center_matches_nothing(self):
        self._request(self.other, "stage_3", team=self.contractor_team)
        self._request(self.other, "stage_3", team=self.contractor_team, cost_center_code=DISTRICT)
        self.assertFalse(
            self._search([("in_district_of_team_id", "=", self.contractor_team.id)])
        )

    # ------------------------------------------------------------------
    # card_bucket steward:*
    # ------------------------------------------------------------------
    def test_steward_card_buckets_by_stage(self):
        by_stage = {
            stage: self._request(self.other, stage, resource=self.steward)
            for stage in (
                "stage_0",
                "stage_1",
                "stage_3",
                "stage_4",
                "stage_5",
                "stage_6",
                "onecore_maintenance_extension.stage_atersand",
            )
        }
        self.assertEqual(
            self._search([("card_bucket", "=", "steward:assigned")]),
            by_stage["stage_0"]
            | by_stage["stage_1"]
            | by_stage["stage_3"]
            | by_stage["stage_4"]
            | by_stage["onecore_maintenance_extension.stage_atersand"],
        )
        self.assertEqual(
            self._search([("card_bucket", "=", "steward:returned")]),
            by_stage["onecore_maintenance_extension.stage_atersand"],
        )
        self.assertEqual(
            self._search([("card_bucket", "=", "steward:performed")]),
            by_stage["stage_5"],
        )

    def test_steward_assigned_bucket_is_is_active_status(self):
        for stage in (
            "stage_0",
            "stage_1",
            "stage_3",
            "stage_4",
            "stage_5",
            "stage_6",
            "onecore_maintenance_extension.stage_atersand",
        ):
            self._request(self.other, stage, resource=self.steward)
        active = self._search([("is_active_status", "=", True)])
        self.assertEqual(len(active), 5)

        self.assertEqual(
            self._search([("card_bucket", "=", "steward:assigned")]), active
        )

    def test_steward_overdue_bucket_is_is_overdue(self):
        for stage in ("stage_0", "stage_3", "stage_5", "stage_6"):
            self._request(self.other, stage, resource=self.steward, due=self.yesterday)
        self._request(
            self.steward,
            "onecore_maintenance_extension.stage_atersand",
            resource=self.other,
            due=self.yesterday,
        )
        self._request(self.other, "stage_3", resource=self.steward, due=self.today)
        overdue = self._search([("is_overdue", "=", True)])
        self.assertEqual(len(overdue), 3)

        self.assertEqual(
            self._search([("card_bucket", "=", "steward:overdue")]), overdue
        )


    # ------------------------------------------------------------------
    # Search values
    # ------------------------------------------------------------------
    def _search_read(self, domain):
        return (
            self.env["maintenance.request"]
            .with_user(self.viewer)
            .search_read(domain, ["id"])
        )

    def _assert_search_value_refused(self, field, operator, value):
        with self.assertRaisesRegex(UserError, "^Ogiltigt sökvärde"):
            self._search_read([(field, operator, value)])

    def test_search_value_that_is_not_a_number_is_refused(self):
        for field in ID_SEARCH_FIELDS:
            with self.subTest(field=field):
                self._assert_search_value_refused(field, "=", "x")

    def test_id_search_takes_digit_strings_and_deleted_ids_only(self):
        """A digit string works as the int, the id of a deleted team matches
        nothing, and a list holding a non-number is refused."""
        assigned = self._request(self.other, "stage_3", resource=self.steward)
        own_requests = ("id", "in", self.requests.ids)
        for value in (self.area.id, str(self.area.id)):
            with self.subTest(value=value):
                rows = self._search_read(
                    [("steward_assigned_area_id", "=", value), own_requests]
                )
                self.assertEqual([row["id"] for row in rows], assigned.ids)

        team = create_maintenance_team(self.env)
        team_id = team.id
        team.unlink()
        self.env.flush_all()
        self.env.invalidate_all()
        self.assertEqual(
            self._search_read([("ordered_by_team_id", "=", team_id), own_requests]),
            [],
        )

        for field in ID_SEARCH_FIELDS:
            with self.subTest(field=field):
                self._assert_search_value_refused(field, "in", ["1", "x"])


@tagged("onecore")
class TestAreaOverviewCounts(AreaOverviewFixture, TransactionCase):
    """The numbers get_overview serves, counted in the user's own env."""

    # ------------------------------------------------------------------
    # District box
    # ------------------------------------------------------------------
    def test_district_active_counts_the_cost_center_at_any_team(self):
        """Aktiva is is_active_status: Väntar på handläggning and Återsänd
        count, at any team, as in Mitt distrikt with the Aktiva filter."""
        X = self.other
        kundcenter = self.env.ref("onecore_maintenance_extension.7")
        self._request(X, "stage_0", team=kundcenter, cost_center_code=DISTRICT)
        returned = self._request(
            self.district_user,
            "onecore_maintenance_extension.stage_atersand",
            team=self.vast,
            cost_center_code=DISTRICT,
        )
        self.assertEqual(returned.maintenance_team_id, self.vast)
        self._request(X, "stage_1", team=self.vast, cost_center_code=DISTRICT)
        self._request(X, "stage_3", team=self.ost, cost_center_code=DISTRICT)
        self._request(X, "stage_4", team=self.contractor_team, cost_center_code=DISTRICT)
        self._request(X, "stage_5", team=self.vast, cost_center_code=DISTRICT)
        self._request(X, "stage_6", team=self.vast, cost_center_code=DISTRICT)
        archived = self._request(X, "stage_3", team=self.vast, cost_center_code=DISTRICT)
        archived.sudo().write({"archive": True})
        self._request(X, "stage_3", team=self.vast, cost_center_code=OTHER_DISTRICT)

        self.assertEqual(
            self._district_counts(self.vast),
            {"waiting": 0, "active": 5, "new_info": 0, "overdue": 0},
        )

    def test_district_new_info_counts_open_flagged_requests(self):
        X = self.other
        self._request(X, "stage_3", team=self.ost, cost_center_code=DISTRICT, new_info=True)
        self._request(X, "stage_5", team=self.vast, cost_center_code=DISTRICT, new_info=True)
        messaged = self._request(X, "stage_1", team=self.vast, cost_center_code=DISTRICT)
        messaged.last_customer_message_at = "2026-09-30 08:00:00"
        self._request(X, "stage_6", team=self.vast, cost_center_code=DISTRICT, new_info=True)
        self._request(X, "stage_3", team=self.vast, cost_center_code=DISTRICT)
        self.env.invalidate_all()
        self.assertTrue(messaged.customer_message_unread)

        self.assertEqual(
            self._district_counts(self.vast),
            {"waiting": 0, "active": 3, "new_info": 3, "overdue": 0},
        )

    def test_district_overdue(self):
        X, y = self.other, self.yesterday
        self._request(X, "stage_3", team=self.vast, cost_center_code=DISTRICT, due=y)
        self._request(X, "stage_5", team=self.vast, cost_center_code=DISTRICT, due=y)
        self._request(X, "stage_0", team=self.ost, cost_center_code=DISTRICT, due=y)
        self._request(
            X, "stage_3", team=self.vast, cost_center_code=DISTRICT, due=self.today
        )

        self.assertEqual(
            self._district_counts(self.vast),
            {"waiting": 0, "active": 3, "new_info": 0, "overdue": 2},
        )

    def test_district_waiting_is_the_district_teams_own_queue(self):
        self._request(self.other, "stage_0", team=self.vast, cost_center_code=DISTRICT)
        self._request(self.other, "stage_0", team=self.ost, cost_center_code=DISTRICT)

        self.assertEqual(
            self._district_counts(self.vast),
            {"waiting": 1, "active": 2, "new_info": 0, "overdue": 0},
        )

    # ------------------------------------------------------------------
    # Area box: the steward as a person
    # ------------------------------------------------------------------
    def test_steward_active(self):
        S, X = self.steward, self.other
        self._request(X, "stage_3", resource=S)
        self._request(S, "onecore_maintenance_extension.stage_atersand", resource=X)
        self._request(S, "stage_3", resource=X)
        both = self._request(S, "stage_3", resource=S)
        self.assertEqual((both.user_id, both.owner_user_id), (S, S))

        self.assertEqual(
            self._steward_counts(self.area),
            self._expected(active=3, ordered_active=1),
        )

    def test_steward_performed_is_what_they_ordered(self):
        S, X = self.steward, self.other
        self._request(S, "stage_5", resource=X)
        self._request(X, "stage_5", resource=S)

        self.assertEqual(
            self._steward_counts(self.area),
            self._expected(performed=1),
        )

    def test_steward_new_info_counts_each_request_once(self):
        S, X = self.steward, self.other
        self._request(X, "stage_3", resource=S, new_info=True)
        self._request(S, "stage_3", resource=X, new_info=True)
        self._request(S, "stage_1", resource=S, new_info=True)
        self._request(S, "stage_6", resource=S, new_info=True)
        self._request(X, "stage_3", resource=S)

        self.assertEqual(
            self._steward_counts(self.area),
            self._expected(
                active=3, new_info=2, ordered_active=1, ordered_new_info=1
            ),
        )

    def test_steward_overdue_is_overdue_aktiva(self):
        S, X, y = self.steward, self.other, self.yesterday
        self._request(X, "stage_3", resource=S, due=y)
        self._request(S, "onecore_maintenance_extension.stage_atersand", resource=X, due=y)
        self._request(S, "stage_5", resource=X, due=y)
        self._request(S, "stage_3", resource=X, due=y)

        self.assertEqual(
            self._steward_counts(self.area),
            self._expected(
                active=2,
                overdue=2,
                performed=1,
                ordered_active=1,
                ordered_overdue=1,
            ),
        )

    def test_returned_with_the_steward_as_resource_is_active_and_overdue(self):
        self._returned_with_resource(self.other, self.steward, due=self.yesterday)

        self.assertEqual(
            self._steward_counts(self.area),
            self._expected(active=1, overdue=1),
        )

    def test_returned_as_resource_and_orderer_counts_once(self):
        self._returned_with_resource(self.steward, self.steward)
        self._returned_with_resource(self.other, self.steward)

        self.assertEqual(self._steward_counts(self.area)["active"], 2)

    def test_steward_counts_leave_out_archived(self):
        archived = self._request(self.other, "stage_3", resource=self.steward)
        archived.sudo().write({"archive": True})

        self.assertEqual(
            self._steward_counts(self.area),
            self._expected(),
        )

    # ------------------------------------------------------------------
    # Area box: Beställningar
    # ------------------------------------------------------------------
    def test_order_with_the_steward_as_resource_counts_once(self):
        self._request(self.steward, "stage_3", resource=self.steward)

        self.assertEqual(self._steward_counts(self.area), self._expected(active=1))

    def test_unassigned_order_at_kundcenter_is_an_active_order(self):
        kundcenter = self.env.ref("onecore_maintenance_extension.7")
        ordered = self._request(self.steward, "stage_0", team=kundcenter)
        self.assertFalse(ordered.user_id)

        self.assertEqual(
            self._steward_counts(self.area), self._expected(ordered_active=1)
        )

    def test_order_with_a_contractor_is_an_active_order(self):
        contractor = create_external_contractor_user(self.env)
        self.contractor_team.member_ids = [(4, contractor.id)]
        self._request(self.steward, "stage_3", resource=contractor)

        self.assertEqual(
            self._steward_counts(self.area), self._expected(ordered_active=1)
        )

    def test_returned_order_with_another_resource_stays_in_active(self):
        self._returned_with_resource(self.steward, self.other)

        self.assertEqual(self._steward_counts(self.area), self._expected(active=1))

    def test_overdue_order_counts_as_overdue_order_only(self):
        self._request(self.steward, "stage_4", resource=self.other, due=self.yesterday)

        self.assertEqual(
            self._steward_counts(self.area),
            self._expected(ordered_active=1, ordered_overdue=1),
        )

    def test_performed_order_past_due_is_not_an_overdue_order(self):
        self._request(self.steward, "stage_5", resource=self.other, due=self.yesterday)

        self.assertEqual(self._steward_counts(self.area), self._expected(performed=1))

    def test_active_order_with_a_supplier_message(self):
        self._request(
            self.steward, "stage_3", resource=self.other, supplier_message=True
        )

        self.assertEqual(
            self._steward_counts(self.area),
            self._expected(ordered_active=1, ordered_supplier_message=1),
        )

    def test_performed_order_with_a_supplier_message(self):
        self._request(
            self.steward, "stage_5", resource=self.other, supplier_message=True
        )

        self.assertEqual(
            self._steward_counts(self.area),
            self._expected(performed=1, ordered_supplier_message=1),
        )

    def test_closed_order_with_a_supplier_message_is_not_counted(self):
        self._request(
            self.steward, "stage_6", resource=self.other, supplier_message=True
        )

        self.assertEqual(self._steward_counts(self.area), self._expected())

    def test_supplier_message_on_own_resource_is_not_an_order_number(self):
        self._request(
            self.steward, "stage_3", resource=self.steward, supplier_message=True
        )

        self.assertEqual(self._steward_counts(self.area), self._expected(active=1))

    def test_order_with_another_steward_counts_in_both_boxes(self):
        colleague = create_internal_user(
            self.env, oauth_uid="keycloak-sub-someone-else"
        )
        self._request(self.steward, "stage_3", resource=colleague)

        overview = self._overview(self.district_user)

        self.assertEqual(
            self._area_entry(overview, self.area)["counts"],
            self._expected(ordered_active=1),
        )
        self.assertEqual(
            self._area_entry(overview, self.area_first)["counts"],
            self._expected(active=1),
        )

    # ------------------------------------------------------------------
    # Which districts and areas
    # ------------------------------------------------------------------
    def test_district_member_and_steward_sees_every_area_own_first(self):
        self.vast.member_ids = [(4, self.steward.id)]

        overview = self._overview(self.steward)

        self.assertEqual(len(overview), 1, overview)
        district = overview[0]
        self.assertEqual(
            (district["team_id"], district["name"], district["cost_center_code"]),
            (self.vast.id, "Distrikt Väst (test)", DISTRICT),
        )
        self.assertEqual(
            [
                (a["id"], a["code"], a["responsible_name"], a["is_mine"])
                for a in district["areas"]
            ],
            [
                (self.area.id, "69142", STEWARD_NAME, True),
                (self.area_first.id, "69141", "Annan Kvartersvärd", False),
                (self.area_vacant.id, "69143", False, False),
            ],
        )

    def test_area_payload_has_no_area_name(self):
        self.assertEqual(self.area.name, "Väst 2")

        overview = self._overview(self.steward)

        areas = [a for district in overview for a in district["areas"]]
        self.assertEqual([a["code"] for a in areas if "name" in a], [])
        entry = self._area_entry(overview, self.area)
        self.assertEqual(
            (entry["code"], entry["responsible_name"]), ("69142", STEWARD_NAME)
        )

    def test_steward_in_no_district_team_sees_their_areas_district(self):
        """Also when the district team is archived; and "I mitt distrikt"
        finds the same district."""
        ost_steward = create_internal_user(self.env, oauth_uid="keycloak-sub-ost")
        in_ost = self._request(
            self.other, "stage_3", team=self.vast, cost_center_code=OTHER_DISTRICT
        )
        self._request(self.other, "stage_3", team=self.ost, cost_center_code=DISTRICT)
        self.ost.active = False

        overview = self._overview(ost_steward)

        self.assertEqual([d["team_id"] for d in overview], [self.ost.id])
        self.assertEqual(
            [(a["code"], a["is_mine"]) for a in overview[0]["areas"]],
            [("69121", True)],
        )
        self.assertEqual(
            self._search([("in_my_district", "=", True)], user=ost_steward), in_ost
        )

    def _cost_center(self, code, **vals):
        return self.env["maintenance.cost.center"].sudo().create(
            dict(code=code, name=f"Distrikt {code}", **vals)
        )

    def test_district_chef_in_no_team_sees_the_district_they_lead(self):
        self._cost_center(OTHER_DISTRICT, lead_keycloak_id="kc-test-chef-ost")
        chef = create_internal_user(self.env, oauth_uid="kc-test-chef-ost")
        in_ost = self._request(
            self.other, "stage_3", team=self.vast, cost_center_code=OTHER_DISTRICT
        )
        self._request(self.other, "stage_3", team=self.ost, cost_center_code=DISTRICT)

        overview = self._overview(chef)

        self.assertEqual([d["team_id"] for d in overview], [self.ost.id])
        self.assertEqual(
            [(a["code"], a["is_mine"]) for a in overview[0]["areas"]],
            [("69121", False)],
        )
        self.assertEqual(
            self._search([("in_my_district", "=", True)], user=chef), in_ost
        )

    def test_deputy_in_no_team_sees_the_district_they_deputise(self):
        self._cost_center(
            DISTRICT, lead_keycloak_id="kc-test-chef-vast",
            deputy_keycloak_id="kc-test-deputy-vast",
        )
        deputy = create_internal_user(self.env, oauth_uid="kc-test-deputy-vast")
        in_vast = self._request(
            self.other, "stage_3", team=self.ost, cost_center_code=DISTRICT
        )
        self._request(self.other, "stage_3", team=self.vast, cost_center_code=OTHER_DISTRICT)

        overview = self._overview(deputy)

        self.assertEqual([d["team_id"] for d in overview], [self.vast.id])
        self.assertEqual(
            [a["code"] for a in overview[0]["areas"]], ["69141", "69142", "69143"]
        )
        self.assertEqual(
            self._search([("in_my_district", "=", True)], user=deputy), in_vast
        )

    def test_active_team_wins_over_an_archived_one_with_the_same_code(self):
        """An archived team with a lower id and the same code does not take
        the box from the active team."""
        vast_extra = create_maintenance_team(
            self.env, name="Distrikt Väst extra (test)", cost_center_code=DISTRICT
        )
        vast_extra.member_ids = [(4, self.district_user.id)]
        self.vast.active = False
        self.assertLess(self.vast.id, vast_extra.id)

        overview = self._overview(self.district_user)

        self.assertEqual(
            [(d["team_id"], d["cost_center_code"]) for d in overview],
            [(vast_extra.id, DISTRICT)],
        )

    def test_two_teams_with_one_code_give_one_box(self):
        """One box per district code: the active team with the lowest id."""
        vast_extra = create_maintenance_team(
            self.env, name="Distrikt Väst extra (test)", cost_center_code=DISTRICT
        )
        vast_extra.member_ids = [(4, self.district_user.id)]
        self.assertLess(self.vast.id, vast_extra.id)

        overview = self._overview(self.district_user)

        self.assertEqual(
            [(d["team_id"], d["cost_center_code"]) for d in overview],
            [(self.vast.id, DISTRICT)],
        )

    def test_member_of_several_districts_gets_a_box_per_district(self):
        """Each box holds only its own district's areas; a team without a
        cost center gets no box."""
        member = create_internal_user(self.env)
        for team in self.vast | self.ost | self.contractor_team:
            team.member_ids = [(4, member.id)]

        overview = self._overview(member)

        self.assertEqual(
            [
                (d["team_id"], d["cost_center_code"], [a["code"] for a in d["areas"]])
                for d in overview
            ],
            [
                (self.ost.id, OTHER_DISTRICT, ["69121"]),
                (self.vast.id, DISTRICT, ["69141", "69142", "69143"]),
            ],
        )

    def test_user_with_no_district_and_no_area_gets_nothing(self):
        self.assertEqual(self._overview(self.viewer), [])

    def test_user_without_read_access_is_refused(self):
        portal = create_test_user(
            self.env, group_ids=[(6, 0, [self.env.ref("base.group_portal").id])]
        )
        with self.assertRaises(AccessError):
            self.env["maintenance.kvv.area"].with_user(portal).get_overview()

    def test_query_count_does_not_grow_with_areas_and_districts(self):
        self._mixed_requests()

        def queries():
            self.env.invalidate_all()
            start = self.cr.sql_log_count
            self.env["maintenance.kvv.area"].with_user(self.district_user).get_overview()
            return self.cr.sql_log_count - start

        queries()  # warm the ormcaches (xml-ids, stages)
        few = queries()

        KvvArea = self.env["maintenance.kvv.area"].sudo()
        for number in range(3):
            code = f"6915{number}"
            team = create_maintenance_team(self.env, cost_center_code=f"{code}0")
            team.member_ids = [(4, self.district_user.id)]
            for area_number in range(3):
                user = create_internal_user(
                    self.env, oauth_uid=f"keycloak-sub-{number}-{area_number}"
                )
                KvvArea.create(
                    {
                        "code": f"{code}{area_number + 1}",
                        "cost_center_code": f"{code}0",
                        "responsible_name": user.name,
                        "responsible_keycloak_id": user.oauth_uid,
                    }
                )
                self._request(self.other, "stage_3", resource=user)
        self.assertEqual(len(self._overview(self.district_user)), 4)
        queries()

        self.assertEqual(queries(), few)


@tagged("onecore")
class TestAreaOverviewLists(AreaOverviewFixture, TransactionCase):
    """A real list behind every number."""

    def _list(self, action_domain, active_id, user=None):
        """Search the way the web client evaluates a restored action."""
        return (
            self.env["maintenance.request"]
            .with_user(user or self.district_user)
            .search(safe_eval(action_domain, {"active_id": active_id}))
        )

    def _assert_every_number_matches_its_list(self, overview, user=None):
        """Each number of ``overview`` equals the length of its list, both
        seen as ``user``. Returns the sum of the numbers."""
        user = user or self.district_user
        Team = self.env["maintenance.team"]
        total = 0
        for district in overview:
            team = Team.browse(district["team_id"])
            waiting = team.with_user(user).with_context(
                request_bucket="waiting"
            ).action_open_queue_requests()
            with self.subTest(district=team.name, bucket="waiting"):
                self.assertEqual(
                    len(self._list(waiting["domain"], team.id, user)),
                    district["counts"]["waiting"],
                )
            total += district["counts"]["waiting"]
            for bucket in DISTRICT_BUCKETS:
                action = self.env.ref(
                    f"onecore_maintenance_extension.action_district_{bucket}"
                )
                with self.subTest(district=team.name, bucket=bucket):
                    self.assertEqual(
                        len(self._list(action.domain, team.id, user)),
                        district["counts"][bucket],
                    )
                total += district["counts"][bucket]
            for area in district["areas"]:
                for bucket in STEWARD_BUCKETS:
                    action = self.env.ref(
                        f"onecore_maintenance_extension.action_steward_{bucket}"
                    )
                    with self.subTest(area=area["code"], bucket=bucket):
                        self.assertEqual(
                            len(self._list(action.domain, area["id"], user)),
                            area["counts"][bucket],
                        )
                    total += area["counts"][bucket]
        return total

    def test_every_number_opens_the_requests_it_counts(self):
        self._mixed_requests()
        overview = self._overview(self.district_user)
        total = self._assert_every_number_matches_its_list(overview)
        # The fixture gives every bucket something to count.
        self.assertEqual(
            self._district(overview, self.vast)["counts"],
            {"waiting": 1, "active": 6, "new_info": 3, "overdue": 3},
        )
        self.assertEqual(
            self._area_entry(overview, self.area)["counts"],
            self._expected(
                active=4,
                new_info=1,
                overdue=2,
                ordered_active=3,
                performed=1,
                ordered_new_info=1,
                ordered_supplier_message=1,
                ordered_overdue=1,
            ),
        )
        self.assertGreater(total, 0)

    def test_district_active_list_is_my_district_with_the_active_filter(self):
        X = self.other
        kundcenter = self.env.ref("onecore_maintenance_extension.7")
        expected = self._request(X, "stage_0", team=kundcenter, cost_center_code=DISTRICT)
        expected |= self._request(
            self.district_user,
            "onecore_maintenance_extension.stage_atersand",
            team=self.vast,
            cost_center_code=DISTRICT,
        )
        expected |= self._request(X, "stage_0", team=self.vast, cost_center_code=DISTRICT)
        expected |= self._request(X, "stage_1", team=self.ost, cost_center_code=DISTRICT)
        expected |= self._request(X, "stage_3", team=self.vast, cost_center_code=DISTRICT)
        expected |= self._request(X, "stage_4", team=self.vast, cost_center_code=DISTRICT)
        self._request(X, "stage_5", team=self.vast, cost_center_code=DISTRICT)
        self._request(X, "stage_6", team=self.vast, cost_center_code=DISTRICT)
        self._request(X, "stage_3", team=self.vast, cost_center_code=OTHER_DISTRICT)
        archived = self._request(X, "stage_0", team=self.vast, cost_center_code=DISTRICT)
        archived.sudo().write({"archive": True})
        self.env.invalidate_all()
        action = self.env.ref("onecore_maintenance_extension.action_district_active")

        listed = self._list(action.domain, self.vast.id) & self.requests

        self.assertEqual(listed, expected)
        self.assertEqual(
            self._search(
                [
                    ("in_my_district", "=", True),
                    ("is_active_status", "=", True),
                    ("archive", "=", False),
                ],
                user=self.district_user,
            ),
            expected,
        )
        self.assertEqual(self._district_counts(self.vast)["active"], len(expected))

    def test_contractor_counts_only_what_they_can_read(self):
        """A contractor in the district team sees the requests at that team,
        not those with the district's code at other teams."""
        self._mixed_requests()
        contractor = create_external_contractor_user(self.env)
        self.vast.member_ids = [(4, contractor.id)]

        overview = self._overview(contractor)

        self.assertEqual([d["team_id"] for d in overview], [self.vast.id])
        self.assertEqual(
            overview[0]["counts"],
            {"waiting": 1, "active": 2, "new_info": 1, "overdue": 0},
        )
        self._assert_every_number_matches_its_list(overview, contractor)

    def test_steward_of_two_areas_numbers_match_their_lists(self):
        S, X = self.steward, self.other
        self.area_first.responsible_keycloak_id = STEWARD_SUB
        returned = "onecore_maintenance_extension.stage_atersand"
        self._request(X, "stage_3", resource=S, kvv_area_code="69141")
        self._request(X, "stage_3", resource=S, kvv_area_code="69142")
        self._request(X, "stage_3", resource=S)
        self._request(X, "stage_3", resource=S, kvv_area_code="69199", due=self.yesterday)
        self._request(S, returned, resource=X, kvv_area_code="69142", due=self.yesterday)
        self._request(S, returned, resource=X)
        self._request(S, "stage_5", resource=X, kvv_area_code="69141", new_info=True)
        self._request(S, "stage_3", resource=X, kvv_area_code="69142")
        self._request(S, "stage_3", resource=X, due=self.yesterday)
        self.env.invalidate_all()

        overview = self._overview(self.district_user)

        self.assertEqual(
            self._area_entry(overview, self.area_first)["counts"],
            self._expected(
                active=4,
                overdue=1,
                ordered_active=1,
                performed=1,
                ordered_new_info=1,
                ordered_overdue=1,
            ),
        )
        self.assertEqual(
            self._area_entry(overview, self.area)["counts"],
            self._expected(active=2, overdue=1, ordered_active=1),
        )
        self._assert_every_number_matches_its_list(overview)

    def test_archived_orders_stay_out_of_every_order_list(self):
        S, X = self.steward, self.other
        live = self._request(
            S, "stage_3", resource=X, due=self.yesterday,
            new_info=True, supplier_message=True,
        )
        archived = self._request(
            S, "stage_3", resource=X, due=self.yesterday,
            new_info=True, supplier_message=True,
        )
        archived.sudo().write({"archive": True})
        self.env.invalidate_all()

        for bucket in (
            "ordered_active",
            "ordered_new_info",
            "ordered_overdue",
            "ordered_supplier_message",
        ):
            with self.subTest(bucket=bucket):
                action = self.env.ref(
                    f"onecore_maintenance_extension.action_steward_{bucket}"
                )
                self.assertEqual(
                    self._list(action.domain, self.area.id) & self.requests, live
                )
        overview = self._overview(self.district_user)
        self.assertEqual(
            self._area_entry(overview, self.area)["counts"],
            self._expected(
                ordered_active=1,
                ordered_new_info=1,
                ordered_overdue=1,
                ordered_supplier_message=1,
            ),
        )
        self._assert_every_number_matches_its_list(overview)

    def test_order_with_the_stewards_second_login_is_active_not_ordered(self):
        second_login = create_internal_user(self.env, oauth_uid=STEWARD_SUB)
        self._request(self.steward, "stage_3", resource=second_login)
        self.env.invalidate_all()

        overview = self._overview(self.district_user)

        self.assertEqual(
            self._area_entry(overview, self.area)["counts"],
            self._expected(active=1),
        )
        self._assert_every_number_matches_its_list(overview)

    def test_returned_with_the_steward_as_resource_is_listed(self):
        returned = self._returned_with_resource(
            self.other, self.steward, due=self.yesterday
        )
        self.env.invalidate_all()

        for bucket in ("active", "overdue"):
            with self.subTest(bucket=bucket):
                action = self.env.ref(
                    f"onecore_maintenance_extension.action_steward_{bucket}"
                )
                self.assertEqual(
                    self._list(action.domain, self.area.id) & self.requests,
                    returned,
                )
        self._assert_every_number_matches_its_list(
            self._overview(self.district_user)
        )

    def test_returned_as_resource_goes_to_the_area_of_its_code(self):
        self.area_first.responsible_keycloak_id = STEWARD_SUB
        self._returned_with_resource(self.other, self.steward, kvv_area_code="69142")
        self.env.invalidate_all()

        overview = self._overview(self.district_user)

        self.assertEqual(
            self._area_entry(overview, self.area)["counts"],
            self._expected(active=1),
        )
        self.assertEqual(
            self._area_entry(overview, self.area_first)["counts"],
            self._expected(),
        )
        self._assert_every_number_matches_its_list(overview)

    def test_returned_order_with_new_info_is_listed_under_att_gora(self):
        returned = self._returned_with_resource(self.steward, self.other)
        returned.recently_added_tenant = True
        self.env.invalidate_all()

        overview = self._overview(self.district_user)

        self.assertEqual(
            self._area_entry(overview, self.area)["counts"],
            self._expected(active=1, new_info=1),
        )
        self._assert_every_number_matches_its_list(overview)

    # ------------------------------------------------------------------
    # Beställningar follow the orderer rule of Bevakning
    # ------------------------------------------------------------------
    def _assert_area_box(self, expected):
        overview = self._overview(self.district_user)
        self.assertEqual(self._area_entry(overview, self.area)["counts"], expected)
        self._assert_every_number_matches_its_list(overview)

    def test_order_without_beställare_counts_and_is_listed_for_its_creator(self):
        ordered = self._request(self.steward, "stage_3", resource=self.other)
        ordered.sudo().owner_user_id = False
        self.env.invalidate_all()

        action = self.env.ref(
            "onecore_maintenance_extension.action_steward_ordered_active"
        )
        self.assertEqual(self._list(action.domain, self.area.id) & self.requests, ordered)
        self._assert_area_box(self._expected(ordered_active=1))

    def test_performed_order_without_beställare_counts_as_performed(self):
        ordered = self._request(self.steward, "stage_5", resource=self.other)
        ordered.sudo().owner_user_id = False

        self._assert_area_box(self._expected(performed=1))

    def test_returned_order_without_beställare_is_active(self):
        returned = self._request(
            self.steward, "onecore_maintenance_extension.stage_atersand"
        )
        returned.sudo().owner_user_id = False

        self._assert_area_box(self._expected(active=1))

    def test_orders_handed_to_the_steward_by_hand_on_stamped_requests_are_not_counted(self):
        for department in ("Förmedlat av Kundcenter", "Mina sidor"):
            for stage in ("stage_3", "onecore_maintenance_extension.stage_atersand"):
                with self.subTest(department=department, stage=stage):
                    request = self._request(self.other, stage, resource=self.other)
                    request.sudo().write(
                        {
                            "owner_user_id": self.steward.id,
                            "ordering_department": department,
                        }
                    )
                    self._assert_area_box(self._expected())
                    request.sudo().archive = True

    def test_order_the_backfill_gave_up_on_is_not_counted(self):
        ordered = self._request(self.steward, "stage_3", resource=self.other)
        ordered.sudo().write(
            {"ordering_department": False, "ordering_backfilled_at": "2026-01-01 00:00:00"}
        )

        self._assert_area_box(self._expected())

    def test_overdue_order_with_the_steward_as_resource_and_creator_counts_once(self):
        own = self._request(
            self.steward, "stage_3", resource=self.steward,
            due=self.yesterday, new_info=True,
        )
        own.sudo().owner_user_id = False

        self._assert_area_box(self._expected(active=1, new_info=1, overdue=1))

    def test_portal_user_cannot_open_the_lists(self):
        portal = create_test_user(
            self.env, group_ids=[(6, 0, [self.env.ref("base.group_portal").id])]
        )
        with self.assertRaises(AccessError):
            self.vast.with_user(portal).with_context(
                request_bucket="active"
            ).action_open_district_requests()
        with self.assertRaises(AccessError):
            self.area.with_user(portal).with_context(
                request_bucket="active"
            ).action_open_steward_requests()

    def test_clicks_return_the_action_records(self):
        self._mixed_requests()
        for bucket in DISTRICT_BUCKETS:
            with self.subTest(bucket=bucket):
                record = self.env.ref(
                    f"onecore_maintenance_extension.action_district_{bucket}"
                )
                action = self.vast.with_user(self.district_user).with_context(
                    request_bucket=bucket
                ).action_open_district_requests()
                self.assertEqual(action["id"], record.id)
                self.assertEqual(action["path"], record.path)
                self.assertEqual(action["domain"], record.domain)
        for bucket in STEWARD_BUCKETS:
            with self.subTest(bucket=bucket):
                record = self.env.ref(
                    f"onecore_maintenance_extension.action_steward_{bucket}"
                )
                action = self.area.with_user(self.district_user).with_context(
                    request_bucket=bucket
                ).action_open_steward_requests()
                self.assertEqual(action["id"], record.id)
                self.assertEqual(action["path"], record.path)
                self.assertEqual(action["domain"], record.domain)

    def test_new_actions_have_their_own_paths(self):
        paths = [
            self.env.ref(f"onecore_maintenance_extension.{xml_id}").path
            for xml_id in NEW_ACTIONS
        ]
        self.assertEqual(len(paths), 11)
        self.assertTrue(all(paths), paths)
        self.assertEqual(len(set(paths)), 11)
        card_paths = {
            self.env.ref(
                f"onecore_maintenance_extension.action_team_{block}_{bucket}{suffix}"
            ).path
            for block, bucket in CARD_ACTIONS
            for suffix in ("", "_district")
        }
        self.assertEqual(len(card_paths), 24)
        self.assertFalse(set(paths) & card_paths)

    def test_unknown_bucket_is_refused(self):
        for bucket in ("performed", "waiting", "returned", None):
            with self.subTest(bucket=bucket):
                with self.assertRaisesRegex(UserError, "^Okänd siffra i distriktet"):
                    self.vast.with_user(self.district_user).with_context(
                        request_bucket=bucket
                    ).action_open_district_requests()
        for bucket in ("waiting", "returned", None):
            with self.subTest(bucket=bucket):
                with self.assertRaisesRegex(
                    UserError, "^Okänd siffra i kvartersvärdsområdet"
                ):
                    self.area.with_user(self.district_user).with_context(
                        request_bucket=bucket
                    ).action_open_steward_requests()

    def test_supplier_message_list_opens_only_as_an_order_number(self):
        area = self.area.with_user(self.district_user)
        action = area.with_context(
            request_bucket="ordered_supplier_message"
        ).action_open_steward_requests()
        self.assertEqual(
            action["id"],
            self.env.ref(
                "onecore_maintenance_extension.action_steward_ordered_supplier_message"
            ).id,
        )
        for bucket in ("supplier_message", "ordered_waiting"):
            with self.subTest(bucket=bucket):
                with self.assertRaisesRegex(
                    UserError, "^Okänd siffra i kvartersvärdsområdet"
                ):
                    area.with_context(
                        request_bucket=bucket
                    ).action_open_steward_requests()

    def test_district_list_title_and_grouping(self):
        action = self.vast.with_user(self.district_user).with_context(
            request_bucket="active"
        ).action_open_district_requests()
        self.assertEqual(
            action["display_name"], "Distrikt Väst (test), hela distriktet: Aktiva"
        )
        self.assertEqual(action["name"], action["display_name"])
        context = safe_eval(action["context"], {"active_id": self.vast.id})
        self.assertEqual(context["group_by"], ["kvv_area_code"])

    def test_steward_list_title_and_grouping(self):
        action = self.area.with_user(self.district_user).with_context(
            request_bucket="performed"
        ).action_open_steward_requests()
        self.assertEqual(action["display_name"], f"69142 {STEWARD_NAME}: Beställda, utförda")
        self.assertEqual(action["name"], action["display_name"])
        context = safe_eval(action["context"], {"active_id": self.area.id})
        self.assertEqual(context["group_by"], ["stage_id"])

    def test_steward_order_list_title_and_grouping(self):
        action = self.area.with_user(self.district_user).with_context(
            request_bucket="ordered_active"
        ).action_open_steward_requests()
        self.assertEqual(
            action["display_name"], f"69142 {STEWARD_NAME}: Beställda, aktiva"
        )
        self.assertEqual(action["name"], action["display_name"])
        context = safe_eval(action["context"], {"active_id": self.area.id})
        self.assertEqual(context["group_by"], ["stage_id"])

    def test_action_records_are_named_apart_from_the_team_card(self):
        """The names show after a reload, so they differ from the card's."""
        names = {
            xml_id: self.env.ref(f"onecore_maintenance_extension.{xml_id}").name
            for xml_id in NEW_ACTIONS
        }
        self.assertEqual(
            names,
            {
                "action_district_active": "Hela distriktet: Aktiva",
                "action_district_new_info": "Hela distriktet: Ny kundinfo",
                "action_district_overdue": "Hela distriktet: Förfallna",
                "action_steward_active": "Kvartersvärd: Aktiva",
                "action_steward_performed": "Kvartersvärd: Beställda, utförda",
                "action_steward_new_info": "Kvartersvärd: Ny kundinfo",
                "action_steward_overdue": "Kvartersvärd: Förfallna",
                "action_steward_ordered_active": "Kvartersvärd: Beställda, aktiva",
                "action_steward_ordered_new_info": (
                    "Kvartersvärd: Beställda, ny kundinfo"
                ),
                "action_steward_ordered_overdue": "Kvartersvärd: Beställda, förfallna",
                "action_steward_ordered_supplier_message": (
                    "Kvartersvärd: Beställda, meddelande från leverantör"
                ),
            },
        )
        card_names = {
            self.env.ref(
                f"onecore_maintenance_extension.action_team_{block}_{bucket}{suffix}"
            ).name
            for block, bucket in CARD_ACTIONS
            for suffix in ("", "_district")
        }
        self.assertFalse(set(names.values()) & card_names)


@tagged("onecore")
class TestAreaOverviewIndexes(TransactionCase):
    """The columns the overview filters requests on."""

    def test_overview_columns_are_indexed(self):
        names = [
            f"maintenance_request__{column}_index"
            for column in ("cost_center_code", "owner_user_id", "user_id")
        ]
        self.cr.execute(
            "SELECT indexname, indexdef FROM pg_indexes "
            "WHERE tablename = %s AND indexname IN %s",
            ("maintenance_request", tuple(names)),
        )
        indexes = dict(self.cr.fetchall())

        self.assertEqual(sorted(indexes), names)
        # Partial: only the rows with a user are indexed.
        for name in names[1:]:
            with self.subTest(index=name):
                self.assertIn("IS NOT NULL", indexes[name])


@tagged("onecore")
class TestAreaOverviewMenu(TransactionCase):
    def _menu(self):
        return self.env.ref("onecore_maintenance_extension.menu_area_overview")

    def test_menu_opens_the_overview_client_action(self):
        menu = self._menu()
        action = self.env.ref("onecore_maintenance_extension.action_area_overview")

        self.assertEqual(menu.name, "Översikt")
        self.assertEqual(menu.action, action)
        self.assertEqual(action._name, "ir.actions.client")
        self.assertEqual(action.name, "Översikt")
        self.assertEqual(action.tag, "onecore_maintenance_extension.area_overview")
        self.assertEqual(action.path, "oversikt")

    def test_menu_is_under_requests_for_equipment_managers(self):
        menu = self._menu()

        self.assertEqual(menu.parent_id, self.env.ref("maintenance.menu_m_request"))
        self.assertEqual(
            menu.group_ids, self.env.ref("maintenance.group_equipment_manager")
        )

    def test_menu_is_listed_first_under_requests(self):
        menu = self._menu()
        children = (
            self.env["ir.ui.menu"]
            .with_context({"ir.ui.menu.full_list": True})
            .search([("parent_id", "=", self.env.ref("maintenance.menu_m_request").id)])
        )

        self.assertIn(self.env.ref("maintenance.menu_m_request_form"), children)
        self.assertEqual(
            children.sorted(lambda child: (child.sequence, child.id))[0], menu
        )

    def test_menu_is_visible_to_internal_users_but_not_contractors(self):
        menu = self._menu()
        internal = create_internal_user(self.env)
        contractor = create_external_contractor_user(self.env)
        Menu = self.env["ir.ui.menu"]

        self.assertIn(menu.id, Menu.with_user(internal)._visible_menu_ids())
        self.assertNotIn(menu.id, Menu.with_user(contractor)._visible_menu_ids())
