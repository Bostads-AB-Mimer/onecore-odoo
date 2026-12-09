"""Makulera an ärende with a reason (CancellationService)."""

from odoo import fields, models
from odoo.tools.misc import clean_context

from .services import CancellationService


class MaintenanceRequestCancelWizard(models.TransientModel):
    _name = "maintenance.request.cancel.wizard"
    _description = "Makulera ärende"

    # Not readonly: the dialog is opened with default_request_id, and the web
    # client does not send readonly fields on save.
    request_id = fields.Many2one(
        "maintenance.request",
        string="Ärende",
        required=True,
        ondelete="cascade",
    )
    reason = fields.Text(string="Skäl", required=True)

    def action_confirm(self):
        """Cancel the ärende. CancellationService checks who may and the
        reason."""
        self.ensure_one()
        # The dialog's default_request_id must not leak into the writes.
        request = self.request_id.with_context(clean_context(self.env.context))
        CancellationService(request.env).cancel(request, self.reason)
        # Closes the dialog and reloads the form and its chatter underneath.
        return {"type": "ir.actions.client", "tag": "soft_reload"}
