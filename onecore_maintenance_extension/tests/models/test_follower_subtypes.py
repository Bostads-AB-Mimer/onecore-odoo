"""MIM-2138 — followers of an ärende follow internal notes and activities,
whatever `default` says on those subtypes. Followers of other records don't."""

from odoo.tests import TransactionCase, tagged

from ..utils.test_utils import create_internal_user, create_maintenance_request


@tagged("onecore", "post_install", "-at_install")
class TestFollowerSubtypes(TransactionCase):
    def setUp(self):
        super().setUp()
        self.note = self.env.ref("mail.mt_note")
        self.activities = self.env.ref("mail.mt_activities")
        (self.note + self.activities).write({"default": False})
        self.user = create_internal_user(self.env)
        # "inbox" so a notification is stored without sending any mail.
        self.colleague = create_internal_user(self.env, notification_type="inbox")
        self.request = create_maintenance_request(self.env).with_user(self.user)

    def _followed_subtypes(self, record, partner):
        follower = record.message_follower_ids.filtered(
            lambda f: f.partner_id == partner
        )
        self.assertEqual(len(follower), 1)
        return follower.subtype_ids

    def test_subscribed_follower_follows_notes_and_activities(self):
        self.request.message_subscribe([self.colleague.partner_id.id])

        subtypes = self._followed_subtypes(self.request, self.colleague.partner_id)
        self.assertIn(self.note, subtypes)
        self.assertIn(self.activities, subtypes)

    def test_assigned_user_follows_notes(self):
        self.request.write({"user_id": self.colleague.id})

        subtypes = self._followed_subtypes(self.request, self.colleague.partner_id)
        self.assertIn(self.note, subtypes)

    def test_follower_is_notified_of_another_users_note(self):
        self.request.message_subscribe([self.colleague.partner_id.id])

        note = self.request.message_post(
            body="Intern notering",
            message_type="comment",
            subtype_xmlid="mail.mt_note",
        )

        self.assertIn(self.colleague.partner_id, note.notification_ids.res_partner_id)

    def test_follower_of_another_model_does_not_follow_notes(self):
        self.user.group_ids = [(4, self.env.ref("base.group_partner_manager").id)]
        partner = self.env["res.partner"].create({"name": "Annan post"})
        record = partner.with_user(self.user)

        record.message_subscribe([self.colleague.partner_id.id])

        subtypes = self._followed_subtypes(record, self.colleague.partner_id)
        self.assertNotIn(self.note, subtypes)
