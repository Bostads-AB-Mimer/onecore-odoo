from odoo import Command, api, models


class ResUsers(models.Model):
    _inherit = "res.users"

    def _on_webclient_bootstrap(self):
        # Set state to disabled before super() so mail_bot skips _init_odoobot()
        if self._is_internal() and self.odoobot_state in [False, "not_initialized"]:
            self.sudo().odoobot_state = "disabled"
        super()._on_webclient_bootstrap()

    def _login(self, credential, user_agent_env):
        if credential and credential.get("login"):
            credential = dict(credential)
            credential["login"] = credential["login"].strip().lower()
        return super()._login(credential, user_agent_env)

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get("login"):
                vals["login"] = vals["login"].strip().lower()
        users = super().create(vals_list)
        users._link_inbox_notifications()
        return users

    def _link_inbox_notifications(self):
        """Put internal users in the inbox group, so their notifications
        arrive "In Odoo". notification_type is computed from that group, so
        the value then holds through later group changes."""
        inbox_group = self.env.ref("mail.group_mail_notification_type_inbox")
        users = self.filtered(lambda u: not u.share and inbox_group not in u.group_ids)
        if users:
            users.write({"group_ids": [Command.link(inbox_group.id)]})

    def write(self, vals):
        if vals.get("login"):
            vals["login"] = vals["login"].strip().lower()
        return super().write(vals)
