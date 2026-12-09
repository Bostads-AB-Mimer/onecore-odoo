"""Makulera / Återöppna: cancel an ärende with a reason, and reopen it.

A cancelled ärende has archive = True and keeps its stage. Cancelling hides
it from Mina sidor; reopening shows it again only when the cancel hid it
(cancel_hid_from_my_pages).
"""

from markupsafe import Markup

from odoo import _
from odoo.exceptions import UserError

from .external_contractor_service import ExternalContractorService
from .maintenance_workflow_service import MaintenanceStageManager


def _codes(requests):
    return ", ".join(f"od-{request.id}" for request in requests)


class CancellationService:
    """Owns the rules for cancelling and reopening ärenden."""

    def __init__(self, env):
        self.env = env

    # ------------------------------------------------------------------
    # Checks
    # ------------------------------------------------------------------
    def _check_may_cancel_or_reopen(self, requests):
        requests.check_access("write")
        if ExternalContractorService(self.env).is_external_contractor():
            raise UserError(
                _("Du har inte behörighet att makulera eller återöppna ärenden.")
            )

    def closed_requests(self, requests):
        """The ärenden in Avslutad, which cannot be cancelled. Empty when the
        Avslutad stage's xml-id is missing."""
        closed_stage = MaintenanceStageManager(self.env).get_closed_stage()
        if not closed_stage:
            return requests.browse()
        return requests.filtered(lambda request: request.stage_id == closed_stage)

    def check_can_change(self, requests):
        """Raise UserError unless the current user may cancel ``requests``."""
        self._check_may_cancel_or_reopen(requests)
        if not MaintenanceStageManager(self.env).get_closed_stage():
            raise UserError(
                _(
                    "Statusen Avslutad saknas, så det går inte att avgöra om "
                    "%(codes)s kan makuleras. Kontakta en systemadministratör.",
                    codes=_codes(requests),
                )
            )
        closed = self.closed_requests(requests)
        if closed:
            raise UserError(
                _(
                    "%(codes)s är avslutat och kan inte makuleras.",
                    codes=_codes(closed),
                )
            )

    def can_change(self, requests):
        """Whether check_can_change passes for ``requests``."""
        try:
            self.check_can_change(requests)
        except UserError:
            return False
        return True

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------
    def cancel(self, requests, reason):
        """Cancel ``requests`` with ``reason``, logged without notifying anyone.

        Ärenden that are already cancelled are left as they are.
        """
        self.check_can_change(requests)
        reason = reason.strip() if isinstance(reason, str) else ""
        if not reason:
            raise UserError(_("Ange ett skäl till makuleringen."))

        to_cancel = requests.filtered(lambda request: not request.archive)
        if not to_cancel:
            return
        # Grouped by whether the cancel itself hides the ärende on Mina sidor,
        # so a reopen only shows the ones it hid.
        by_flag = to_cancel.grouped(lambda request: not request.hidden_from_my_pages)
        for hides, records in by_flag.items():
            # sudo: archive is written only here and in reopen(). No change
            # note: the log line below is it.
            records.sudo().with_context(skip_change_tracking=True).write(
                {
                    "archive": True,
                    "hidden_from_my_pages": True,
                    "cancel_hid_from_my_pages": hides,
                }
            )

        body = Markup("Makulerad. Skäl: ") + Markup("<br/>").join(
            reason.splitlines()
        )
        to_cancel._message_log_batch(
            bodies={request.id: body for request in to_cancel}
        )

    def reopen(self, requests):
        """Reopen cancelled ``requests`` in the stage they had.

        Shows an ärende on Mina sidor again only when the cancel hid it.
        """
        self._check_may_cancel_or_reopen(requests)
        to_reopen = requests.filtered("archive")
        if not to_reopen:
            return
        by_flag = to_reopen.grouped("cancel_hid_from_my_pages")
        for unhide, records in by_flag.items():
            vals = {"archive": False, "cancel_hid_from_my_pages": False}
            if unhide:
                vals["hidden_from_my_pages"] = False
            records.sudo().with_context(skip_change_tracking=True).write(vals)

        body = Markup("Återöppnad")
        to_reopen._message_log_batch(
            bodies={request.id: body for request in to_reopen}
        )
