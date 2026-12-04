from odoo import models

from .ir_attachment import GUARDED_MODEL


class MailMessage(models.Model):
    _inherit = "mail.message"

    def write(self, vals):
        attachments = self.env["ir.attachment"]
        if "attachment_ids" not in vals or not attachments._is_guarded_contractor():
            return super().write(vals)
        on_requests = self.sudo().filtered(lambda m: m.model == GUARDED_MODEL)
        before = {message.id: message.attachment_ids for message in on_requests}
        result = super().write(vals)
        # A detached file of the ärende itself stays in its file list. Any other
        # file would disappear from the ärende, so the write is refused.
        request_ids = {
            message.res_id
            for message in on_requests
            if (before[message.id] - message.attachment_ids)
            .exists()
            .filtered(
                lambda a: a.res_model != GUARDED_MODEL or a.res_id != message.res_id
            )
        }
        if request_ids:
            attachments._raise_removal_refused(request_ids)
        return result
