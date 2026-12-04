from odoo import models

from .services import ExternalContractorService


class IrHttp(models.AbstractModel):
    _inherit = "ir.http"

    def session_info(self):
        """Send the contractor flag with the page, so the web client reads it
        without a call of its own.
        """
        info = super().session_info()
        if info.get("is_internal_user"):
            info["groups"]["onecore_maintenance_extension.group_external_contractor"] = (
                ExternalContractorService(self.env).is_external_contractor()
            )
        return info
