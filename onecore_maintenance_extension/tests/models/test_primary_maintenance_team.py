"""Huvudgrupp: the one resource group a person who is in several counts on.

Covers the field and its server-side check on res.users, the admin form, the
orderer's group (MaintenanceStageManager.resolve_orderer_teams) that
Återsänd hands back to, and the Bevakning numbers on the group cards, which
count what the group's members ordered on each member's Huvudgrupp.
"""
from lxml import etree
from odoo.exceptions import ValidationError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase
from odoo.tools.safe_eval import safe_eval

from ..utils.test_utils import (
    create_external_contractor_user,
    create_internal_user,
    create_maintenance_request,
    create_maintenance_team,
)
from ...models.services.maintenance_workflow_service import MaintenanceStageManager

ATERSAND = "onecore_maintenance_extension.stage_atersand"
ORDERED_FIELDS = {
    "active": "ordered_active_count",
    "performed": "ordered_performed_count",
    "new_info": "ordered_new_info_count",
    "supplier_message": "ordered_supplier_message_count",
}
FORMEDLAT = "Förmedlat av Kundcenter"


class PrimaryTeamFixture:
    def setUp(self):
        super().setUp()
        # Created in this order: A has the lowest id of the groups below.
        self.team_a = create_maintenance_team(self.env, name="Huvud A (test)")
        self.team_b = create_maintenance_team(self.env, name="Huvud B (test)")
        self.team_c = create_maintenance_team(self.env, name="Huvud C (test)")
        # Has a higher id than A and B.
        self.team_0 = create_maintenance_team(self.env, name="0 Huvud (test)")
        self.multi = create_internal_user(
            self.env, ad_office_location="Testenhet Multi"
        )
        self.team_a.member_ids = [(4, self.multi.id)]
        self.team_b.member_ids = [(4, self.multi.id)]
        self.viewer = create_internal_user(self.env)

    def _resolve(self, *users):
        return MaintenanceStageManager(self.env).resolve_orderer_teams(
            self.env["res.users"].concat(*users)
        )


@tagged("onecore")
class TestPrimaryMaintenanceTeamField(PrimaryTeamFixture, TransactionCase):
    def test_group_the_user_is_not_in_is_refused(self):
        with self.assertRaises(ValidationError) as ctx:
            self.multi.primary_maintenance_team_id = self.team_c
        self.assertIn(self.multi.name, str(ctx.exception))
        self.assertIn("Huvud C (test)", str(ctx.exception))

    def test_group_the_user_is_not_in_is_refused_on_create(self):
        with self.assertRaises(ValidationError) as ctx:
            create_internal_user(self.env, primary_maintenance_team_id=self.team_c.id)
        self.assertIn("Huvud C (test)", str(ctx.exception))

    def test_multi_record_write_is_refused_when_one_user_is_not_in_the_group(self):
        other = create_internal_user(self.env)
        with self.assertRaises(ValidationError) as ctx:
            (self.multi | other).write({"primary_maintenance_team_id": self.team_b.id})
        self.assertIn(other.name, str(ctx.exception))
        self.assertIn("Huvud B (test)", str(ctx.exception))

    def test_own_group_is_saved(self):
        self.multi.primary_maintenance_team_id = self.team_b
        self.multi.invalidate_recordset()
        self.assertEqual(self.multi.primary_maintenance_team_id, self.team_b)

    def test_no_group_is_allowed(self):
        self.multi.primary_maintenance_team_id = self.team_b
        self.multi.primary_maintenance_team_id = False
        self.assertFalse(self.multi.primary_maintenance_team_id)

    def test_form_shows_the_field_after_the_department_with_own_groups_only(self):
        arch = self.env["res.users"].get_views([(self.env.ref("base.view_users_form").id, "form")])["views"]["form"]["arch"]
        root = etree.fromstring(arch)
        names = [node.get("name") for node in root.iter("field")]
        self.assertIn("primary_maintenance_team_id", names)
        self.assertLess(
            names.index("ad_office_location"),
            names.index("primary_maintenance_team_id"),
        )
        node = root.xpath("//field[@name='primary_maintenance_team_id']")[0]
        self.assertIn("member_ids", node.get("domain"))
        self.assertIn("create", node.get("options"))


@tagged("onecore")
class TestResolveOrdererTeams(PrimaryTeamFixture, TransactionCase):
    def test_nobody_in_a_group_resolves_to_nothing(self):
        loner = create_internal_user(self.env)
        self.assertEqual(self._resolve(loner), {})
        self.assertEqual(self._resolve(), {})

    def test_many_users_resolve_together(self):
        other = create_internal_user(self.env)
        self.team_c.member_ids = [(4, other.id)]
        loner = create_internal_user(self.env)
        self.assertEqual(
            self._resolve(self.multi, other, loner),
            {self.multi.id: self.team_a, other.id: self.team_c},
        )


@tagged("onecore")
class TestAtersandGoesToHuvudgrupp(PrimaryTeamFixture, TransactionCase):
    def setUp(self):
        super().setUp()
        self.contractor = create_external_contractor_user(self.env)
        self.contractor_team = create_maintenance_team(
            self.env,
            name="Entreprenör Huvud (test)",
            member_ids=[(4, self.contractor.id)],
        )
        self.stage_atersand = self.env.ref(ATERSAND)

    def _returnable(self):
        return create_maintenance_request(
            self.env,
            maintenance_team_id=self.contractor_team.id,
            owner_user_id=self.multi.id,
            stage_id=self.env.ref("maintenance.stage_3").id,
            user_id=self.contractor.id,
        )

    def _return(self, request):
        request.write({"stage_id": self.stage_atersand.id})
        return request.maintenance_team_id

    def test_returned_to_the_huvudgrupp(self):
        self.multi.primary_maintenance_team_id = self.team_b
        self.assertEqual(self._return(self._returnable()), self.team_b)

    def test_returned_to_the_lowest_id_after_leaving_the_huvudgrupp(self):
        self.multi.primary_maintenance_team_id = self.team_b
        self.team_b.member_ids = [(3, self.multi.id)]
        self.assertEqual(self._return(self._returnable()), self.team_a)

    def test_returned_to_the_lowest_id_not_the_first_name_without_huvudgrupp(self):
        # "0 Huvud" comes first by name and has a higher id than A and B.
        self.team_0.member_ids = [(4, self.multi.id)]
        self.assertEqual(self._return(self._returnable()), self.team_a)

    def test_returned_to_the_lowest_id_when_the_huvudgrupp_is_archived(self):
        self.multi.primary_maintenance_team_id = self.team_b
        self.team_b.active = False
        self.assertEqual(self._return(self._returnable()), self.team_a)

    def test_archived_orderer_still_in_a_group_gets_it_back(self):
        request = self._returnable()
        self.multi.primary_maintenance_team_id = self.team_b
        self.multi.active = False
        self.assertEqual(self._return(request), self.team_b)

    def test_preview_names_the_huvudgrupp(self):
        self.multi.primary_maintenance_team_id = self.team_b
        request = self._returnable()
        self.assertEqual(
            request.preview_atersand_team(self.stage_atersand.id), self.team_b.name
        )

    def test_handlaggare_returns_it_to_the_huvudgrupp(self):
        handlaggare = create_internal_user(self.env)
        self.multi.primary_maintenance_team_id = self.team_b
        request = self._returnable()

        request.with_user(handlaggare).write({"stage_id": self.stage_atersand.id})

        self.assertEqual(request.maintenance_team_id, self.team_b)
        self.assertEqual(request.stage_id, self.stage_atersand)
        self.assertFalse(request.user_id)

    def test_contractor_returns_it_to_the_huvudgrupp(self):
        self.multi.primary_maintenance_team_id = self.team_b
        request = self._returnable()

        request.with_user(self.contractor).write({"stage_id": self.stage_atersand.id})

        self.assertEqual(request.maintenance_team_id, self.team_b)
        self.assertFalse(request.user_id)

    def test_preview_as_handlaggare_outside_the_groups_names_the_huvudgrupp(self):
        handlaggare = create_internal_user(self.env)
        self.multi.primary_maintenance_team_id = self.team_b
        request = self._returnable().with_user(handlaggare)

        self.assertEqual(
            request.preview_atersand_team(self.stage_atersand.id), "Huvud B (test)"
        )

    def test_preview_as_contractor_names_the_lowest_id_without_huvudgrupp(self):
        request = self._returnable().with_user(self.contractor)

        self.assertEqual(
            request.preview_atersand_team(self.stage_atersand.id), "Huvud A (test)"
        )


@tagged("onecore")
class TestBevakningCountsMembersOrders(PrimaryTeamFixture, TransactionCase):
    """Bevakning on a card is what the group's members ordered, wherever the
    ärende sits, on each member's Huvudgrupp."""

    def setUp(self):
        super().setUp()
        self.contractor_team = create_maintenance_team(
            self.env, name="Entreprenör Bevakning (test)"
        )
        self.nothing = self.env["maintenance.request"]

    def _order(self, orderer, team=None, **vals):
        """An ärende ordered by ``orderer`` that sits with ``team``, assigned
        so that it is Resurs tilldelad."""
        request = create_maintenance_request(
            self.env(user=orderer),
            maintenance_team_id=(team or self.contractor_team).id,
            **vals,
        )
        request = self.env["maintenance.request"].browse(request.id)
        request.with_user(self.viewer).write({"user_id": self.viewer.id})
        return request

    def _count(self, team, bucket="active"):
        self.env.invalidate_all()
        return team.with_user(self.viewer)[ORDERED_FIELDS[bucket]]

    def _listed(self, team, bucket="active"):
        action = self.env.ref(
            f"onecore_maintenance_extension.action_team_ordered_{bucket}"
        )
        return (
            self.env["maintenance.request"]
            .with_user(self.viewer)
            .search(safe_eval(action.domain, {"active_id": team.id}))
        )

    def _agree(self, team, expected):
        """The number and the list it opens both hold ``expected``."""
        self.assertEqual(self._listed(team), expected)
        self.assertEqual(self._count(team), len(expected))

    def test_member_with_another_ad_unit_is_counted(self):
        member = create_internal_user(self.env, ad_office_location="Annan enhet X")
        self.team_c.member_ids = [(4, member.id)]
        request = self._order(member)
        # The unit stamped on the ärende is no longer the member's own.
        request.sudo().write({"ordering_department": "Tidigare enhet X"})
        self._agree(self.team_c, request)

    def test_colleague_in_the_same_ad_unit_outside_the_group_is_not_counted(self):
        member = create_internal_user(self.env, ad_office_location="Delad enhet Y")
        colleague = create_internal_user(self.env, ad_office_location="Delad enhet Y")
        self.team_c.member_ids = [(4, member.id)]
        mine = self._order(member)
        self._order(colleague)
        self._agree(self.team_c, mine)

    def test_member_whose_ad_unit_is_pending_is_counted(self):
        # Linked to Keycloak: the unit arrives at the next SSO login.
        member = create_internal_user(self.env, oauth_uid="kc-bevakning-pending")
        self.team_c.member_ids = [(4, member.id)]
        request = self._order(member)
        self.assertFalse(request.ordering_department)
        self._agree(self.team_c, request)

    def test_unstamped_request_the_backfill_gave_up_on_is_not_counted(self):
        member = create_internal_user(self.env, oauth_uid="kc-bevakning-gave-up")
        self.team_c.member_ids = [(4, member.id)]
        request = self._order(member)
        request.sudo().write({"ordering_backfilled_at": "2026-01-01 00:00:00"})
        self._agree(self.team_c, self.nothing)

    def test_inspection_created_by_the_integration_account_is_not_counted(self):
        """The integration account, if it were in a group, ordered nothing:
        a Besiktning ärende arrives as createInspectionWorkOrders sends it,
        with the account as owner and no department."""
        integration = create_internal_user(self.env, name="Integration Testsson")
        self.team_c.member_ids = [(4, integration.id)]
        core_env = self.env(user=integration)
        rental = core_env["maintenance.rental.property"].create(
            {
                "name": "705-022-04-0201",
                "rental_property_id": "705-022-04-0201",
                "property_type": "Lägenhet",
                "address": "Coregatan 4",
                "code": "0201",
                "area": "61",
                "entrance": "A",
                "floor": "2",
                "has_elevator": "Nej",
                "estate_code": "2201",
                "estate": "COREN 4",
                "building_code": "220",
                "building": "COREN",
            }
        )
        category = self.env["maintenance.request.category"].create(
            {"name": "Besiktning"}
        )
        request = core_env["maintenance.request"].create(
            {
                "name": f"Besiktning INS-1 – {self.contractor_team.name}",
                "space_caption": "Lägenhet",
                "description": "<p>Byt tätningslist</p>",
                "rental_property_id": str(rental.id),
                "maintenance_team_id": self.contractor_team.id,
                "maintenance_request_category_id": category.id,
                "priority_expanded": "7",
                "search_type": "rentalObjectId",
                "search_value": "705-022-04-0201",
            }
        )
        request = self.env["maintenance.request"].browse(request.id)
        self.assertEqual(request.creation_origin, "internal")
        self.assertEqual(request.owner_user_id, integration)
        self.assertFalse(request.ordering_department)
        self._agree(self.team_c, self.nothing)

        self.env["maintenance.request"]._cron_backfill_ordering_department()
        self.assertTrue(request.ordering_backfilled_at)
        self._agree(self.team_c, self.nothing)

    def test_kundcenter_member_counts_unstamped_requests_in_its_own_categories_only(self):
        kundcenter = self.env.ref("onecore_maintenance_extension.7")
        member = create_internal_user(self.env, oauth_uid="kc-bevakning-kundcenter")
        kundcenter.member_ids = [(4, member.id)]
        key_category = self.env["maintenance.request.category"].create(
            {"name": "Nyckel (Bevakning test)", "kundcenter_orders": True}
        )
        request = self._order(member, maintenance_request_category_id=key_category.id)
        self.assertFalse(request.ordering_department)
        self._agree(kundcenter, request)

        # Mediated by Kundcenter (has_real_orderer): not ordered by it.
        request.sudo().write(
            {
                "maintenance_request_category_id": self.env.ref(
                    "onecore_maintenance_extension.category_1"
                ).id
            }
        )
        self._agree(kundcenter, self.nothing)

    def test_archived_huvudgrupp_counts_on_the_lowest_id_active_group(self):
        self.multi.primary_maintenance_team_id = self.team_b
        request = self._order(self.multi)
        self._agree(self.team_b, request)

        self.team_b.active = False

        self._agree(self.team_a, request)
        self.assertEqual(self._count(self.team_b), 0)

    def test_archived_group_id_lists_and_counts_nothing(self):
        """ordered_by_team_id on an archived group matches no ärende, like its
        card number: nobody counts on an archived group."""
        member = create_internal_user(self.env, ad_office_location="Arkiv enhet V")
        self.team_c.member_ids = [(4, member.id)]
        request = self._order(member)
        self._agree(self.team_c, request)

        self.team_c.active = False

        self._agree(self.team_c, self.nothing)
        Request = self.env["maintenance.request"].with_user(self.viewer)
        self.assertIn(
            request, Request.search([("ordered_by_team_id", "!=", self.team_c.id)])
        )

    def test_multi_group_member_counts_on_the_huvudgrupp_only(self):
        self.multi.primary_maintenance_team_id = self.team_b
        request = self._order(self.multi)
        self._agree(self.team_b, request)
        self._agree(self.team_a, self.nothing)

    def test_multi_group_member_without_huvudgrupp_counts_on_the_lowest_id(self):
        request = self._order(self.multi)
        self._agree(self.team_a, request)
        self._agree(self.team_b, self.nothing)

        # "0 Huvud" comes first by name but has a higher id.
        self.team_0.member_ids = [(4, self.multi.id)]
        self._agree(self.team_a, request)
        self._agree(self.team_0, self.nothing)

    def test_ordered_from_the_huvudgrupp_itself_is_in_its_queue_not_bevakning(self):
        self.multi.primary_maintenance_team_id = self.team_b
        self._order(self.multi, team=self.team_b)
        self._agree(self.team_b, self.nothing)

    def test_formedlat_av_kundcenter_is_not_counted(self):
        request = self._order(self.multi)
        request.sudo().write({"ordering_department": FORMEDLAT})
        self._agree(self.team_a, self.nothing)

    def test_owner_cleared_the_creator_counts(self):
        request = self._order(self.multi)
        request.sudo().write({"owner_user_id": False})
        self._agree(self.team_a, request)
        self._agree(self.team_b, self.nothing)

    def test_owner_decides_over_the_creator(self):
        creator = create_internal_user(self.env)
        self.team_c.member_ids = [(4, creator.id)]
        request = self._order(creator)
        request.sudo().write({"owner_user_id": self.multi.id})
        self._agree(self.team_a, request)
        self._agree(self.team_c, self.nothing)

    def test_member_removed_drops_off(self):
        member = create_internal_user(self.env, ad_office_location="Lämnar enhet W")
        self.team_c.member_ids = [(4, member.id)]
        request = self._order(member)
        self._agree(self.team_c, request)
        self.team_c.member_ids = [(3, member.id)]
        self._agree(self.team_c, self.nothing)

    def test_mina_sidor_request_by_the_integration_user_is_not_counted(self):
        integration = create_internal_user(self.env)
        self.team_c.member_ids = [(4, integration.id)]
        request = self._order(integration, creation_origin="mimer-nu")
        self.assertEqual(request.ordering_department, "Mina sidor")
        self._agree(self.team_c, self.nothing)

    def test_archived_user_still_in_the_group_is_counted(self):
        member = create_internal_user(self.env, ad_office_location="Slutat enhet Z")
        self.team_c.member_ids = [(4, member.id)]
        request = self._order(member)
        member.active = False
        self._agree(self.team_c, request)

    def test_every_number_opens_as_many_requests_as_it_counts(self):
        self.multi.primary_maintenance_team_id = self.team_b
        self._order(self.multi)
        performed = self._order(self.multi)
        performed.with_user(self.viewer).write(
            {"stage_id": self.env.ref("maintenance.stage_5").id}
        )
        for team in self.team_a | self.team_b:
            for bucket in ORDERED_FIELDS:
                with self.subTest(team=team.name, bucket=bucket):
                    self.assertEqual(
                        len(self._listed(team, bucket)), self._count(team, bucket)
                    )
        self.assertEqual(self._count(self.team_b, "active"), 1)
        self.assertEqual(self._count(self.team_b, "performed"), 1)
        self.assertEqual(self._count(self.team_a, "active"), 0)
