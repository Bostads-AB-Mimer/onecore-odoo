from datetime import timedelta

from lxml import etree

from odoo import fields
from odoo.tests.common import Form, TransactionCase
from odoo.tests import tagged
from odoo.tools.safe_eval import safe_eval

from ..utils.test_utils import (
    create_external_contractor_user,
    create_internal_user,
    create_maintenance_request,
    create_maintenance_team,
    setup_faker,
)


@tagged("onecore")
class TestMaintenanceTeam(TransactionCase):
    def setUp(self):
        super().setUp()
        self.fake = setup_faker()
        self.team = self.env["maintenance.team"].create({"name": self.fake.team_name()})
        self.first_stage = self.env.ref("maintenance.stage_0")
        self.second_stage = self.env.ref("maintenance.stage_1")

    def test_first_column_request_count_no_requests(self):
        """Should be zero if no requests in first column."""
        self.team._compute_queue_request_counts()
        self.assertEqual(self.team.first_column_request_count, 0)

    def test_first_column_request_count_with_requests(self):
        """Should count only requests in first column for this team."""
        # Create requests in both stages
        create_maintenance_request(
            self.env,
            maintenance_team_id=self.team.id,
            stage_id=self.first_stage.id,
        )
        create_maintenance_request(
            self.env,
            maintenance_team_id=self.team.id,
            stage_id=self.second_stage.id,
        )
        create_maintenance_request(
            self.env,
            maintenance_team_id=self.team.id,
            stage_id=self.first_stage.id,
        )
        self.team._compute_queue_request_counts()
        self.assertEqual(self.team.first_column_request_count, 2)


@tagged("onecore")
class TestDefaultMaintenanceTeam(TransactionCase):
    def test_new_request_starts_on_the_oldest_group_of_the_company(self):
        user = create_internal_user(self.env)
        user_env = self.env(user=user)
        oldest = self.env["maintenance.team"].search(
            [("company_id", "=", user.company_id.id)], order="id", limit=1
        )
        # Comes first by name.
        create_maintenance_team(self.env, name="0 Först (test)")

        with self.subTest("form"):
            form = Form(user_env["maintenance.request"])
            self.assertEqual(form.maintenance_team_id, oldest)
        with self.subTest("create without a group"):
            request = create_maintenance_request(user_env)
            self.assertEqual(request.maintenance_team_id, oldest)


QUEUE_FIELDS = {
    "waiting": "first_column_request_count",
    "active": "active_request_count",
    "performed": "performed_request_count",
    "returned": "returned_request_count",
    "new_info": "new_info_request_count",
    "supplier_message": "supplier_message_request_count",
}
ORDERED_FIELDS = {
    "active": "ordered_active_count",
    "performed": "ordered_performed_count",
    "new_info": "ordered_new_info_count",
    "supplier_message": "ordered_supplier_message_count",
}
# Every card number with a list behind it, Förfallna included.
QUEUE_ACTION_BUCKETS = (*QUEUE_FIELDS, "overdue")
ORDERED_ACTION_BUCKETS = (*ORDERED_FIELDS, "overdue")
CARD_ACTIONS = (
    *(("queue", bucket) for bucket in QUEUE_ACTION_BUCKETS),
    *(("ordered", bucket) for bucket in ORDERED_ACTION_BUCKETS),
)


@tagged("onecore")
class TestMaintenanceTeamCard(TransactionCase):
    """The numbers on the resource group card and the lists they open.

    Two teams whose people belong to two departments, and requests ordered
    by each department sitting with each team, across the stages.
    """

    def setUp(self):
        super().setUp()
        # Department names no other data in the database carries, so the
        # Bevakning numbers see only this test's requests.
        self.vast_user = create_internal_user(
            self.env, ad_office_location="Testavdelning Väst"
        )
        self.ost_user = create_internal_user(
            self.env, ad_office_location="Testavdelning Öst"
        )
        self.vast = create_maintenance_team(
            self.env, name="Väst (test)", member_ids=[(4, self.vast_user.id)]
        )
        self.ost = create_maintenance_team(
            self.env, name="Öst (test)", member_ids=[(4, self.ost_user.id)]
        )
        # A contractor's queue: no members with a department, orders nothing.
        self.contractor = create_maintenance_team(self.env, name="Entreprenör (test)")
        self.viewer = create_internal_user(self.env)

        self.vast_waiting_at_vast = self._request(self.vast_user, self.vast, "stage_0")
        self.vast_active_at_ost = self._request(self.vast_user, self.ost, "stage_1")
        self.vast_waiting_at_ost = self._request(self.vast_user, self.ost, "stage_0")
        self.vast_performed_at_ost = self._request(self.vast_user, self.ost, "stage_5")
        self.vast_closed_at_ost = self._request(self.vast_user, self.ost, "stage_6")
        self.ost_message_at_vast = self._request(self.ost_user, self.vast, "stage_4")
        # Returned by Väst: Återsänd hands it back to the orderer's team.
        self.ost_returned = self._request(
            self.ost_user, self.vast, "onecore_maintenance_extension.stage_atersand"
        )
        self.vast_new_tenant_at_vast = self._request(self.vast_user, self.vast, "stage_3")
        self.vast_archived_at_ost = self._request(self.vast_user, self.ost, "stage_3")
        self.vast_new_info_at_contractor = self._request(
            self.vast_user, self.contractor, "stage_1"
        )

        Request = self.env["maintenance.request"]
        Request.browse(self.ost_message_at_vast.id).last_customer_message_at = (
            "2026-09-30 08:00:00"
        )
        Request.browse(self.vast_new_tenant_at_vast.id).recently_added_tenant = True
        Request.browse(self.vast_new_info_at_contractor.id).recently_added_tenant = True
        Request.browse(self.vast_archived_at_ost.id).archive = True
        self.env.invalidate_all()

    def _request(self, orderer, team, stage_xml_id):
        """A request ordered by ``orderer`` (who stamps its department),
        sitting with ``team`` in the given stage."""
        if "." not in stage_xml_id:
            stage_xml_id = f"maintenance.{stage_xml_id}"
        request = create_maintenance_request(
            self.env(user=orderer), maintenance_team_id=team.id
        )
        if stage_xml_id != "maintenance.stage_0":
            # Past Väntar a request needs an assigned resource, and the
            # assignment itself moves it to Resurs tilldelad. Re-browsed: the
            # recordset from create() carries creating_records.
            request = self.env["maintenance.request"].browse(request.id)
            request.with_user(self.viewer).write({"user_id": self.viewer.id})
            request.with_user(self.viewer).write(
                {"stage_id": self.env.ref(stage_xml_id).id}
            )
        return request

    def _counts(self, team, fields):
        team = team.with_user(self.viewer)
        return {bucket: team[field] for bucket, field in fields.items()}

    def _search(self, domain, team):
        """Search the way the web client evaluates the action: the domain is
        a string on active_id, which the URL carries as the team."""
        return self.env["maintenance.request"].with_user(self.viewer).search(
            safe_eval(domain, {"active_id": team.id})
        )

    def _opened(self, team, method, bucket):
        action = getattr(
            team.with_user(self.viewer).with_context(request_bucket=bucket), method
        )()
        return self._search(action["domain"], team)

    def _card_action(self, block, bucket, suffix=""):
        return self.env.ref(
            f"onecore_maintenance_extension.action_team_{block}_{bucket}{suffix}"
        )

    def _click(self, team, block, bucket):
        """The action a click on one card number returns."""
        team = team.with_user(self.viewer).with_context(request_bucket=bucket)
        return getattr(team, f"action_open_{block}_requests")()

    def _context(self, context, team):
        return safe_eval(context, {"active_id": team.id})

    def test_queue_counts(self):
        self.assertEqual(
            self._counts(self.vast, QUEUE_FIELDS),
            {
                "waiting": 1,
                "active": 2,
                "performed": 0,
                "returned": 0,
                "new_info": 2,
                "supplier_message": 0,
            },
        )
        self.assertEqual(
            self._counts(self.ost, QUEUE_FIELDS),
            {
                "waiting": 1,
                "active": 1,
                "performed": 1,
                "returned": 1,
                "new_info": 0,
                "supplier_message": 0,
            },
        )

    def test_ordered_counts_leave_out_what_sits_with_the_team(self):
        """Bevakning is what the team's people ordered from someone else;
        what sits with the team is already in its own queue."""
        self.assertEqual(
            self._counts(self.vast, ORDERED_FIELDS),
            {"active": 3, "performed": 1, "new_info": 1, "supplier_message": 0},
        )
        self.assertEqual(
            self._counts(self.ost, ORDERED_FIELDS),
            {"active": 1, "performed": 0, "new_info": 1, "supplier_message": 0},
        )

    def test_returned_request_is_in_the_orderers_queue_not_in_bevakning(self):
        """A returned order is back with the team that ordered it: theirs to
        handle again, and no longer an order out with someone else."""
        self.assertEqual(self.ost_returned.maintenance_team_id, self.ost)
        self.assertEqual(
            self._opened(self.ost, "action_open_queue_requests", "returned"),
            self.ost_returned,
        )
        self.assertNotIn(
            self.ost_returned,
            self._opened(self.ost, "action_open_ordered_requests", "active"),
        )

    def test_team_without_departments_counts_no_orders(self):
        self.assertEqual(
            self._counts(self.contractor, ORDERED_FIELDS),
            {"active": 0, "performed": 0, "new_info": 0, "supplier_message": 0},
        )
        self.assertEqual(self._counts(self.contractor, QUEUE_FIELDS)["new_info"], 1)

    def test_every_number_opens_the_requests_it_counts(self):
        """Read the action records themselves, as a restored URL does: their
        domains must match the counts, so a number can't drift from its list."""
        for team in self.vast | self.ost | self.contractor:
            for block, fields in (("queue", QUEUE_FIELDS), ("ordered", ORDERED_FIELDS)):
                for bucket, field in fields.items():
                    with self.subTest(team=team.name, block=block, bucket=bucket):
                        action = self.env.ref(
                            f"onecore_maintenance_extension.action_team_{block}_{bucket}"
                        )
                        self.assertEqual(
                            len(self._search(action.domain, team)),
                            team.with_user(self.viewer)[field],
                        )

    def test_numbers_open_real_actions_with_their_own_path(self):
        """A new tab, a shared link and browser Back rebuild the list from the
        URL: the action's path plus the team as active_id. The returned action
        must therefore be the record, not the stock action or a bare dict."""
        stock = self.env.ref("maintenance.hr_equipment_todo_request_action_from_dashboard")
        paths = set()
        for method, fields in (
            ("action_open_queue_requests", QUEUE_FIELDS),
            ("action_open_ordered_requests", ORDERED_FIELDS),
        ):
            for bucket in fields:
                with self.subTest(method=method, bucket=bucket):
                    action = getattr(
                        self.vast.with_context(request_bucket=bucket), method
                    )()
                    record = self.env["ir.actions.act_window"].browse(action["id"])
                    self.assertNotEqual(record, stock)
                    self.assertTrue(action["path"])
                    self.assertEqual(action["path"], record.path)
                    self.assertEqual(action["domain"], record.domain)
                    paths.add(action["path"])
        self.assertEqual(len(paths), len(QUEUE_FIELDS) + len(ORDERED_FIELDS))

    def test_order_from_someone_in_no_group_counts_on_no_card(self):
        """Returned by the contractor to an orderer in no resource group, the
        request goes to Kundcenter. Bevakning counts what a group's members
        ordered, so a colleague in the same department who is in no group is
        not counted, in the number or in the list."""
        loner = create_internal_user(self.env, ad_office_location="Testavdelning Väst")
        returned = self._request(
            loner, self.ost, "onecore_maintenance_extension.stage_atersand"
        )
        returned.recently_added_tenant = True
        self.assertNotIn(returned.maintenance_team_id, self.vast | self.ost)

        self.assertNotIn(
            returned, self._opened(self.vast, "action_open_ordered_requests", "active")
        )
        self.assertEqual(self._counts(self.vast, ORDERED_FIELDS)["active"], 3)
        new_info = self._opened(self.vast, "action_open_ordered_requests", "new_info")
        self.assertNotIn(returned, new_info)

    def test_opened_lists_hold_the_expected_requests(self):
        self.assertEqual(
            self._opened(self.vast, "action_open_queue_requests", "new_info"),
            self.ost_message_at_vast | self.vast_new_tenant_at_vast,
        )
        self.assertEqual(
            self._opened(self.vast, "action_open_ordered_requests", "active"),
            self.vast_active_at_ost
            | self.vast_waiting_at_ost
            | self.vast_new_info_at_contractor,
        )

    def test_queue_action_creates_requests_for_the_team(self):
        action = self.vast.with_context(
            request_bucket="waiting"
        ).action_open_queue_requests()
        self.assertEqual(
            safe_eval(action["context"], {"active_id": self.vast.id}),
            {
                "default_maintenance_team_id": self.vast.id,
                "group_by": ["user_id"],
                "onecore_open_all_groups": True,
            },
        )

    def test_plain_queue_actions_group_on_resource(self):
        for bucket in QUEUE_ACTION_BUCKETS:
            with self.subTest(bucket=bucket):
                self.assertEqual(
                    self._context(self._card_action("queue", bucket).context, self.vast),
                    {
                        "default_maintenance_team_id": self.vast.id,
                        "group_by": ["user_id"],
                        "onecore_open_all_groups": True,
                    },
                )

    def test_plain_ordered_actions_group_on_orderer(self):
        for bucket in ORDERED_ACTION_BUCKETS:
            with self.subTest(bucket=bucket):
                self.assertEqual(
                    self._context(
                        self._card_action("ordered", bucket).context, self.vast
                    ),
                    {"group_by": ["owner_user_id"], "onecore_open_all_groups": True},
                )

    def test_district_queue_actions_group_on_kvv_area(self):
        for bucket in QUEUE_ACTION_BUCKETS:
            with self.subTest(bucket=bucket):
                action = self._card_action("queue", bucket, "_district")
                self.assertEqual(
                    self._context(action.context, self.vast),
                    {
                        "default_maintenance_team_id": self.vast.id,
                        "group_by": ["kvv_area_code"],
                        "onecore_open_all_groups": True,
                    },
                )

    def test_district_ordered_actions_group_on_orderer(self):
        for bucket in ORDERED_ACTION_BUCKETS:
            with self.subTest(bucket=bucket):
                action = self._card_action("ordered", bucket, "_district")
                self.assertEqual(
                    self._context(action.context, self.vast),
                    {"group_by": ["owner_user_id"], "onecore_open_all_groups": True},
                )

    def test_district_actions_list_the_same_requests_under_their_own_path(self):
        for block, bucket in CARD_ACTIONS:
            with self.subTest(block=block, bucket=bucket):
                plain = self._card_action(block, bucket)
                district = self._card_action(block, bucket, "_district")
                self.assertEqual(district.name, plain.name)
                self.assertEqual(district.res_model, plain.res_model)
                self.assertEqual(district.domain, plain.domain)
                self.assertEqual(district.path, f"{plain.path}-district")

    def test_card_actions_open_as_list_also_on_phones(self):
        for suffix in ("", "_district"):
            for block, bucket in CARD_ACTIONS:
                with self.subTest(block=block, bucket=bucket, suffix=suffix):
                    action = self._card_action(block, bucket, suffix)
                    self.assertEqual(
                        action.view_mode,
                        "list,kanban,form,pivot,graph,calendar,activity",
                    )
                    self.assertEqual(action.mobile_view_mode, "list")

    def _card_list_view(self):
        return self.env.ref(
            "onecore_maintenance_extension.maintenance_request_list_team_card"
        )

    def _list_view_id(self, action):
        return next(view_id for view_id, mode in action.views if mode == "list")

    def test_card_actions_open_the_team_card_list(self):
        card_view = self._card_list_view()
        for suffix in ("", "_district"):
            for block, bucket in CARD_ACTIONS:
                with self.subTest(block=block, bucket=bucket, suffix=suffix):
                    action = self._card_action(block, bucket, suffix)
                    self.assertEqual(self._list_view_id(action), card_view.id)

    def test_team_card_list_opens_its_groups_and_keeps_multi_edit(self):
        card_view = self._card_list_view()
        views = (
            self.env["maintenance.request"]
            .with_user(self.viewer)
            .get_views([(card_view.id, "list")])
        )
        root = etree.fromstring(views["views"]["list"]["arch"])
        self.assertEqual(root.tag, "list")
        self.assertEqual(root.get("expand"), "1")
        self.assertEqual(root.get("groups_limit"), "80")
        self.assertEqual(root.get("limit"), "40")
        self.assertEqual(root.get("multi_edit"), "1")

    def test_default_list_is_not_the_team_card_list(self):
        card_view = self._card_list_view()
        default = (
            self.env["maintenance.request"]
            .with_user(self.viewer)
            .get_view(view_type="list")
        )
        self.assertNotEqual(default["id"], card_view.id)
        self.assertEqual(
            default["id"],
            self.env.ref("maintenance.hr_equipment_request_view_tree").id,
        )
        self.assertIsNone(etree.fromstring(default["arch"]).get("expand"))

    def test_menu_list_is_not_the_team_card_list(self):
        card_view = self._card_list_view()
        menu_action = self.env.ref("maintenance.hr_equipment_request_action")
        self.assertNotEqual(self._list_view_id(menu_action), card_view.id)

    def test_district_team_numbers_open_the_district_actions(self):
        self.vast.cost_center_code = "61999"
        for block, bucket in CARD_ACTIONS:
            with self.subTest(block=block, bucket=bucket):
                self.assertEqual(
                    self._click(self.vast, block, bucket)["id"],
                    self._card_action(block, bucket, "_district").id,
                )

    def test_team_without_district_numbers_open_the_plain_actions(self):
        for block, bucket in CARD_ACTIONS:
            with self.subTest(block=block, bucket=bucket):
                action = self._click(self.vast, block, bucket)
                self.assertEqual(action["id"], self._card_action(block, bucket).id)
                self.assertEqual(
                    self._context(action["context"], self.vast).get("group_by"),
                    ["user_id"] if block == "queue" else ["owner_user_id"],
                )

    def test_district_team_new_info_list_holds_the_counted_requests(self):
        self.vast.cost_center_code = "61999"
        self.assertEqual(
            self._click(self.vast, "queue", "new_info")["id"],
            self._card_action("queue", "new_info", "_district").id,
        )
        opened = self._opened(self.vast, "action_open_queue_requests", "new_info")
        self.assertEqual(
            opened, self.ost_message_at_vast | self.vast_new_tenant_at_vast
        )
        self.assertEqual(self._counts(self.vast, QUEUE_FIELDS)["new_info"], 2)

    def test_district_and_plain_teams_open_24_distinct_paths(self):
        self.vast.cost_center_code = "61999"
        paths = [
            self._click(team, block, bucket)["path"]
            for team in (self.vast, self.ost)
            for block, bucket in CARD_ACTIONS
        ]
        self.assertEqual(len(paths), 24)
        self.assertEqual(len(set(paths)), 24)

    def test_district_list_is_titled_after_the_number(self):
        self.vast.cost_center_code = "61999"
        action = self._click(self.vast, "queue", "active")
        self.assertEqual(
            action["id"], self._card_action("queue", "active", "_district").id
        )
        self.assertEqual(action["display_name"], "Väst (test): Aktiva")
        self.assertEqual(action["name"], action["display_name"])

    def test_opened_list_is_titled_after_the_number(self):
        """The breadcrumb reads display_name first, so both must be set."""
        action = self.vast.with_context(
            request_bucket="active"
        ).action_open_ordered_requests()
        self.assertEqual(action["display_name"], "Väst (test): Beställda, aktiva")
        self.assertEqual(action["name"], action["display_name"])

    def test_unknown_bucket_is_refused(self):
        with self.assertRaises(ValueError):
            self.vast.with_context(request_bucket="returned").action_open_ordered_requests()

    def test_query_count_does_not_grow_with_the_number_of_teams(self):
        def queries(teams):
            teams = teams.with_user(self.viewer)
            self.env.invalidate_all()
            start = self.cr.sql_log_count
            for team in teams:
                for field in (*QUEUE_FIELDS.values(), *ORDERED_FIELDS.values()):
                    team[field]
            return self.cr.sql_log_count - start

        more = self.contractor
        for number in range(4):
            user = create_internal_user(
                self.env, ad_office_location=f"Testavdelning {number}"
            )
            more |= create_maintenance_team(self.env, member_ids=[(4, user.id)])
        few = self.vast | self.ost | self.contractor
        queries(few)  # warm the ormcaches (xml-ids, stages)
        self.assertEqual(queries(few), queries(few | more))


@tagged("onecore")
class TestMaintenanceTeamOverdue(TransactionCase):
    """Förfallna on the resource group card: Att göra and Bevakning."""

    def setUp(self):
        super().setUp()
        self.vast_user = create_internal_user(
            self.env, ad_office_location="Testavdelning Förfallen Väst"
        )
        self.ost_user = create_internal_user(
            self.env, ad_office_location="Testavdelning Förfallen Öst"
        )
        self.vast = create_maintenance_team(
            self.env, name="Väst förfallna (test)", member_ids=[(4, self.vast_user.id)]
        )
        self.ost = create_maintenance_team(
            self.env, name="Öst förfallna (test)", member_ids=[(4, self.ost_user.id)]
        )
        self.empty = create_maintenance_team(self.env, name="Tom förfallna (test)")
        self.viewer = create_internal_user(self.env)
        self.today = fields.Date.context_today(self.env["maintenance.request"])
        self.yesterday = self.today - timedelta(days=1)

    def _request(self, orderer, team, stage_xml_id, due=None):
        if "." not in stage_xml_id:
            stage_xml_id = f"maintenance.{stage_xml_id}"
        request = create_maintenance_request(
            self.env(user=orderer), maintenance_team_id=team.id
        )
        request = self.env["maintenance.request"].browse(request.id)
        if stage_xml_id != "maintenance.stage_0":
            request.with_user(self.viewer).write({"user_id": self.viewer.id})
            request.with_user(self.viewer).write(
                {"stage_id": self.env.ref(stage_xml_id).id}
            )
        request.due_date = self.yesterday if due is None else due
        return request

    def _search(self, domain, team):
        return self.env["maintenance.request"].with_user(self.viewer).search(
            safe_eval(domain, {"active_id": team.id})
        )

    def _opened(self, team, method):
        action = getattr(
            team.with_user(self.viewer).with_context(request_bucket="overdue"), method
        )()
        return self._search(action["domain"], team)

    def test_queue_counts_active_overdue_only(self):
        counted = self._request(self.vast_user, self.vast, "stage_3")
        waiting = self._request(self.vast_user, self.vast, "stage_0")
        returned = self._request(
            self.vast_user, self.ost, "onecore_maintenance_extension.stage_atersand"
        )
        self.assertEqual(returned.maintenance_team_id, self.vast)
        self._request(self.vast_user, self.vast, "stage_5")
        self._request(self.vast_user, self.vast, "stage_6")
        self._request(self.vast_user, self.vast, "stage_3", due=self.today)
        self._request(self.vast_user, self.vast, "stage_3", due=False)
        archived = self._request(self.vast_user, self.vast, "stage_3")
        archived.archive = True
        self._request(self.vast_user, self.ost, "stage_3")
        self.env.invalidate_all()

        team = self.vast.with_user(self.viewer)
        self.assertEqual(team.overdue_request_count, 3)
        self.assertEqual(
            self._opened(self.vast, "action_open_queue_requests"),
            counted | waiting | returned,
        )

    def test_zero_overdue_counts_zero(self):
        self._request(self.vast_user, self.vast, "stage_3", due=self.today)
        self.env.invalidate_all()
        for team in self.vast | self.empty:
            team = team.with_user(self.viewer)
            self.assertEqual(team.overdue_request_count, 0)
            self.assertEqual(team.ordered_overdue_count, 0)

    def test_ordered_overdue_is_what_sits_with_another_team(self):
        at_ost = self._request(self.vast_user, self.ost, "stage_3")
        at_ost_waiting = self._request(self.vast_user, self.ost, "stage_0")
        self._request(self.vast_user, self.vast, "stage_3")  # own queue
        self._request(self.vast_user, self.ost, "stage_5")
        self._request(self.vast_user, self.ost, "stage_6")
        self._request(self.vast_user, self.ost, "stage_3", due=self.today)
        archived = self._request(self.vast_user, self.ost, "stage_3")
        archived.archive = True
        at_vast = self._request(self.ost_user, self.vast, "stage_3")
        self.env.invalidate_all()

        self.assertEqual(self.vast.with_user(self.viewer).ordered_overdue_count, 2)
        self.assertEqual(self.ost.with_user(self.viewer).ordered_overdue_count, 1)
        self.assertEqual(self.empty.with_user(self.viewer).ordered_overdue_count, 0)
        self.assertEqual(
            self._opened(self.vast, "action_open_ordered_requests"),
            at_ost | at_ost_waiting,
        )
        self.assertEqual(
            self._opened(self.ost, "action_open_ordered_requests"), at_vast
        )

    def test_actions_are_records_whose_domain_finds_the_counted(self):
        self._request(self.vast_user, self.ost, "stage_3")
        self._request(self.ost_user, self.vast, "stage_3")
        self._request(self.vast_user, self.vast, "stage_1")
        self.env.invalidate_all()
        for block, field in (
            ("queue", "overdue_request_count"),
            ("ordered", "ordered_overdue_count"),
        ):
            action = self.env.ref(
                f"onecore_maintenance_extension.action_team_{block}_overdue"
            )
            for team in self.vast | self.ost | self.empty:
                with self.subTest(block=block, team=team.name):
                    self.assertEqual(
                        len(self._search(action.domain, team)),
                        team.with_user(self.viewer)[field],
                    )
            opened = getattr(
                self.vast.with_context(request_bucket="overdue"),
                f"action_open_{block}_requests",
            )()
            self.assertEqual(opened["id"], action.id)

    def test_card_bucket_overdue(self):
        queue = self._request(self.vast_user, self.vast, "stage_3")
        ordered = self._request(self.vast_user, self.ost, "stage_3")
        self._request(self.vast_user, self.ost, "stage_5")
        self.env.invalidate_all()
        Request = self.env["maintenance.request"].with_user(self.viewer)
        self.assertEqual(
            Request.search(
                [
                    ("maintenance_team_id", "=", self.vast.id),
                    ("card_bucket", "=", "queue:overdue"),
                ]
            ),
            queue,
        )
        self.assertEqual(
            Request.search(
                [
                    ("maintenance_team_id", "=", self.ost.id),
                    ("card_bucket", "=", "ordered:overdue"),
                ]
            ),
            ordered,
        )


@tagged("onecore")
class TestMaintenanceTeamSupplierMessage(TransactionCase):
    """Meddelande från leverantör on the resource group card: open requests
    with an unread supplier message, in Att göra and Bevakning."""

    def setUp(self):
        super().setUp()
        self.vast_user = create_internal_user(
            self.env, ad_office_location="Testavdelning Leverantör Väst"
        )
        self.ost_user = create_internal_user(
            self.env, ad_office_location="Testavdelning Leverantör Öst"
        )
        self.vast = create_maintenance_team(
            self.env, name="Väst leverantör (test)", member_ids=[(4, self.vast_user.id)]
        )
        self.ost = create_maintenance_team(
            self.env, name="Öst leverantör (test)", member_ids=[(4, self.ost_user.id)]
        )
        self.contractor_user = create_external_contractor_user(self.env)
        self.contractor = create_maintenance_team(
            self.env,
            name="Entreprenör leverantör (test)",
            member_ids=[(4, self.contractor_user.id)],
        )
        self.viewer = create_internal_user(self.env)

    def _request(self, orderer, team, stage_xml_id, flagged=True):
        if "." not in stage_xml_id:
            stage_xml_id = f"maintenance.{stage_xml_id}"
        request = create_maintenance_request(
            self.env(user=orderer), maintenance_team_id=team.id
        )
        request = self.env["maintenance.request"].browse(request.id)
        if stage_xml_id != "maintenance.stage_0":
            request.with_user(self.viewer).write({"user_id": self.viewer.id})
            request.with_user(self.viewer).write(
                {"stage_id": self.env.ref(stage_xml_id).id}
            )
        if flagged:
            request.sudo().write({"last_supplier_message_at": "2026-10-01 08:00:00"})
        return request

    def _search(self, domain, team):
        return self.env["maintenance.request"].with_user(self.viewer).search(
            safe_eval(domain, {"active_id": team.id})
        )

    def _opened(self, team, method):
        action = getattr(
            team.with_user(self.viewer).with_context(request_bucket="supplier_message"),
            method,
        )()
        return self._search(action["domain"], team)

    def test_queue_counts_open_flagged_requests(self):
        active = self._request(self.vast_user, self.vast, "stage_3")
        waiting = self._request(self.vast_user, self.vast, "stage_0")
        performed = self._request(self.vast_user, self.vast, "stage_5")
        self._request(self.vast_user, self.vast, "stage_6")
        archived = self._request(self.vast_user, self.vast, "stage_3")
        archived.archive = True
        acked = self._request(self.vast_user, self.vast, "stage_3")
        acked.sudo().write({"supplier_dialog_ack_at": "2026-10-01 09:00:00"})
        self._request(self.vast_user, self.vast, "stage_3", flagged=False)
        self._request(self.vast_user, self.ost, "stage_3")
        self.env.invalidate_all()

        self.assertEqual(self.vast.with_user(self.viewer).supplier_message_request_count, 3)
        self.assertEqual(
            self._opened(self.vast, "action_open_queue_requests"),
            active | waiting | performed,
        )

    def test_ordered_counts_what_sits_with_another_team(self):
        at_ost = self._request(self.vast_user, self.ost, "stage_1")
        at_ost_performed = self._request(self.vast_user, self.ost, "stage_5")
        self._request(self.vast_user, self.ost, "stage_6")
        self._request(self.vast_user, self.ost, "stage_1", flagged=False)
        self._request(self.vast_user, self.vast, "stage_1")  # own queue
        at_vast = self._request(self.ost_user, self.vast, "stage_1")
        self.env.invalidate_all()

        self.assertEqual(self.vast.with_user(self.viewer).ordered_supplier_message_count, 2)
        self.assertEqual(self.ost.with_user(self.viewer).ordered_supplier_message_count, 1)
        self.assertEqual(
            self._opened(self.vast, "action_open_ordered_requests"),
            at_ost | at_ost_performed,
        )
        self.assertEqual(
            self._opened(self.ost, "action_open_ordered_requests"), at_vast
        )

    def test_contractor_team_counts_its_queue(self):
        flagged = self._request(self.vast_user, self.contractor, "stage_1")
        self.env.invalidate_all()
        team = self.contractor.with_user(self.viewer)
        self.assertEqual(team.supplier_message_request_count, 1)
        self.assertEqual(team.ordered_supplier_message_count, 0)
        self.assertEqual(
            self._opened(self.contractor, "action_open_queue_requests"), flagged
        )

    def test_actions_are_records_whose_domain_finds_the_counted(self):
        self._request(self.vast_user, self.ost, "stage_3")
        self._request(self.ost_user, self.vast, "stage_5")
        self._request(self.vast_user, self.vast, "stage_1")
        self._request(self.vast_user, self.contractor, "stage_1")
        self.env.invalidate_all()
        for block, field, path in (
            ("queue", "supplier_message_request_count", "team-queue-supplier-message"),
            ("ordered", "ordered_supplier_message_count", "team-orders-supplier-message"),
        ):
            action = self.env.ref(
                f"onecore_maintenance_extension.action_team_{block}_supplier_message"
            )
            self.assertEqual(action.path, path)
            for team in self.vast | self.ost | self.contractor:
                with self.subTest(block=block, team=team.name):
                    self.assertEqual(
                        len(self._search(action.domain, team)),
                        team.with_user(self.viewer)[field],
                    )
            opened = getattr(
                self.vast.with_context(request_bucket="supplier_message"),
                f"action_open_{block}_requests",
            )()
            self.assertEqual(opened["id"], action.id)

    def test_opened_lists_are_titled_after_the_number(self):
        queue = self.vast.with_context(
            request_bucket="supplier_message"
        ).action_open_queue_requests()
        ordered = self.vast.with_context(
            request_bucket="supplier_message"
        ).action_open_ordered_requests()
        self.assertEqual(
            queue["display_name"], "Väst leverantör (test): Meddelande från leverantör"
        )
        self.assertEqual(
            ordered["display_name"],
            "Väst leverantör (test): Beställda, meddelande från leverantör",
        )

    def test_card_bucket_supplier_message(self):
        queue = self._request(self.vast_user, self.vast, "stage_3")
        ordered = self._request(self.vast_user, self.ost, "stage_3")
        self._request(self.vast_user, self.ost, "stage_6")
        self._request(self.vast_user, self.ost, "stage_3", flagged=False)
        self.env.invalidate_all()
        Request = self.env["maintenance.request"].with_user(self.viewer)
        self.assertEqual(
            Request.search(
                [
                    ("maintenance_team_id", "=", self.vast.id),
                    ("card_bucket", "=", "queue:supplier_message"),
                ]
            ),
            queue,
        )
        self.assertEqual(
            Request.search(
                [
                    ("maintenance_team_id", "=", self.ost.id),
                    ("card_bucket", "=", "ordered:supplier_message"),
                ]
            ),
            ordered,
        )


@tagged("onecore")
class TestMaintenanceTeamCardOpenGroups(TransactionCase):
    """The groups that arrive with their rows when a card number opens."""

    def setUp(self):
        super().setUp()
        self.vast_user = create_internal_user(
            self.env, ad_office_location="Testavdelning Utfälld Väst"
        )
        self.vast = create_maintenance_team(
            self.env, name="Väst utfälld (test)", member_ids=[(4, self.vast_user.id)]
        )
        self.ost = create_maintenance_team(self.env, name="Öst utfälld (test)")
        self.viewer = create_internal_user(self.env)

    def _request(self, team, resource=None):
        """A request ordered by the Väst user and sitting with ``team``,
        waiting unless ``resource`` is assigned."""
        request = create_maintenance_request(
            self.env(user=self.vast_user), maintenance_team_id=team.id
        )
        # Re-browsed: the recordset from create() carries creating_records.
        request = self.env["maintenance.request"].browse(request.id)
        if resource:
            request.with_user(self.viewer).write({"user_id": resource.id})
        self.env.invalidate_all()
        return request

    def _action(self, name, team):
        """The domain and context of a card action, evaluated for ``team``."""
        action = self.env.ref(f"onecore_maintenance_extension.{name}")
        values = {"active_id": team.id}
        return safe_eval(action.domain, values), safe_eval(action.context, values)

    def _groups(self, domain, context, auto_unfold=True, opening_info=None):
        """The groups as the list loads them: {group value or False: group}."""
        groupby = context["group_by"][0]
        result = (
            self.env["maintenance.request"]
            .with_user(self.viewer)
            .with_context(read_group_expand=True, **context)
            .web_read_group(
                domain,
                [groupby],
                auto_unfold=auto_unfold,
                opening_info=opening_info,
                unfold_read_specification={"id": {}},
            )
        )
        return {
            group[groupby][0] if group[groupby] else False: group
            for group in result["groups"]
        }

    def _waiting_without_resource(self):
        """One unassigned request and the Väntar action that lists it, with the
        empty group checked to arrive open as the action is."""
        request = self._request(self.vast)
        domain, context = self._action("action_team_queue_waiting", self.vast)
        self.assertEqual(
            self._groups(domain, context)[False].get("__records"),
            [{"id": request.id}],
        )
        return domain, context

    def test_group_without_resource_is_open(self):
        self._waiting_without_resource()

    def test_group_without_resource_stays_folded_without_the_flag(self):
        domain, context = self._waiting_without_resource()
        del context["onecore_open_all_groups"]

        groups = self._groups(domain, context)

        self.assertNotIn("__records", groups[False])

    def test_group_the_user_folded_stays_folded(self):
        domain, context = self._waiting_without_resource()

        groups = self._groups(
            domain, context, opening_info=[{"value": False, "folded": True}]
        )

        self.assertNotIn("__records", groups[False])

    def test_group_without_resource_stays_folded_without_auto_unfold(self):
        domain, context = self._waiting_without_resource()

        groups = self._groups(domain, context, auto_unfold=False)

        self.assertNotIn("__records", groups[False])

    def test_more_than_ten_groups_all_open(self):
        expected = {}
        for _number in range(11):
            resource = create_internal_user(self.env)
            request = self._request(self.vast, resource=resource)
            expected[resource.id] = [{"id": request.id}]
        domain, context = self._action("action_team_queue_active", self.vast)

        groups = self._groups(domain, context)

        self.assertEqual(
            {value: group.get("__records") for value, group in groups.items()},
            expected,
        )

    def test_group_without_orderer_is_open(self):
        request = self._request(self.ost, resource=self.viewer)
        request.sudo().write({"owner_user_id": False})
        self.env.invalidate_all()
        domain, context = self._action("action_team_ordered_active", self.vast)

        groups = self._groups(domain, context)

        self.assertEqual(groups[False].get("__records"), [{"id": request.id}])


@tagged("onecore")
class TestEmptyGroupLabels(TransactionCase):
    """The names the empty group gets when a list is grouped."""

    def setUp(self):
        super().setUp()
        self.viewer = create_internal_user(self.env)
        self.Request = self.env["maintenance.request"].with_user(self.viewer)

    def _field_attributes(self, field_names):
        return self.Request.fields_get(
            field_names, attributes=self.Request._get_view_field_attributes()
        )

    def test_empty_group_names(self):
        expected = {
            "user_id": "Ej tilldelad",
            "owner_user_id": "Ingen beställare",
            "kvv_area_code": "Inget område",
        }
        fields_info = self._field_attributes(list(expected))
        for name, label in expected.items():
            with self.subTest(field=name):
                self.assertEqual(fields_info[name]["falsy_value_label"], label)

    def test_team_card_list_carries_the_resource_label(self):
        card_view = self.env.ref(
            "onecore_maintenance_extension.maintenance_request_list_team_card"
        )
        views = self.Request.get_views([(card_view.id, "list")])
        user_field = views["models"]["maintenance.request"]["fields"]["user_id"]
        self.assertEqual(user_field["falsy_value_label"], "Ej tilldelad")

    def test_other_groupings_keep_the_default_empty_name(self):
        names = [
            "maintenance_team_id",
            "maintenance_request_category_id",
            "stage_id",
            "cost_center_name",
            "estate",
            "ordering_department",
            "priority_label",
        ]
        fields_info = self._field_attributes(names)
        for name in names:
            with self.subTest(field=name):
                self.assertIn(name, fields_info)
                self.assertIsNone(fields_info[name].get("falsy_value_label"))
