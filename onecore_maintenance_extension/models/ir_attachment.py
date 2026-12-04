from odoo import SUPERUSER_ID, models
from odoo.exceptions import UserError

from .services import ExternalContractorService

GUARDED_MODEL = "maintenance.request"
# Changing one of these takes the file off its ärende, out of the ärende's
# file list (res_field) or makes it impossible to open (type).
PLACEMENT_FIELDS = ("res_model", "res_id", "res_field", "type")
CONTENT_FIELDS = ("datas", "raw", "db_datas", "url")


class IrAttachment(models.Model):
    _inherit = "ir.attachment"

    def unlink(self):
        self._check_contractor_may_remove()
        return super().unlink()

    def write(self, vals):
        self._check_contractor_may_remove(vals)
        return super().write(vals)

    def _check_contractor_may_remove(self, vals=None):
        """Refuse an external contractor removing, moving or replacing a file
        attached to an ärende.

        Without ``vals`` this guards a delete. With ``vals`` it guards a write
        that changes where or what the file is (``PLACEMENT_FIELDS``) or
        replaces its content. The controller deletes under sudo, so this keys
        on the real uid, not on ``env.su``.
        """
        if not self or self.env.uid == SUPERUSER_ID:
            return
        self.check_access("unlink" if vals is None else "write")

        on_request = self.sudo().filtered(lambda a: a.res_model == GUARDED_MODEL)
        if vals is not None:
            replaces_content = any(field in vals for field in CONTENT_FIELDS)
            on_request = on_request.filtered(
                lambda a: replaces_content
                or any(
                    field in vals and (vals[field] or False) != (a[field] or False)
                    for field in PLACEMENT_FIELDS
                )
            )
        if not on_request:
            return
        if not ExternalContractorService(self.env).is_external_contractor():
            return

        request_ids = ", ".join(
            f"od-{res_id}" for res_id in sorted(set(on_request.mapped("res_id")))
        )
        if vals is None:
            raise UserError(
                f"Du kan inte ta bort bilagor på ärende {request_ids}. "
                "Be en handläggare att ta bort bilagan."
            )
        raise UserError(
            f"Du kan inte flytta eller ersätta bilagor på ärende {request_ids}. "
            "Be en handläggare om hjälp."
        )
