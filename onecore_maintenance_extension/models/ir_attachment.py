from odoo import SUPERUSER_ID, models
from odoo.exceptions import UserError

from .services import ExternalContractorService

GUARDED_MODEL = "maintenance.request"
# Changing one of these takes the file off its ärende, out of the ärende's
# file list (res_field) or makes it impossible to open or show (type, mimetype).
PLACEMENT_FIELDS = ("res_model", "res_id", "res_field", "type", "mimetype")
CONTENT_FIELDS = ("datas", "raw", "db_datas", "url")


class IrAttachment(models.Model):
    _inherit = "ir.attachment"

    def unlink(self):
        self._check_contractor_may_remove()
        return super().unlink()

    def write(self, vals):
        self._check_contractor_may_remove(vals)
        return super().write(vals)

    def _is_guarded_contractor(self):
        """Whether the real user may not remove files from ärenden. Controllers
        delete under sudo, so this keys on the uid, not on ``env.su``.
        """
        if not self.env.uid or self.env.uid == SUPERUSER_ID:
            return False
        return ExternalContractorService(self.env).is_external_contractor()

    def _check_contractor_may_remove(self, vals=None):
        """Refuse an external contractor removing, moving or replacing a file
        shown on an ärende.

        Without ``vals`` this guards a delete. With ``vals`` it guards a write
        that changes where or what the file is (``PLACEMENT_FIELDS``), changes
        the link key message bodies use, or replaces its content.
        """
        if not self or not self._is_guarded_contractor():
            return
        self.check_access("unlink" if vals is None else "write")

        files = self.sudo()
        if vals is not None:
            replaces_content = any(field in vals for field in CONTENT_FIELDS)
            files = files.filtered(
                lambda a: replaces_content
                or any(
                    field in vals and (vals[field] or False) != (a[field] or False)
                    for field in PLACEMENT_FIELDS
                )
                # A first token is generated on files that have none.
                or (
                    a.access_token
                    and vals.get("access_token", a.access_token) != a.access_token
                )
            ).filtered(lambda a: not self._moves_to_own_log_message(a, vals))
        request_ids = files._shown_on_request_ids()
        if not request_ids:
            return
        if vals is None:
            self._raise_removal_refused(request_ids)
        raise UserError(
            "Du kan inte flytta eller ersätta bilagor på ärende "
            f"{self._format_request_ids(request_ids)}. Be en handläggare om hjälp."
        )

    def _moves_to_own_log_message(self, attachment, vals):
        """Whether a write is Odoo completing an activity: it hands the
        activity's file over to the log message that already shows it.
        """
        if attachment.res_model != "mail.activity" or set(vals) != {
            "res_model",
            "res_id",
        }:
            return False
        if vals["res_model"] != "mail.message" or not isinstance(vals["res_id"], int):
            return False
        message = self.env["mail.message"].sudo().browse(vals["res_id"])
        return attachment in message.attachment_ids

    def _shown_on_request_ids(self):
        """Ids of the ärenden these files show on: files of the ärende itself,
        and files of its log messages that belong to another record (such as the
        files of a completed activity).
        """
        if not self:
            return set()
        files = self.sudo()
        request_ids = set(
            files.filtered(lambda a: a.res_model == GUARDED_MODEL).mapped("res_id")
        )
        owning_message_ids = files.filtered(
            lambda a: a.res_model == "mail.message"
        ).mapped("res_id")
        messages = self.env["mail.message"].sudo().search(
            [
                ("model", "=", GUARDED_MODEL),
                "|",
                ("attachment_ids", "in", files.ids),
                ("id", "in", owning_message_ids),
            ]
        )
        request_ids.update(messages.mapped("res_id"))
        return request_ids

    def _raise_removal_refused(self, request_ids):
        raise UserError(
            "Du kan inte ta bort bilagor på ärende "
            f"{self._format_request_ids(request_ids)}. "
            "Be en handläggare att ta bort bilagan."
        )

    def _format_request_ids(self, request_ids):
        return ", ".join(f"od-{request_id}" for request_id in sorted(request_ids))
