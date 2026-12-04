from odoo import Command
from odoo.exceptions import UserError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase

CHAT_DISABLED = "Chatten är avstängd"


# post_install: the full registry (onecore_mail_extension's mail.message
# computes call maintenance.request methods added by a later module).
@tagged("onecore", "post_install", "-at_install")
class TestDiscussChannelDisabled(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.group_user = cls.env.ref("base.group_user")
        cls.group_system = cls.env.ref("base.group_system")
        Users = cls.env["res.users"].with_context(no_reset_password=True)
        cls.non_admin = Users.create(
            {
                "name": "Chat Non Admin",
                "login": "chat_non_admin@example.com",
                "group_ids": [Command.set([cls.group_user.id])],
            }
        )
        cls.other_user = Users.create(
            {
                "name": "Chat Other User",
                "login": "chat_other_user@example.com",
                "notification_type": "inbox",
                "group_ids": [Command.set([cls.group_user.id])],
            }
        )
        cls.admin = Users.create(
            {
                "name": "Chat Admin",
                "login": "chat_admin@example.com",
                "group_ids": [Command.set([cls.group_user.id, cls.group_system.id])],
            }
        )
        # Posting on a res.partner needs write access on it
        cls.partner_editor = Users.create(
            {
                "name": "Chat Partner Editor",
                "login": "chat_partner_editor@example.com",
                "group_ids": [
                    Command.set(
                        [cls.group_user.id, cls.env.ref("base.group_partner_manager").id]
                    )
                ],
            }
        )

    def _channels_named(self, name):
        return self.env["discuss.channel"].search([("name", "=", name)])

    def _chats_between(self, partner_a, partner_b):
        chats = self.env["discuss.channel"].search([("channel_type", "=", "chat")])
        return chats.filtered(
            lambda c: c.channel_member_ids.partner_id == (partner_a | partner_b)
        )

    def _chat_as_superuser(self, user_a, user_b):
        # sudo() as user_b: create() adds env.user's partner as a member, so
        # env.user must be one of the two chat partners.
        return self.env["discuss.channel"].with_user(user_b).sudo().create(
            {
                "name": "Superuser chat",
                "channel_type": "chat",
                "channel_member_ids": [
                    Command.create({"partner_id": user_a.partner_id.id}),
                    Command.create({"partner_id": user_b.partner_id.id}),
                ],
            }
        )

    def _channel_message_count(self, channel):
        return self.env["mail.message"].search_count(
            [("model", "=", "discuss.channel"), ("res_id", "=", channel.id)]
        )

    # ------------------------------------------------------------------
    # Creating chats, groups and channels
    # ------------------------------------------------------------------

    def test_non_admin_cannot_create_channel(self):
        with self.assertRaisesRegex(UserError, CHAT_DISABLED):
            self.env["discuss.channel"].with_user(self.non_admin).create(
                {"name": "Blocked channel", "channel_type": "channel"}
            )
        self.assertFalse(self._channels_named("Blocked channel"))

    def test_non_admin_cannot_create_group(self):
        with self.assertRaisesRegex(UserError, CHAT_DISABLED):
            self.env["discuss.channel"].with_user(self.non_admin).create(
                {"name": "Blocked group", "channel_type": "group"}
            )
        self.assertFalse(self._channels_named("Blocked group"))

    def test_non_admin_cannot_start_chat(self):
        self.assertFalse(
            self._chats_between(self.non_admin.partner_id, self.other_user.partner_id)
        )
        with self.assertRaisesRegex(UserError, CHAT_DISABLED):
            self.env["discuss.channel"].with_user(self.non_admin)._get_or_create_chat(
                [self.other_user.partner_id.id]
            )
        self.assertFalse(
            self._chats_between(self.non_admin.partner_id, self.other_user.partner_id)
        )

    def test_non_admin_batch_create_is_refused_entirely(self):
        with self.assertRaisesRegex(UserError, CHAT_DISABLED):
            self.env["discuss.channel"].with_user(self.non_admin).create(
                [
                    {
                        "name": "Blocked batch chat",
                        "channel_type": "chat",
                        "channel_member_ids": [
                            Command.create({"partner_id": self.non_admin.partner_id.id}),
                            Command.create({"partner_id": self.other_user.partner_id.id}),
                        ],
                    },
                    {"name": "Blocked batch channel", "channel_type": "channel"},
                ]
            )
        self.assertFalse(self._channels_named("Blocked batch chat"))
        self.assertFalse(self._channels_named("Blocked batch channel"))

    def test_install_mode_context_does_not_bypass_check(self):
        with self.assertRaisesRegex(UserError, CHAT_DISABLED):
            self.env["discuss.channel"].with_user(self.non_admin).with_context(
                install_mode=True
            ).create({"name": "Blocked install mode", "channel_type": "channel"})
        self.assertFalse(self._channels_named("Blocked install mode"))

    def test_admin_can_create_channel(self):
        channel = (
            self.env["discuss.channel"]
            .with_user(self.admin)
            .create({"name": "Admin channel", "channel_type": "channel"})
        )
        self.assertEqual(self._channels_named("Admin channel"), channel)
        self.assertEqual(channel.channel_type, "channel")

    def test_superuser_can_create_channel(self):
        channel = self.env["discuss.channel"].create(
            {"name": "Superuser channel", "channel_type": "channel"}
        )
        self.assertEqual(self._channels_named("Superuser channel"), channel)
        self.assertEqual(channel.channel_type, "channel")

    # ------------------------------------------------------------------
    # Posting in chats, groups and channels
    # ------------------------------------------------------------------

    def test_non_admin_cannot_post_comment_in_existing_chat(self):
        chat = self._chat_as_superuser(self.non_admin, self.admin)
        before = self._channel_message_count(chat)
        with self.assertRaisesRegex(UserError, CHAT_DISABLED):
            chat.with_user(self.non_admin).message_post(
                body="Hej", message_type="comment"
            )
        self.assertEqual(self._channel_message_count(chat), before)

    def test_non_admin_cannot_post_notification_in_existing_chat(self):
        chat = self._chat_as_superuser(self.non_admin, self.admin)
        before = self._channel_message_count(chat)
        with self.assertRaisesRegex(UserError, CHAT_DISABLED):
            chat.with_user(self.non_admin).message_post(
                body="Hej", message_type="notification"
            )
        self.assertEqual(self._channel_message_count(chat), before)

    def test_admin_can_post_comment_in_chat(self):
        chat = self._chat_as_superuser(self.non_admin, self.admin)
        before = self._channel_message_count(chat)
        message = chat.with_user(self.admin).message_post(
            body="Hej från admin", message_type="comment"
        )
        self.assertEqual(self._channel_message_count(chat), before + 1)
        self.assertEqual(message.model, "discuss.channel")
        self.assertEqual(message.res_id, chat.id)
        self.assertEqual(message.author_id, self.admin.partner_id)

    def test_first_login_user_creation_joins_all_employees_channel(self):
        new_user = (
            self.env["res.users"]
            .with_user(self.non_admin)
            .sudo()
            .with_context(no_reset_password=True)
            .create(
                {
                    "name": "Chat New Login",
                    "login": "chat_new_login@example.com",
                    "group_ids": [Command.set([self.group_user.id])],
                }
            )
        )
        all_employees = self.env.ref("mail.channel_all_employees")
        self.assertIn(
            new_user.partner_id, all_employees.channel_member_ids.partner_id
        )

    def test_mention_on_record_still_notifies_inbox(self):
        target = self.env["res.partner"].create({"name": "Mention target"})
        message = target.with_user(self.partner_editor).message_post(
            body="Kolla här",
            message_type="comment",
            subtype_xmlid="mail.mt_comment",
            partner_ids=[self.other_user.partner_id.id],
        )
        self.assertEqual(message.model, "res.partner")
        self.assertEqual(message.res_id, target.id)
        notification = self.env["mail.notification"].search(
            [
                ("mail_message_id", "=", message.id),
                ("res_partner_id", "=", self.other_user.partner_id.id),
            ]
        )
        self.assertEqual(len(notification), 1)
        self.assertEqual(notification.notification_type, "inbox")

    # ------------------------------------------------------------------
    # Diskutera menu
    # ------------------------------------------------------------------

    def test_discuss_menu_limited_to_system_group(self):
        menu = self.env.ref("mail.menu_root_discuss")
        self.assertEqual(menu.group_ids, self.group_system)

    def test_discuss_menu_hidden_for_non_admin(self):
        menu = self.env.ref("mail.menu_root_discuss")
        menus = self.env["ir.ui.menu"].with_user(self.non_admin).load_menus(False)
        self.assertNotIn(menu.id, menus)
        self.assertNotIn(menu.id, menus["root"]["children"])

    def test_discuss_menu_shown_for_admin(self):
        menu = self.env.ref("mail.menu_root_discuss")
        menus = self.env["ir.ui.menu"].with_user(self.admin).load_menus(False)
        self.assertIn(menu.id, menus)
        self.assertIn(menu.id, menus["root"]["children"])
