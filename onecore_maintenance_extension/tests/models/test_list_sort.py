"""Every column in the ärende list sorts on what it shows.

Text sorts in Swedish order (A–Ö whatever the case, Å Ä Ö after Z), Prioritet
from most to least urgent, and ärenden with the same value follow the standard
order. The records are created in reverse of the expected order.
"""
from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.tests import tagged
from odoo.tests.common import TransactionCase
from odoo.tools import SQL

from ...models.constants import PRIORITY_CUSTOM
from ..utils.test_utils import (
    create_external_contractor_user,
    create_internal_user,
    create_maintenance_request,
    create_maintenance_team,
    create_rental_property_option,
    create_tenant,
)

SQL_COLLATION_PATH = (
    "odoo.addons.onecore_maintenance_extension.models.utils.sql_collation"
)

USER_NAMES_IN_ORDER = ["anna", "Bertil", "Åke", "Ärla", "Örjan"]


@tagged("onecore")
class TestListSort(TransactionCase):
    def setUp(self):
        super().setUp()
        # The default test user (root) is a contractor.
        self.user = create_internal_user(self.env)
        self.user_env = self.env(user=self.user)

    def _request(self, **kwargs):
        return create_maintenance_request(self.user_env, **kwargs)

    def _sorted(self, requests, order, user=None):
        return (
            self.env["maintenance.request"]
            .with_user(user or self.user)
            .search([("id", "in", [r.id for r in requests])], order=order)
        )

    def _values(self, requests, order, value, user=None):
        """The shown value of each request, in the order the search returns."""
        return [value(r) for r in self._sorted(requests, order, user=user)]

    def _web_ids(self, requests, **kwargs):
        result = self.user_env["maintenance.request"].web_search_read(
            [("id", "in", [r.id for r in requests])], {"id": {}}, **kwargs
        )
        return [row["id"] for row in result["records"]]

    def _sortable(self, names):
        described = self.user_env["maintenance.request"].fields_get(
            names, ["sortable"]
        )
        return {name: described[name]["sortable"] for name in names}

    def _teams(self, names, **kwargs):
        return [
            create_maintenance_team(self.env, name=name, **kwargs) for name in names
        ]

    def _users(self):
        """The users in reverse of their Swedish order."""
        return [
            create_internal_user(self.env, name=name)
            for name in reversed(USER_NAMES_IN_ORDER)
        ]

    def _tenant_request(self, name):
        return self._request(tenant_id=create_tenant(self.env, name=name).id)

    # ------------------------------------------------------------------
    # The Swedish collation
    # ------------------------------------------------------------------
    def test_collation_exists_for_the_swedish_collation(self):
        from ...models.utils.sql_collation import collation_exists

        self.assertIs(collation_exists(self.env.cr, "sv_natural"), True)

    def test_collation_exists_is_false_for_an_unknown_collation(self):
        from ...models.utils.sql_collation import collation_exists

        self.assertIs(collation_exists(self.env.cr, "no_such_collation"), False)

    def test_collate_if_available_leaves_the_expression_without_the_collation(self):
        from ...models.utils.sql_collation import collate_if_available

        sql = collate_if_available(self.env.cr, SQL("x"), "no_such_collation")

        self.assertEqual(sql.code, "x")

    def test_collate_if_available_adds_the_swedish_collation(self):
        from ...models.utils.sql_collation import collate_if_available

        sql = collate_if_available(self.env.cr, SQL("x"), "sv_natural")

        self.assertTrue(sql.code.endswith('COLLATE "sv_natural"'), sql.code)

    # ------------------------------------------------------------------
    # Many2one columns
    # ------------------------------------------------------------------
    def test_resource_group_sorts_by_name_and_other_orders_stay(self):
        teams = self._teams(["Östra", "Ängen", "Åsen", "Zeta", "alfa"])
        requests = [self._request(maintenance_team_id=team.id) for team in teams]
        expected = ["alfa", "Zeta", "Åsen", "Ängen", "Östra"]

        def team_name(request):
            return request.maintenance_team_id.name

        self.assertEqual(
            self._values(requests, "maintenance_team_id", team_name), expected
        )
        self.assertEqual(
            self._values(requests, "maintenance_team_id desc", team_name),
            expected[::-1],
        )
        # The resource group cards are in name order too.
        team_ids = [team.id for team in teams]
        self.assertEqual(
            self.user_env["maintenance.team"].search([("id", "in", team_ids)]).ids,
            team_ids[::-1],
        )
        # Status keeps the order of the stages.
        assigned = self._request(user_id=self.user.id)
        unassigned = self._request()
        self.assertEqual(
            self._values([assigned, unassigned], "stage_id", lambda r: r.stage_id),
            [
                self.env.ref("maintenance.stage_0"),
                self.env.ref("maintenance.stage_1"),
            ],
        )

    def test_resource_group_lists_are_in_swedish_name_order(self):
        # "Zeta" comes twice: equal names keep the older group first.
        teams = self._teams(
            [
                f"{name} (sortering)"
                for name in ("Östra", "Ängen", "Åsen", "Zeta", "alfa", "Zeta")
            ]
        )
        ostra, angen, asen, zeta, alfa, newer_zeta = [team.id for team in teams]
        expected = [alfa, zeta, newer_zeta, asen, angen, ostra]
        ids = [team.id for team in teams]
        requests = [self._request(maintenance_team_id=team_id) for team_id in ids]
        Team = self.user_env["maintenance.team"]

        with self.subTest("name_search"):
            found = Team.name_search("(sortering)")
            self.assertEqual([team_id for team_id, _name in found], expected)
        with self.subTest("web_search_read"):
            result = Team.web_search_read([("id", "in", ids)], {"id": {}})
            self.assertEqual([row["id"] for row in result["records"]], expected)
        with self.subTest("web_read_group"):
            result = self.user_env["maintenance.request"].web_read_group(
                [("id", "in", [r.id for r in requests])],
                ["maintenance_team_id"],
                auto_unfold=True,
                unfold_read_specification={"id": {}},
            )
            # By name: grouped queries leave the order of equal names open.
            names = {team.id: team.name for team in teams}
            self.assertEqual(
                [group["maintenance_team_id"][1] for group in result["groups"]],
                [names[team_id] for team_id in expected],
            )

    def test_category_sorts_by_name(self):
        categories = [
            self.env["maintenance.request.category"].create({"name": name})
            for name in ("Övrigt", "El", "bad", "Avlopp")
        ]
        requests = [
            self._request(maintenance_request_category_id=category.id)
            for category in categories
        ]

        self.assertEqual(
            self._values(
                requests,
                "maintenance_request_category_id",
                lambda r: r.maintenance_request_category_id.name,
            ),
            ["Avlopp", "bad", "El", "Övrigt"],
        )

    def test_rental_property_sorts_by_name_with_empty_last(self):
        requests = [self._request()]
        for name in ("406-028-02-0201", "106-001-01-0101"):
            option = create_rental_property_option(self.user_env, name=name)
            requests.append(
                self._request(
                    space_caption="Lägenhet", rental_property_option_id=option.id
                )
            )

        self.assertEqual(
            self._values(
                requests, "rental_property_id", lambda r: r.rental_property_id.name
            ),
            ["106-001-01-0101", "406-028-02-0201", False],
        )

    def test_resource_sorts_by_name_with_unassigned_last(self):
        requests = [self._request()]
        requests += [self._request(user_id=user.id) for user in self._users()]

        self.assertEqual(
            self._values(requests, "user_id", lambda r: r.user_id.name),
            USER_NAMES_IN_ORDER + [False],
        )

    def test_orderer_sorts_by_name_with_empty_last(self):
        without_orderer = self._request()
        without_orderer.sudo().write({"owner_user_id": False})
        requests = [without_orderer]
        for user in self._users():
            request = self._request()
            request.sudo().write({"owner_user_id": user.id})
            requests.append(request)

        self.assertEqual(
            self._values(requests, "owner_user_id", lambda r: r.owner_user_id.name),
            USER_NAMES_IN_ORDER + [False],
        )

    def test_list_grouped_by_resource_orders_the_groups_by_name(self):
        requests = [self._request()]
        requests += [self._request(user_id=user.id) for user in self._users()]

        result = self.user_env["maintenance.request"].web_read_group(
            [("id", "in", [r.id for r in requests])],
            ["user_id"],
            auto_unfold=True,
            unfold_read_specification={"id": {}},
        )

        users = self.env["res.users"]
        self.assertEqual(
            [
                group["user_id"] and users.browse(group["user_id"][0]).name
                for group in result["groups"]
            ],
            USER_NAMES_IN_ORDER + [False],
        )

    def test_sort_works_without_the_swedish_collation(self):
        teams = self._teams(["Cesar", "Beta"])
        users = [
            create_internal_user(self.env, name=name) for name in ("Cesar", "Beta")
        ]
        requests = [
            self._request(maintenance_team_id=team.id, user_id=user.id)
            for team, user in zip(teams, users)
        ]

        with patch(
            f"{SQL_COLLATION_PATH}.collation_exists", return_value=False
        ) as exists:
            by_team = self._values(
                requests, "maintenance_team_id", lambda r: r.maintenance_team_id.name
            )
            by_user = self._values(requests, "user_id", lambda r: r.user_id.name)

        exists.assert_called()
        self.assertEqual(by_team, ["Beta", "Cesar"])
        self.assertEqual(by_user, ["Beta", "Cesar"])

    def test_contractor_sorts_by_resource_and_resource_group(self):
        contractor = create_external_contractor_user(self.env)
        teams = self._teams(["Ängen", "Åsen"], member_ids=[(4, contractor.id)])
        users = [
            create_internal_user(self.env, name=name) for name in ("Ängla", "Åsa")
        ]
        requests = [
            self._request(maintenance_team_id=team.id, user_id=user.id)
            for team, user in zip(teams, users)
        ]

        self.assertEqual(
            self._values(
                requests, "user_id", lambda r: r.user_id.name, user=contractor
            ),
            ["Åsa", "Ängla"],
        )
        self.assertEqual(
            self._values(
                requests,
                "maintenance_team_id",
                lambda r: r.maintenance_team_id.name,
                user=contractor,
            ),
            ["Åsen", "Ängen"],
        )

    # ------------------------------------------------------------------
    # Prioritet
    # ------------------------------------------------------------------
    def test_priority_sorts_from_most_to_least_urgent(self):
        requests = [
            self._request(priority_expanded=False),
            self._request(priority_expanded=PRIORITY_CUSTOM, priority_weeks=2),
            self._request(priority_expanded="7"),
            self._request(priority_expanded="1"),
            self._request(priority_expanded="0"),
        ]
        expected = ["Akut", "1 dag", "7 dagar", "2 veckor", False]

        def label(request):
            return request.priority_label

        self.assertEqual(self._values(requests, "priority_label", label), expected)
        self.assertEqual(
            self._values(requests, "priority_label desc", label), expected[::-1]
        )

    # ------------------------------------------------------------------
    # Distrikt, Kvartersvärdsområde, Kvartersvärd
    # ------------------------------------------------------------------
    def _kvv_areas(self, responsible_by_code):
        self.env["maintenance.kvv.area"].sudo().create(
            [
                {"code": code, "responsible_name": name}
                for code, name in responsible_by_code.items()
            ]
        )

    def test_district_and_steward_columns_are_sortable(self):
        names = [
            "cost_center_display",
            "kvv_area_display",
            "kvv_area_responsible",
            "priority_label",
            "maintenance_team_id",
        ]

        self.assertEqual(self._sortable(names), dict.fromkeys(names, True))

    def test_district_sorts_on_code_and_name_with_empty_last(self):
        requests = [
            self._request(),
            self._request(cost_center_code="61140", cost_center_name="Distrikt Väst"),
            self._request(cost_center_code="61110", cost_center_name="Distrikt Mitt"),
        ]
        expected = ["61110 - Distrikt Mitt", "61140 - Distrikt Väst", False]

        def district(request):
            return request.cost_center_display

        self.assertEqual(
            self._values(requests, "cost_center_display", district), expected
        )
        self.assertEqual(
            self._values(requests, "cost_center_display desc", district),
            expected[::-1],
        )

    def test_kvv_area_sorts_on_the_shown_code_or_name(self):
        requests = [
            self._request(),
            # Without a code the column shows the name.
            self._request(kvv_area_name="Centrum"),
            self._request(kvv_area_code="61112"),
            self._request(kvv_area_code="61111"),
        ]

        self.assertEqual(
            self._values(
                requests, "kvv_area_display", lambda r: r.kvv_area_display
            ),
            ["61111", "61112", "Centrum", False],
        )

    def test_kvv_responsible_sorts_by_name_with_the_unnamed_last(self):
        self._kvv_areas(
            {"61111": "Östen", "61112": "Anna", "61113": False, "61114": "Zorro"}
        )
        requests = [
            self._request(kvv_area_code=code)
            # 61199 has no master row.
            for code in ("61199", "61113", "61111", "61114", "61112")
        ]

        codes = self._values(
            requests, "kvv_area_responsible", lambda r: r.kvv_area_code
        )

        self.assertEqual(codes[:3], ["61112", "61114", "61111"])
        self.assertEqual(sorted(codes[3:]), ["61113", "61199"])

    def test_contractor_sorts_by_kvv_responsible(self):
        contractor = create_external_contractor_user(self.env)
        (team,) = self._teams(["Entreprenad"], member_ids=[(4, contractor.id)])
        self._kvv_areas({"61111": "Östen", "61112": "Anna"})
        requests = [
            self._request(maintenance_team_id=team.id, kvv_area_code=code)
            for code in ("61111", "61112")
        ]

        self.assertEqual(
            self._values(
                requests,
                "kvv_area_responsible",
                lambda r: r.kvv_area_code,
                user=contractor,
            ),
            ["61112", "61111"],
        )

    # ------------------------------------------------------------------
    # Text and Selection columns
    # ------------------------------------------------------------------
    def test_title_sorts_in_swedish_order(self):
        requests = [
            self._request(name=name)
            for name in ("Östra", "Ängen", "Åsen", "Zeta", "alfa")
        ]
        expected = ["alfa", "Zeta", "Åsen", "Ängen", "Östra"]

        def title(request):
            return request.name

        self.assertEqual(self._values(requests, "name", title), expected)
        self.assertEqual(self._values(requests, "name desc", title), expected[::-1])

    def test_tenant_name_sorts_in_swedish_order_with_no_tenant_last(self):
        requests = [self._request()]
        requests += [
            self._tenant_request(name)
            for name in ("Örjan", "Åke", "Zorro", "bertil", "Anna")
        ]

        self.assertEqual(
            self._values(requests, "tenant_name", lambda r: r.tenant_name),
            ["Anna", "bertil", "Zorro", "Åke", "Örjan", False],
        )
        # The tenant columns stay sortable; a computed link does not become so.
        self.assertEqual(
            self._sortable(
                [
                    "tenant_name",
                    "phone_number",
                    "email_address",
                    "contact_code",
                    "customer_card_url",
                ]
            ),
            {
                "tenant_name": True,
                "phone_number": True,
                "email_address": True,
                "contact_code": True,
                "customer_card_url": False,
            },
        )

    def test_ordering_department_sorts_in_swedish_order(self):
        requests = []
        for department in ("Mina sidor", "distrikt Öst", "Distrikt Väst"):
            request = self._request()
            request.sudo().write({"ordering_department": department})
            requests.append(request)

        self.assertEqual(
            self._values(
                requests, "ordering_department", lambda r: r.ordering_department
            ),
            ["Distrikt Väst", "distrikt Öst", "Mina sidor"],
        )

    def test_estate_sorts_in_swedish_order(self):
        requests = [
            self._request(
                space_caption="Lägenhet",
                rental_property_option_id=create_rental_property_option(
                    self.user_env, estate=estate
                ).id,
            )
            for estate in ("Östra Lugnet 1", "Åsen 2", "Zinken 4", "alby 3")
        ]

        self.assertEqual(
            self._values(requests, "estate", lambda r: r.estate),
            ["alby 3", "Zinken 4", "Åsen 2", "Östra Lugnet 1"],
        )

    def test_pet_sorts_in_swedish_order_and_space_keeps_it(self):
        requests = [
            self._request(pet=pet) for pet in ("Ödla", "Zebra", "hund", "Katt")
        ]

        self.assertEqual(
            self._values(requests, "pet", lambda r: r.pet),
            ["hund", "Katt", "Zebra", "Ödla"],
        )
        # The place check refuses these Utrymmen without a place, so the
        # ärenden get them after they are created.
        for request, space in zip(requests, ("Övrigt", "Tvättstuga", "Lägenhet")):
            request.sudo().write({"space_caption": space})
        self.assertEqual(
            self._values(requests[:3], "space_caption", lambda r: r.space_caption),
            ["Lägenhet", "Tvättstuga", "Övrigt"],
        )

    # ------------------------------------------------------------------
    # Equal values
    # ------------------------------------------------------------------
    def test_list_breaks_ties_with_the_standard_order(self):
        (team,) = self._teams(["Samma"])
        older, newer, with_message = [
            self._request(maintenance_team_id=team.id) for _ in range(3)
        ]
        today = fields.Date.context_today(older)
        older.request_date = today - timedelta(days=1)
        newer.request_date = today
        with_message.request_date = today - timedelta(days=2)
        with_message.sudo().write({"last_customer_message_at": "2026-09-30 08:00:00"})
        requests = [older, newer, with_message]
        standard = [with_message.id, newer.id, older.id]

        self.assertEqual(
            self._web_ids(requests, order="maintenance_team_id ASC"), standard
        )
        # With no column chosen the standard order applies as before.
        self.assertEqual(self._web_ids(requests), standard)

    def test_list_puts_the_newest_first_among_otherwise_equal_arenden(self):
        (team,) = self._teams(["Samma"])
        first, second, third = [
            self._request(maintenance_team_id=team.id) for _ in range(3)
        ]

        self.assertEqual(
            self._web_ids([first, second, third], order="maintenance_team_id ASC"),
            [third.id, second.id, first.id],
        )
