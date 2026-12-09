"""Who follows an ärende after it is copied or moved to another resource group.

A copy starts with only the copier as follower and no Resurs. When an ärende
moves to another resource group, external contractors who are not members of
the new group, and are not its Resurs or Beställare, stop following it at
commit (ExternalContractorService.unfollow_outside_team), and a silent note
names them. Internal followers stay. Precommit callbacks run on
self.env.cr.flush().
"""
from odoo.exceptions import AccessError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase

from ...models.services.external_contractor_service import ExternalContractorService
from ..utils.test_utils import (
    create_external_contractor_user,
    create_internal_user,
    create_maintenance_request,
    create_maintenance_team,
)

NOTE_PREFIX = (
    "Slutade följa ärendet när det flyttades till en annan resursgrupp: "
)


class FollowerTestMixin:
    def _followers(self, request):
        request.invalidate_recordset(["message_partner_ids", "message_follower_ids"])
        return request.message_partner_ids

    def _unfollow_notes(self, request):
        return request.sudo().message_ids.filtered(
            lambda message: NOTE_PREFIX in (message.body or "")
        )

    def _subscribe(self, request, *users):
        request.sudo().message_subscribe(
            partner_ids=[user.partner_id.id for user in users]
        )


@tagged("onecore")
class TestCopyFollowers(FollowerTestMixin, TransactionCase):
    def setUp(self):
        super().setUp()
        self.copier = create_internal_user(self.env)
        self.colleague = create_internal_user(self.env)
        self.contractor = create_external_contractor_user(self.env)
        self.contractor_team = create_maintenance_team(
            self.env, member_ids=[(4, self.contractor.id)]
        )
        self.request = create_maintenance_request(
            self.env(user=self.colleague),
            maintenance_team_id=self.contractor_team.id,
            user_id=self.contractor.id,
        )
        self._subscribe(self.request, self.contractor, self.colleague)

    def test_copy_is_followed_only_by_the_copier(self):
        copy = self.request.with_user(self.copier).copy()

        self.assertEqual(self._followers(copy), self.copier.partner_id)

    def test_copy_starts_without_resurs_in_vantar_pa_handlaggning(self):
        copy = self.request.with_user(self.copier).copy()

        self.assertFalse(copy.user_id)
        self.assertEqual(copy.stage_id, self.env.ref("maintenance.stage_0"))

    def test_copy_leaves_the_original_unchanged(self):
        followers_before = self._followers(self.request)

        copy = self.request.with_user(self.copier).copy()

        self.assertNotEqual(copy, self.request)
        self.assertFalse(copy.user_id)
        self.assertEqual(self.request.user_id, self.contractor)
        self.assertEqual(self.request.maintenance_team_id, self.contractor_team)
        self.assertEqual(self._followers(self.request), followers_before)
        self.assertIn(self.contractor.partner_id, followers_before)
        self.assertIn(self.colleague.partner_id, followers_before)


@tagged("onecore")
class TestUnfollowOutsideTeam(FollowerTestMixin, TransactionCase):
    def setUp(self):
        super().setUp()
        # Fixed names: the note escapes them.
        self.outsider = create_external_contractor_user(self.env, name="Anna Utomsson")
        self.member = create_external_contractor_user(self.env, name="Bertil Medlemsson")
        self.internal = create_internal_user(self.env, name="Cecilia Internsson")
        self.team = create_maintenance_team(self.env, member_ids=[(4, self.member.id)])
        self.odoobot = self.env.ref("base.partner_root")
        self.service = ExternalContractorService(self.env)

    def _request(self, **kwargs):
        request = create_maintenance_request(
            self.env, maintenance_team_id=self.team.id, **kwargs
        )
        request.sudo().message_subscribe(partner_ids=self.odoobot.ids)
        return request

    def test_removes_a_contractor_outside_the_team_and_keeps_the_rest(self):
        request = self._request()
        self._subscribe(request, self.outsider, self.member, self.internal)

        self.service.unfollow_outside_team(request)

        followers = self._followers(request)
        self.assertNotIn(self.outsider.partner_id, followers)
        self.assertIn(self.member.partner_id, followers)
        self.assertIn(self.internal.partner_id, followers)
        # OdooBot is archived, so message_partner_ids hides it; read the follower rows.
        self.assertIn(self.odoobot, request.sudo().message_follower_ids.partner_id)

    def test_keeps_a_contractor_who_is_the_resurs(self):
        request = self._request(user_id=self.outsider.id)
        self._subscribe(request, self.outsider)
        other_outsider = create_external_contractor_user(self.env)
        self._subscribe(request, other_outsider)

        self.service.unfollow_outside_team(request)

        followers = self._followers(request)
        self.assertIn(self.outsider.partner_id, followers)
        self.assertNotIn(other_outsider.partner_id, followers)

    def test_keeps_a_contractor_who_is_the_bestallare(self):
        request = self._request(owner_user_id=self.outsider.id)
        self._subscribe(request, self.outsider)
        other_outsider = create_external_contractor_user(self.env)
        self._subscribe(request, other_outsider)

        self.service.unfollow_outside_team(request)

        followers = self._followers(request)
        self.assertIn(self.outsider.partner_id, followers)
        self.assertNotIn(other_outsider.partner_id, followers)

    def test_logs_a_silent_note_naming_who_stopped_following(self):
        request = self._request()
        self._subscribe(request, self.outsider, self.internal)

        self.service.unfollow_outside_team(request)

        note = self._unfollow_notes(request)
        self.assertEqual(len(note), 1)
        self.assertIn(NOTE_PREFIX + "Anna Utomsson", note.body)
        self.assertNotIn("Cecilia Internsson", note.body)
        self.assertEqual(note.message_type, "notification")
        self.assertEqual(note.subtype_id, self.env.ref("mail.mt_note"))
        self.assertFalse(
            self.env["mail.notification"].sudo().search(
                [("mail_message_id", "=", note.id)]
            )
        )

    def test_no_contractor_to_remove_logs_nothing(self):
        request = self._request()
        self._subscribe(request, self.member, self.internal)
        followers_before = self._followers(request)
        messages_before = request.sudo().message_ids

        self.service.unfollow_outside_team(request)

        self.assertEqual(self._followers(request), followers_before)
        self.assertEqual(request.sudo().message_ids, messages_before)

    def test_two_requests_each_lose_their_own_outsiders(self):
        other_outsider = create_external_contractor_user(self.env, name="David Annansson")
        first = self._request()
        self._subscribe(first, self.outsider, self.internal)
        second = self._request()
        self._subscribe(second, other_outsider, self.member)

        self.service.unfollow_outside_team(first | second)

        self.assertNotIn(self.outsider.partner_id, self._followers(first))
        self.assertIn(self.internal.partner_id, self._followers(first))
        self.assertNotIn(other_outsider.partner_id, self._followers(second))
        self.assertIn(self.member.partner_id, self._followers(second))
        first_note = self._unfollow_notes(first)
        second_note = self._unfollow_notes(second)
        self.assertEqual(len(first_note), 1)
        self.assertEqual(len(second_note), 1)
        self.assertIn("Anna Utomsson", first_note.body)
        self.assertNotIn("David Annansson", first_note.body)
        self.assertIn("David Annansson", second_note.body)
        self.assertNotIn("Anna Utomsson", second_note.body)

    def test_schedule_runs_at_commit(self):
        request = self._request()
        self._subscribe(request, self.outsider, self.internal)

        self.service.schedule_unfollow_outside_team(request)

        self.assertIn(self.outsider.partner_id, self._followers(request))
        self.env.cr.flush()
        self.assertNotIn(self.outsider.partner_id, self._followers(request))
        self.assertIn(self.internal.partner_id, self._followers(request))
        self.assertEqual(len(self._unfollow_notes(request)), 1)


@tagged("onecore")
class TestContractorFollowersOnMove(FollowerTestMixin, TransactionCase):
    def setUp(self):
        super().setUp()
        self.handlaggare = create_internal_user(self.env)
        self.handlaggare_team = create_maintenance_team(
            self.env, member_ids=[(4, self.handlaggare.id)]
        )
        self.other_internal_team = create_maintenance_team(self.env)
        self.contractor = create_external_contractor_user(self.env, name="Erik Entreprenörsson")
        self.contractor_team = create_maintenance_team(
            self.env, member_ids=[(4, self.contractor.id)]
        )
        self.colleague = create_internal_user(self.env)
        self.kundcenter = self.env.ref("onecore_maintenance_extension.7")
        self.stage_paborjad = self.env.ref("maintenance.stage_3")
        self.stage_atersand = self.env.ref("onecore_maintenance_extension.stage_atersand")

    def _request(self, team, **kwargs):
        return create_maintenance_request(
            self.env(user=self.handlaggare),
            maintenance_team_id=team.id,
            **kwargs,
        )

    def _move(self, requests, team):
        requests.with_user(self.handlaggare).write({"maintenance_team_id": team.id})
        self.env.cr.flush()

    def _contractor_sees(self, request):
        contractor_env = self.env(user=self.contractor)
        return bool(
            contractor_env["maintenance.request"].search([("id", "=", request.id)])
        )

    def test_move_to_kundcenter_removes_the_contractor_and_logs_a_note(self):
        request = self._request(self.contractor_team)
        self._subscribe(request, self.contractor, self.colleague)

        self._move(request, self.kundcenter)

        followers = self._followers(request)
        self.assertNotIn(self.contractor.partner_id, followers)
        self.assertIn(self.colleague.partner_id, followers)
        note = self._unfollow_notes(request)
        self.assertEqual(len(note), 1)
        self.assertIn(NOTE_PREFIX + "Erik Entreprenörsson", note.body)

    def test_contractor_cannot_find_or_open_a_moved_request(self):
        request = self._request(self.contractor_team)
        self._subscribe(request, self.contractor)
        self.assertTrue(self._contractor_sees(request))

        self._move(request, self.kundcenter)

        self.assertFalse(self._contractor_sees(request))
        request.invalidate_recordset()
        with self.assertRaises(AccessError):
            self.env(user=self.contractor)["maintenance.request"].browse(
                request.id
            ).name

    def test_list_multi_edit_moves_only_the_requests_that_change_team(self):
        first = self._request(self.contractor_team)
        second = self._request(self.contractor_team)
        # Already in Kundcenter: resending the same team is not a move.
        unchanged = self._request(self.kundcenter)
        self._subscribe(first | second | unchanged, self.contractor)

        self._move(first | second | unchanged, self.kundcenter)

        self.assertNotIn(self.contractor.partner_id, self._followers(first))
        self.assertNotIn(self.contractor.partner_id, self._followers(second))
        self.assertEqual(len(self._unfollow_notes(first)), 1)
        self.assertEqual(len(self._unfollow_notes(second)), 1)
        self.assertIn(self.contractor.partner_id, self._followers(unchanged))
        self.assertFalse(self._unfollow_notes(unchanged))

    def test_a_contractor_in_the_new_team_keeps_following(self):
        stays = create_external_contractor_user(self.env)
        self.contractor_team.member_ids = [(4, stays.id)]
        new_team = create_maintenance_team(self.env, member_ids=[(4, stays.id)])
        request = self._request(self.contractor_team)
        self._subscribe(request, self.contractor, stays)

        self._move(request, new_team)

        followers = self._followers(request)
        self.assertIn(stays.partner_id, followers)
        self.assertNotIn(self.contractor.partner_id, followers)

    def test_the_resurs_keeps_following_on_a_team_only_write(self):
        resurs = create_external_contractor_user(self.env)
        self.contractor_team.member_ids = [(4, resurs.id)]
        request = self._request(self.contractor_team, user_id=resurs.id)
        self._subscribe(request, resurs, self.contractor)

        self._move(request, self.kundcenter)

        self.assertEqual(request.user_id, resurs)
        followers = self._followers(request)
        self.assertIn(resurs.partner_id, followers)
        self.assertNotIn(self.contractor.partner_id, followers)

    def test_move_between_internal_teams_removes_a_following_contractor(self):
        request = self._request(self.handlaggare_team)
        self._subscribe(request, self.contractor, self.colleague)

        self._move(request, self.other_internal_team)

        followers = self._followers(request)
        self.assertNotIn(self.contractor.partner_id, followers)
        self.assertIn(self.colleague.partner_id, followers)

    def test_contractor_returning_from_the_form_saves_then_loses_access(self):
        request = self._request(
            self.contractor_team,
            owner_user_id=self.handlaggare.id,
            stage_id=self.stage_paborjad.id,
            user_id=self.contractor.id,
        )
        self._subscribe(request, self.colleague)

        result = request.with_user(self.contractor).web_save(
            {"stage_id": self.stage_atersand.id},
            {"stage_id": {}, "maintenance_team_id": {}, "user_id": {}},
        )

        self.assertEqual(result[0]["stage_id"], self.stage_atersand.id)
        self.assertEqual(result[0]["maintenance_team_id"], self.handlaggare_team.id)
        self.assertFalse(result[0]["user_id"])

        self.env.cr.flush()

        self.assertFalse(self._contractor_sees(request))
        followers = self._followers(request)
        self.assertNotIn(self.contractor.partner_id, followers)
        self.assertIn(self.colleague.partner_id, followers)
        self.assertEqual(len(self._unfollow_notes(request)), 1)
