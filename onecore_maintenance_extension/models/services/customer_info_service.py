"""Ny kundinfo marked internally, without a change of status.

A handläggare marks an open ärende with a note; the note is logged as an
internal note that notifies nobody, and the stored flag customer_info_marked
puts the ärende among the Ny kundinfo requests (request_buckets.NEW_INFO_FLAGS).
Anyone who may write the ärende, contractors included, clears the flag for
everyone; the tenant is told nothing either way.
"""

from markupsafe import Markup

from odoo import _
from odoo.exceptions import UserError

from .external_contractor_service import ExternalContractorService


def _codes(requests):
    return ", ".join(f"od-{request.id}" for request in requests)


class CustomerInfoService:
    """Owns the rules for marking and acknowledging Ny kundinfo."""

    def __init__(self, env):
        self.env = env

    # ------------------------------------------------------------------
    # Checks
    # ------------------------------------------------------------------
    def check_can_mark(self, requests):
        """Raise UserError unless the current user may mark ``requests``."""
        requests.check_access("write")
        if ExternalContractorService(self.env).is_external_contractor():
            raise UserError(_("Entreprenörer kan inte markera ny kundinfo."))
        archived = requests.filtered("archive")
        if archived:
            raise UserError(
                _(
                    "%(codes)s är makulerat. Återöppna det för att markera ny "
                    "kundinfo.",
                    codes=_codes(archived),
                )
            )
        closed = requests.filtered("stage_id.done")
        if closed:
            raise UserError(
                _(
                    "%(codes)s är avslutat och kan inte markeras som ny kundinfo.",
                    codes=_codes(closed),
                )
            )

    def can_mark(self, requests):
        """Whether check_can_mark passes for ``requests``."""
        try:
            self.check_can_mark(requests)
        except UserError:
            # AccessError is a UserError too.
            return False
        return True

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------
    def mark(self, requests, note):
        """Mark ``requests`` as Ny kundinfo and log ``note`` as an internal
        note that notifies nobody."""
        self.check_can_mark(requests)
        note = note.strip() if isinstance(note, str) else ""
        if not note:
            raise UserError(_("Skriv vad som är nytt."))

        # sudo: the flag is server-set (SERVER_SET_FIELDS). No change note:
        # the log line below is it.
        requests.sudo().with_context(skip_change_tracking=True).write(
            {"customer_info_marked": True}
        )
        body = Markup("Ny kundinfo: ") + Markup("<br/>").join(note.splitlines())
        requests._message_log_batch(
            bodies={request.id: body for request in requests},
            message_type="comment",
        )

    def acknowledge(self, requests):
        """Clear the mark on ``requests`` for everyone. Posts nothing."""
        requests.check_access("write")
        marked = requests.filtered("customer_info_marked")
        if marked:
            marked.sudo().with_context(skip_change_tracking=True).write(
                {"customer_info_marked": False}
            )
