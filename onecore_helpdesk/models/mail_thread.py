from odoo import api, models
from odoo.tools import email_normalize


class MailThread(models.AbstractModel):
    _inherit = "mail.thread"

    @api.private
    def change_ticket_status_via_mail(self, routes, message_dict):
        """Count a route's user as the sender only when the user has the
        sender's address. A route without a known sender carries the user
        fetching the mail ("Fetch now"), who must not decide the stage."""
        sender = email_normalize(message_dict.get("email_from"))
        users = self.env["res.users"].sudo()
        routes = [
            route
            if users.browse(route[3]).email_normalized == sender
            else (*route[:3], False, *route[4:])
            for route in routes or []
        ]
        return super().change_ticket_status_via_mail(routes, message_dict)
