from odoo import api, models


class MailThread(models.AbstractModel):
    _inherit = "mail.thread"

    @api.private
    def change_ticket_status_via_mail(self, routes, message_dict):
        """Decide the ticket stage on the sender's address alone, by handing
        super routes without a user. A route's user is the one fetching the
        mail ("Fetch now") for an unknown sender, and a sender's own user need
        not have the partner that is the ticket's requester."""
        routes = [(*route[:3], False, *route[4:]) for route in routes or []]
        return super().change_ticket_status_via_mail(routes, message_dict)
