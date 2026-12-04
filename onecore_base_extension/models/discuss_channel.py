from odoo import api, models
from odoo.exceptions import UserError

BLOCKED_CHANNEL_TYPES = ("chat", "group", "channel")

CHAT_DISABLED_MESSAGE = (
    "Chatten är avstängd i Odoo. Skriv frågor om ett ärende i ärendets logg."
)


class DiscussChannel(models.Model):
    _inherit = "discuss.channel"

    def _onecore_chat_allowed(self):
        """Only system administrators may use chats, groups and channels.

        Checks env.user, not env.su: mail creates chats and posts in them
        under sudo on behalf of the current user.
        """
        return self.env.user.has_group("base.group_system")

    def _onecore_check_chat_allowed(self):
        if self._onecore_chat_allowed():
            return
        if any(channel.channel_type in BLOCKED_CHANNEL_TYPES for channel in self):
            raise UserError(CHAT_DISABLED_MESSAGE)

    @api.model_create_multi
    def create(self, vals_list):
        # The savepoint rolls back the refused records, so a caller that
        # catches the error is not left with them.
        with self.env.cr.savepoint():
            channels = super().create(vals_list)
            channels._onecore_check_chat_allowed()
        return channels

    def message_post(self, **kwargs):
        self._onecore_check_chat_allowed()
        return super().message_post(**kwargs)
