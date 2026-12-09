"""Tests for MIM-486 — the "Återsänd" stage and its automation.

Covers: the stage record itself, returned_date stamping/clearing, the hand-back
of the request to the orderer's team (owner_user_id, fallback create_uid,
fallback Kundcenter — always by resource-group membership, never by the
stamped "Beställande avdelning"), the user_id clearing without a stage bounce,
and the external contractor return flow.
"""
from odoo.tests.common import TransactionCase
from odoo.tests import tagged
from odoo.exceptions import AccessError, UserError

from ...utils.test_utils import (
    create_external_contractor_user,
    create_internal_user,
    create_maintenance_request,
)


class StageTestMixin:
    """Mixin for maintenance stage lookups"""

    def _get_stage(self, stage_name):
        """Get maintenance stage by name"""
        return self.env["maintenance.stage"].search([("name", "=", stage_name)])

    def _setup_common_stages(self):
        """Setup commonly used stage references"""
        self.stage_utford = self._get_stage("Utförd")
        self.stage_avslutad = self._get_stage("Avslutad")
        self.stage_vantar = self._get_stage("Väntar på handläggning")
        self.stage_paborjad = self._get_stage("Påbörjad")
        self.stage_atersand = self.env.ref(
            "onecore_maintenance_extension.stage_atersand"
        )


@tagged("onecore")
class TestMaintenanceReturnStage(StageTestMixin, TransactionCase):
    def setUp(self):
        super().setUp()
        self._setup_common_stages()

        self.internal_user = create_internal_user(self.env)
        self.teamless_user = create_internal_user(self.env)
        self.external_user = create_external_contractor_user(self.env)
        self.other_contractor = create_external_contractor_user(self.env)

        self.contractor_team = self.env["maintenance.team"].create(
            {
                "name": "Contractor Team",
                "member_ids": [(4, self.external_user.id), (4, self.other_contractor.id)],
            }
        )
        self.orderer_team = self.env["maintenance.team"].create(
            {"name": "Orderer Team", "member_ids": [(4, self.internal_user.id)]}
        )
        self.kundcenter_team = self.env.ref("onecore_maintenance_extension.7")

    def _create_returnable_request(self, **kwargs):
        """Request on the contractor's team, ordered by internal_user."""
        defaults = {
            "maintenance_team_id": self.contractor_team.id,
            "owner_user_id": self.internal_user.id,
            "stage_id": self.stage_paborjad.id,
            "user_id": self.external_user.id,
        }
        defaults.update(kwargs)
        return create_maintenance_request(self.env, **defaults)

    def test_atersand_stage_exists_with_xmlid_and_values(self):
        """The stage is created by the post_init_hook with the expected values"""
        stage = self.stage_atersand
        self.assertTrue(stage)
        self.assertEqual(stage.name, "Återsänd")
        self.assertTrue(stage.fold)
        self.assertFalse(stage.done)
        self.assertEqual(stage.sequence, 7)

    def test_returned_date_stamped_on_atersand(self):
        """Moving to 'Återsänd' should set returned_date"""
        request = self._create_returnable_request()
        self.assertFalse(request.returned_date)

        request.write({"stage_id": self.stage_atersand.id})
        self.assertTrue(request.returned_date)

        # At commit the former Resurs, a contractor outside the orderer's
        # team, stops following the returned request and loses access to it.
        self.assertIn(self.external_user.partner_id, request.message_partner_ids)
        self.env.cr.flush()
        request.invalidate_recordset(["message_partner_ids", "message_follower_ids"])
        self.assertNotIn(self.external_user.partner_id, request.message_partner_ids)
        self.assertFalse(
            self.env(user=self.external_user)["maintenance.request"].search(
                [("id", "=", request.id)]
            )
        )

    def test_returned_date_cleared_when_leaving_atersand(self):
        """Moving out of 'Återsänd' should clear returned_date"""
        request = self._create_returnable_request()
        request.write({"stage_id": self.stage_atersand.id})
        self.assertTrue(request.returned_date)

        # Move out as an internal user: the default test env user (root) is in
        # the external contractor group and is blocked from leaving Återsänd
        request.with_user(self.internal_user).write(
            {"stage_id": self.stage_vantar.id}
        )
        self.assertFalse(request.returned_date)

    def test_team_switches_to_orderer_team(self):
        """Returning hands the request back to the orderer's team and clears user_id"""
        request = self._create_returnable_request()

        request.write({"stage_id": self.stage_atersand.id})
        self.assertEqual(request.maintenance_team_id, self.orderer_team)
        self.assertFalse(request.user_id)

    def test_team_fallback_to_create_uid_team(self):
        """Without owner_user_id, the creator's team is used"""
        request = create_maintenance_request(
            self.env(user=self.internal_user),
            maintenance_team_id=self.contractor_team.id,
            owner_user_id=False,
            stage_id=self.stage_paborjad.id,
            user_id=self.external_user.id,
        )
        self.assertEqual(request.create_uid, self.internal_user)

        request.write({"stage_id": self.stage_atersand.id})
        self.assertEqual(request.maintenance_team_id, self.orderer_team)

    def test_team_fallback_to_kundcenter(self):
        """An orderer without any team sends the request to Kundcenter"""
        request = self._create_returnable_request(
            owner_user_id=self.teamless_user.id
        )

        request.write({"stage_id": self.stage_atersand.id})
        self.assertEqual(request.maintenance_team_id, self.kundcenter_team)

    def test_team_fallback_skips_archived_kundcenter(self):
        """An archived Kundcenter is never a hand-back target: the request
        keeps its team rather than being sent to a queue nobody works in.
        kundcenter_team() goes through search(), not a plain env.ref, so an
        archived team is invisible to it."""
        request = self._create_returnable_request(
            owner_user_id=self.teamless_user.id
        )
        team_before = request.maintenance_team_id
        self.kundcenter_team.action_archive()

        request.write({"stage_id": self.stage_atersand.id})

        self.assertEqual(request.maintenance_team_id, team_before)
        self.assertNotEqual(request.maintenance_team_id, self.kundcenter_team)

    def test_orderer_in_multiple_teams_takes_first(self):
        """An orderer in several teams: the first match is used"""
        second_team = self.env["maintenance.team"].create(
            {"name": "Second Orderer Team", "member_ids": [(4, self.internal_user.id)]}
        )
        expected_team = self.env["maintenance.team"].search(
            [("member_ids", "in", [self.internal_user.id])], limit=1
        )
        request = self._create_returnable_request()

        request.write({"stage_id": self.stage_atersand.id})
        self.assertEqual(request.maintenance_team_id, expected_team)
        self.assertIn(request.maintenance_team_id, self.orderer_team | second_team)

    def test_user_cleared_without_stage_bounce(self):
        """Clearing user_id on return must not bounce to 'Väntar på handläggning'"""
        request = self._create_returnable_request()
        self.assertTrue(request.user_id)

        request.write({"stage_id": self.stage_atersand.id})
        self.assertEqual(request.stage_id, self.stage_atersand)
        self.assertFalse(request.user_id)

    def test_clear_user_while_in_atersand_does_not_bounce(self):
        """A later user_id=False write must not move the request out of 'Återsänd'"""
        request = self._create_returnable_request()
        request.write({"stage_id": self.stage_atersand.id})

        request.write({"user_id": False})
        self.assertEqual(request.stage_id, self.stage_atersand)

    def test_contractor_can_return_request(self):
        """An external contractor can return a request; afterwards it leaves their view"""
        request = self._create_returnable_request()

        request.with_user(self.external_user).write(
            {"stage_id": self.stage_atersand.id}
        )

        self.assertTrue(request.returned_date)
        self.assertEqual(request.stage_id, self.stage_atersand)
        self.assertEqual(request.maintenance_team_id, self.orderer_team)
        self.assertFalse(request.user_id)

        # Team-based access is revoked: contractors in the team who are not
        # followers of the request no longer see it. (The returning resource
        # stays a follower until commit, when the move to the orderer's team
        # unsubscribes contractors outside it.)
        other_contractor_env = self.env(user=self.other_contractor)
        self.assertFalse(
            other_contractor_env["maintenance.request"].search(
                [("id", "=", request.id)]
            )
        )
        with self.assertRaises(AccessError):
            other_contractor_env["maintenance.request"].browse(request.id).name

    def test_contractor_can_return_without_assigned_user(self):
        """Returning from 'Väntar på handläggning' without a resource is allowed"""
        request = self._create_returnable_request(
            stage_id=self.stage_vantar.id, user_id=False
        )

        request.with_user(self.external_user).write(
            {"stage_id": self.stage_atersand.id}
        )
        self.assertEqual(request.stage_id, self.stage_atersand)
        self.assertTrue(request.returned_date)

    def test_returning_contractor_keeps_access_via_follower(self):
        """A non-follower contractor is subscribed on return, so web_save's
        re-read in the same transaction cannot AccessError-rollback the write.
        The subscription lasts until commit: the move to the orderer's team
        unsubscribes contractors outside it then (see
        test_returned_date_stamped_on_atersand)."""
        request = self._create_returnable_request(
            stage_id=self.stage_vantar.id, user_id=False
        )
        self.assertNotIn(
            self.external_user.partner_id, request.message_partner_ids
        )

        request.with_user(self.external_user).write(
            {"stage_id": self.stage_atersand.id}
        )

        self.assertIn(self.external_user.partner_id, request.message_partner_ids)
        contractor_env = self.env(user=self.external_user)
        self.assertTrue(
            contractor_env["maintenance.request"].search([("id", "=", request.id)])
        )
        self.assertEqual(
            contractor_env["maintenance.request"].browse(request.id).stage_id,
            self.stage_atersand,
        )

    def test_atersand_exempt_from_priority_requirement(self):
        """Returning must work even when no priority is set"""
        request = self._create_returnable_request(
            stage_id=self.stage_vantar.id, user_id=False, priority_expanded=False
        )

        request.with_user(self.internal_user).write(
            {"stage_id": self.stage_atersand.id}
        )
        self.assertEqual(request.stage_id, self.stage_atersand)

    def test_contractor_still_blocked_from_utford_and_to_avslutad(self):
        """Existing contractor stage restrictions are unaffected"""
        request = self._create_returnable_request(stage_id=self.stage_utford.id)
        with self.assertRaisesRegex(UserError, "från Utförd"):
            request.with_user(self.external_user).write(
                {"stage_id": self.stage_atersand.id}
            )

        request2 = self._create_returnable_request()
        with self.assertRaisesRegex(UserError, "till Avslutad"):
            request2.with_user(self.external_user).write(
                {"stage_id": self.stage_avslutad.id}
            )

    def test_owner_change_in_same_write_uses_new_orderer_team(self):
        """Changing owner and stage in one write hands the request to the
        NEW orderer's team: the team is resolved after super().write(), from
        the owner as it then stands."""
        second_team = self.env["maintenance.team"].create(
            {"name": "Second Owner Team", "member_ids": [(4, self.teamless_user.id)]}
        )
        request = self._create_returnable_request()

        request.write(
            {
                "owner_user_id": self.teamless_user.id,
                "stage_id": self.stage_atersand.id,
            }
        )
        self.assertEqual(request.maintenance_team_id, second_team)

    def test_owner_change_to_a_group_less_user_goes_to_kundcenter(self):
        """A new owner in no resource group does not work the Odoo queues at
        all, so a hand-back "to their group" would reach nobody. Kundcenter,
        who distribute every request in the organisation, is the target —
        their AD department notwithstanding."""
        self.teamless_user.write({"ad_office_location": "Fastighetsserviceenheten"})
        request = self._create_returnable_request()

        request.write(
            {
                "owner_user_id": self.teamless_user.id,
                "stage_id": self.stage_atersand.id,
            }
        )

        self.assertEqual(request.maintenance_team_id, self.kundcenter_team)

    def test_department_never_decides_the_return_target(self):
        """The stamped "Beställande avdelning" is a follow-up facet, not a
        queue. Even when it names a unit that happens to have a resource
        group of the same name, the hand-back goes by membership."""
        lookalike_team = self.env["maintenance.team"].create({"name": "Driftenheten"})
        self.internal_user.write({"ad_office_location": "Driftenheten"})
        request = self._create_returnable_request()
        self.assertEqual(request.ordering_department, "Driftenheten")
        self.assertNotIn(self.internal_user, lookalike_team.member_ids)

        request.write({"stage_id": self.stage_atersand.id})

        self.assertEqual(request.maintenance_team_id, self.orderer_team)
        self.assertNotEqual(request.maintenance_team_id, lookalike_team)

    def test_clearing_the_owner_falls_back_to_the_creators_team(self):
        """Without an owner the creator is the orderer, same as at create."""
        request = create_maintenance_request(
            self.env(user=self.internal_user),
            maintenance_team_id=self.contractor_team.id,
            owner_user_id=self.teamless_user.id,
            stage_id=self.stage_paborjad.id,
            user_id=self.external_user.id,
        )

        request.write({"owner_user_id": False, "stage_id": self.stage_atersand.id})

        self.assertEqual(request.maintenance_team_id, self.orderer_team)

    def test_mimer_nu_request_returns_to_kundcenter_not_the_integration_user(self):
        """Mina sidor-ärenden have no owner and a technical integration user
        as create_uid. Whatever team that account happens to belong to says
        nothing about who ordered; Kundcenter distributes the tenant inflow
        and is the right target."""
        integration_user = create_internal_user(self.env)
        self.contractor_team.write({"member_ids": [(4, integration_user.id)]})
        request = create_maintenance_request(
            self.env(user=integration_user),
            creation_origin="mimer-nu",
            maintenance_team_id=self.contractor_team.id,
            owner_user_id=False,
            stage_id=self.stage_paborjad.id,
            user_id=self.external_user.id,
        )

        request.write({"stage_id": self.stage_atersand.id})

        self.assertEqual(request.maintenance_team_id, self.kundcenter_team)
        self.assertNotEqual(request.maintenance_team_id, self.contractor_team)

    def test_mimer_nu_request_with_an_owner_returns_to_the_owners_team(self):
        """Once somebody has taken ownership of a tenant request, they are the
        orderer for the hand-back, same as for any other request."""
        request = create_maintenance_request(
            self.env,
            creation_origin="mimer-nu",
            maintenance_team_id=self.contractor_team.id,
            owner_user_id=self.internal_user.id,
            stage_id=self.stage_paborjad.id,
            user_id=self.external_user.id,
        )

        request.write({"stage_id": self.stage_atersand.id})

        self.assertEqual(request.maintenance_team_id, self.orderer_team)

    def test_redundant_same_stage_write_does_not_rerun_return(self):
        """Writing stage_id=Återsänd on a request already in Återsänd must not
        wipe an assigned resource or re-stamp returned_date"""
        request = self._create_returnable_request()
        request.write({"stage_id": self.stage_atersand.id})
        original_returned_date = request.returned_date

        request.with_user(self.internal_user).write(
            {"user_id": self.internal_user.id}
        )
        request.with_user(self.internal_user).write(
            {"stage_id": self.stage_atersand.id, "description": "uppdaterad"}
        )
        self.assertEqual(request.user_id, self.internal_user)
        self.assertEqual(request.returned_date, original_returned_date)

    def test_returned_request_is_restricted_for_contractor(self):
        """restricted_external is True in Återsänd, like Utförd/Avslutad"""
        request = self._create_returnable_request()
        request.with_user(self.external_user).write(
            {"stage_id": self.stage_atersand.id}
        )
        self.assertTrue(
            request.with_user(self.external_user).restricted_external
        )

    def test_contractor_blocked_from_moving_out_of_atersand(self):
        """A contractor cannot un-return a request (same block as Utförd/Avslutad)"""
        request = self._create_returnable_request()
        request.with_user(self.external_user).write(
            {"stage_id": self.stage_atersand.id}
        )

        with self.assertRaisesRegex(UserError, "från Återsänd"):
            request.with_user(self.external_user).write(
                {"stage_id": self.stage_vantar.id}
            )
        self.assertEqual(request.stage_id, self.stage_atersand)

    def _kanban_stage_group(self, stage, domain, **context):
        """The web_read_group group for stage, as the kanban view loads it.

        read_group_expand is sent by the webclient for kanban views; it enables
        both empty-column expansion and __fold stamping. A folded group comes
        back without __records.
        """
        res = self.env["maintenance.request"].with_context(
            read_group_expand=True, **context
        ).web_read_group(domain, ["stage_id"], auto_unfold=True)
        for group in res["groups"]:
            value = group["stage_id"]
            if isinstance(value, (tuple, list)):
                value = value[0]
            elif value:
                value = value.id
            if value == stage.id:
                return group
        self.fail(f"No kanban group for stage {stage.name}")

    def test_atersand_column_folded_by_default(self):
        """The Återsänd kanban column is folded, even when it has requests"""
        self.assertNotIn(
            "__records",
            self._kanban_stage_group(
                self.stage_atersand, [("id", "=", 0)], onecore_kanban_fold={}
            ),
        )

        request = self._create_returnable_request()
        request.write({"stage_id": self.stage_atersand.id})
        self.assertNotIn(
            "__records",
            self._kanban_stage_group(
                self.stage_atersand,
                [("id", "=", request.id)],
                onecore_kanban_fold={},
            ),
        )

    def test_other_columns_unfolded_regardless_of_stage_fold(self):
        """stage.fold is shared by all users, so kanban ignores it"""
        self.stage_paborjad.fold = True
        request = self._create_returnable_request()
        self.assertIn(
            "__records",
            self._kanban_stage_group(
                self.stage_paborjad,
                [("id", "=", request.id)],
                onecore_kanban_fold={},
            ),
        )

    def test_atersand_folds_only_when_empty_outside_kanban(self):
        """Without the kanban context (e.g. the onecore_ui mobile view, which
        cannot unfold a group) Återsänd is folded only while it is empty"""
        self.assertNotIn(
            "__records",
            self._kanban_stage_group(self.stage_atersand, [("id", "=", 0)]),
        )

        request = self._create_returnable_request()
        request.write({"stage_id": self.stage_atersand.id})
        self.assertIn(
            "__records",
            self._kanban_stage_group(self.stage_atersand, [("id", "=", request.id)]),
        )

    def test_kanban_fold_context_overrides_default(self):
        """The browser's stored fold choices override the default per stage"""
        returned = self._create_returnable_request()
        returned.write({"stage_id": self.stage_atersand.id})
        started = self._create_returnable_request()
        domain = [("id", "in", [returned.id, started.id])]
        fold = {
            str(self.stage_atersand.id): False,
            str(self.stage_paborjad.id): True,
        }

        self.assertIn(
            "__records",
            self._kanban_stage_group(
                self.stage_atersand, domain, onecore_kanban_fold=fold
            ),
        )
        self.assertNotIn(
            "__records",
            self._kanban_stage_group(
                self.stage_paborjad, domain, onecore_kanban_fold=fold
            ),
        )

    def test_malformed_kanban_fold_context_is_ignored(self):
        """Garbage from localStorage falls back to the default, never raises"""
        request = self._create_returnable_request()
        domain = [("id", "=", request.id)]
        for fold in (
            "garbage",
            ["x"],
            {"not-an-id": True},
            {str(self.stage_paborjad.id): "yes"},
        ):
            with self.subTest(fold=fold):
                self.assertIn(
                    "__records",
                    self._kanban_stage_group(
                        self.stage_paborjad, domain, onecore_kanban_fold=fold
                    ),
                )

    def test_performed_date_cleared_when_returning_from_utford(self):
        """An internal user moving Utförd -> Återsänd clears performed_date"""
        request = self._create_returnable_request(
            user_id=self.internal_user.id, stage_id=self.stage_paborjad.id
        )
        request.write({"stage_id": self.stage_utford.id})
        self.assertTrue(request.performed_date)

        request.with_user(self.internal_user).write(
            {"stage_id": self.stage_atersand.id}
        )
        self.assertFalse(request.performed_date)
        self.assertTrue(request.returned_date)

    def test_preview_names_the_team_write_hands_back_to(self):
        """MIM-2058: the confirm dialog (statusbar and kanban drag alike) names
        the team from preview_atersand_team, so it must agree with write()."""
        request = self._create_returnable_request()

        preview = request.preview_atersand_team(self.stage_atersand.id)
        self.assertEqual(request.maintenance_team_id, self.contractor_team)

        request.write({"stage_id": self.stage_atersand.id})
        self.assertEqual(preview, self.orderer_team.name)
        self.assertEqual(preview, request.maintenance_team_id.name)

    def test_preview_names_kundcenter_for_a_group_less_orderer(self):
        request = self._create_returnable_request(
            owner_user_id=self.teamless_user.id
        )

        self.assertEqual(
            request.preview_atersand_team(self.stage_atersand.id),
            self.kundcenter_team.name,
        )

    def test_preview_is_false_for_other_stages(self):
        """The dialog then falls back to the generic text."""
        request = self._create_returnable_request()

        self.assertFalse(request.preview_atersand_team(self.stage_utford.id))

    def test_preview_ignores_a_stage_only_named_like_the_return_stage(self):
        """Återsänd is resolved by xml-id, never by name. A hand-made column
        called "Återsänd" is not the return stage: moving there neither
        routes the request nor gets a team named in the dialog."""
        hand_made = self.env["maintenance.stage"].create(
            {"name": "Återsänd", "sequence": 99}
        )
        request = self._create_returnable_request(user_id=self.internal_user.id)

        self.assertFalse(request.preview_atersand_team(hand_made.id))

        request.with_user(self.internal_user).write({"stage_id": hand_made.id})
        self.assertEqual(request.maintenance_team_id, self.contractor_team)
