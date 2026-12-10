"""Mark an ärende as Ny kundinfo with a note (CustomerInfoService)."""

from odoo import fields, models
from odoo.tools.misc import clean_context

from .services import CustomerInfoService


class MaintenanceRequestCustomerInfoWizard(models.TransientModel):
    _name = "maintenance.request.customer.info.wizard"
    _description = "Markera som ny kundinfo"

    # Not readonly: the dialog is opened with default_request_id, and the web
    # client does not send readonly fields on save.
    request_id = fields.Many2one(
        "maintenance.request",
        string="Ärende",
        required=True,
        ondelete="cascade",
    )
    note = fields.Text(string="Vad är nytt?", required=True)

    def action_confirm(self):
        """Mark the ärende. CustomerInfoService checks who may and the note."""
        self.ensure_one()
        # The dialog's default_request_id must not leak into the writes.
        request = self.request_id.with_context(clean_context(self.env.context))
        CustomerInfoService(request.env).mark(request, self.note)
        # Closes the dialog and reloads the form and its chatter underneath.
        return {"type": "ir.actions.client", "tag": "soft_reload"}
