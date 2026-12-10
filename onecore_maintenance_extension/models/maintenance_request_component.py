import uuid
from datetime import datetime

import pytz

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from .services import ComponentEventSyncService, ExternalContractorService

OUTCOMES = [
    ("REPAIRED", "Reparerad"),
    ("REPLACED", "Utbytt"),
    ("REMEDIED", "Åtgärdad"),
    ("RENEWED", "Förnyad"),
    ("NO_ACTION", "Ingen åtgärd"),
]
# The outcomes offered per category type, in button order. Surfaces are
# Åtgärdad (mended) or Förnyad (repainted, re-papered, relaid).
EQUIPMENT_OUTCOMES = ("REPAIRED", "REPLACED", "NO_ACTION")
SURFACE_OUTCOMES = ("REMEDIED", "RENEWED", "NO_ACTION")
# OneCore stores only REPAIRED and REPLACED; a surface reads them as these
SURFACE_OUTCOMES_FROM_CORE = {"REPAIRED": "REMEDIED", "REPLACED": "RENEWED"}

# Where the outcome is in the sync to OneCore. Empty: nothing to send.
SYNC_STATES = [
    ("pending", "Väntar"),
    ("synced", "Synkad"),
    ("failed", "Misslyckad"),
    ("rejected", "Nekad"),
]
RENEWAL_FIELDS = ("renewal_ncs_code", "renewal_subtype_id", "renewal_subtype_name")
REPLACEMENT_FIELDS = (
    "replacement_model_id",
    "replacement_model_name",
    "replacement_serial_number",
    "replacement_installation_date",
)
# The day a new component's installation date can't be after
REPLACEMENT_TZ = pytz.timezone("Europe/Stockholm")
SYNC_CRON = "onecore_maintenance_extension.ir_cron_sync_component_events"
# Set by the server: write() drops a non-superuser's values, create()
# overwrites them after the rows exist
SERVER_SET_FIELDS = frozenset(
    {
        "outcome_user_id",
        "outcome_recorded_at",
        "sync_state",
        "sync_error",
        "core_event_id",
        "replacement_component_id",
        "sync_attempted_at",
        "auto_matched",
    }
)


class MaintenanceRequestComponent(models.Model):
    """A OneCore component that an ärende concerns, with a note.

    Space and name are snapshots taken when the component was selected, so
    the ärende still reads correctly when OneCore is down or the component
    is later renamed or uninstalled. The link itself lives only in Odoo.
    """

    _name = "maintenance.request.component"
    _description = "Komponent på ärende"
    _rec_name = "component_name"
    _order = "space_sequence, component_name, id"

    _component_uniq = models.Constraint(
        "unique (maintenance_request_id, onecore_component_id)",
        "Komponenten är redan vald på ärendet.",
    )

    maintenance_request_id = fields.Many2one(
        "maintenance.request", string="Ärende", required=True, ondelete="cascade"
    )
    onecore_component_id = fields.Char("Komponent-id (OneCore)", required=True)
    installation_id = fields.Char("Installations-id (OneCore)")
    # The OneCore id of the object the rooms were loaded for, whatever its
    # kind; compared with the ärende's component_source_id
    rental_id = fields.Char(
        "Objekt-id (OneCore)",
        help="Lägenhetens hyresobjekts-id, underhållsenhetens objekt-id eller "
        "lokalens id i OneCore.",
    )
    space_id = fields.Char("Utrymmes-id (OneCore)")
    space_name = fields.Char("Utrymme")
    # Position of the space in the grid, so the notes under the description
    # follow the same order without knowing the spaces.
    space_sequence = fields.Integer("Utrymmesordning")
    component_name = fields.Char("Komponent", required=True)
    # Shown under the name; tells two of the same type apart
    subtype_name = fields.Char("Undertyp")
    subtype_xpand_code = fields.Char("Undertyp, Xpand-kod")
    category_type = fields.Char("Kategorityp")
    note = fields.Text("Anteckning")
    # Ticked by the server from a Mina sidor fault report's equipment code
    auto_matched = fields.Boolean("Automatiskt förbockad", readonly=True, copy=False)

    # Registered with "Markera som utförd". outcome_user_id and
    # outcome_recorded_at are set by the server to whoever changes the
    # outcome or its note, and when.
    outcome = fields.Selection(OUTCOMES, string="Utfall")
    outcome_note = fields.Text("Vad som gjordes")
    # Snapshot of the OneCore action chosen with the outcome, e.g. "Byte"
    outcome_action = fields.Char("Åtgärd")
    outcome_line = fields.Char("Utfallsrad", compute="_compute_outcome_line")
    outcome_user_id = fields.Many2one("res.users", string="Utfall registrerat av")
    outcome_recorded_at = fields.Datetime("Utfall registrerat", readonly=True)
    # Only with Förnyad: what the surface got instead, empty when unchanged
    renewal_ncs_code = fields.Char("Ny färg (NCS)", size=15)
    renewal_subtype_id = fields.Char("Nytt material, id (OneCore)")
    renewal_subtype_name = fields.Char("Nytt material")
    # Only with Utbytt: the new component. Sent to OneCore once the model is
    # known; the new component's id is OneCore's answer.
    replacement_model_id = fields.Char("Ny modell, id (OneCore)")
    replacement_model_name = fields.Char("Ny modell")
    replacement_serial_number = fields.Char("Nytt serienummer")
    replacement_installation_date = fields.Date("Installationsdatum, ny komponent")
    replacement_component_id = fields.Char(
        "Ny komponent, id (OneCore)", readonly=True, copy=False
    )

    # The outcome as a component event in OneCore, sent by the sync cron
    sync_state = fields.Selection(
        SYNC_STATES, string="Synk till OneCore", index=True, readonly=True, copy=False
    )
    sync_error = fields.Text("Synkfel", readonly=True, copy=False)
    core_event_id = fields.Char("Händelse-id (OneCore)", readonly=True, copy=False)
    sync_attempted_at = fields.Datetime("Senast skickad", readonly=True, copy=False)

    @api.constrains("outcome", "category_type")
    def _check_outcome_fits_category_type(self):
        for component in self:
            if component.outcome and component.outcome not in dict(
                component._outcome_options()
            ):
                raise ValidationError(
                    _("Utfallet går inte att välja för %s.", component._summary_name())
                )

    @api.constrains(*REPLACEMENT_FIELDS)
    def _check_replacement(self):
        for component in self:
            error = component._replacement_error(
                component.replacement_model_id,
                component.replacement_model_name,
                component.replacement_installation_date,
            )
            if error:
                raise ValidationError(error)

    def _replacement_error(self, model_id, model_name, installation_date):
        """Why a new component with these details can't be stored, or None:
        the model id must be a UUID, a model needs its name and installation
        date, and the date can't be after today in Sweden.

        :param installation_date: a date or False
        """
        self.ensure_one()
        name = self._summary_name()
        if model_id:
            try:
                uuid.UUID(model_id)
            except ValueError:
                model_id = None
            if not model_id or not model_name:
                return f"Modellen för {name} kunde inte läsas. Välj modellen igen."
        if installation_date and installation_date > datetime.now(REPLACEMENT_TZ).date():
            return (
                f"Installationsdatumet för {name} kan inte vara senare än i dag. Ange "
                "dagen den nya komponenten installerades."
            )
        if model_id and not installation_date:
            return (
                f"Installationsdatum saknas för {name}. Ange dagen den nya "
                "komponenten installerades."
            )
        return None

    def _check_replacement_kept(self, vals):
        """Refuse vals that would take Utbytt or the new component's details
        from a row OneCore has already replaced. A value written unchanged
        passes."""
        if "outcome" not in vals and not any(field in vals for field in REPLACEMENT_FIELDS):
            return
        for component in self.filtered("replacement_component_id"):
            leaves = (
                component.outcome == "REPLACED"
                and "outcome" in vals
                and (vals["outcome"] or False) != "REPLACED"
            )
            if leaves or any(
                field in vals
                and (component[field] or False) != component._comparable(field, vals[field])
                for field in REPLACEMENT_FIELDS
            ):
                raise UserError(
                    f"{ComponentEventSyncService._work_order(component)}: "
                    f"{component._summary_name()} är redan utbytt i OneCore. Utfallet "
                    "och den nya komponenten kan inte ändras. Kontakta en "
                    "administratör om bytet är fel."
                )

    def _outcome_options(self):
        """[(key, label)] of the outcomes this component can get, in button
        order. A component without a category type counts as equipment."""
        self.ensure_one()
        keys = SURFACE_OUTCOMES if self.category_type == "SURFACE" else EQUIPMENT_OUTCOMES
        labels = dict(self._fields["outcome"]._description_selection(self.env))
        return [(key, labels[key]) for key in keys]

    @api.depends(
        "outcome",
        "outcome_action",
        "outcome_note",
        "category_type",
        *RENEWAL_FIELDS,
        *REPLACEMENT_FIELDS,
        "replacement_component_id",
    )
    def _compute_outcome_line(self):
        for component in self:
            if not component.outcome:
                component.outcome_line = False
                continue
            line = component._outcome_text()
            if component.outcome_note:
                line = f"{line} · {component.outcome_note}"
            component.outcome_line = line

    def _outcome_from_core(self, core_outcome):
        """The Odoo outcome of a OneCore outcome for this component's
        category type, False when it has none."""
        self.ensure_one()
        if core_outcome not in ("REPAIRED", "REPLACED"):
            return False
        if self.category_type == "SURFACE":
            return SURFACE_OUTCOMES_FROM_CORE[core_outcome]
        return core_outcome

    def _outcome_text(self):
        """The outcome's label with the action, then a new colour and
        material after Förnyad, e.g. 'Förnyad (Målning), ny färg S 1002-Y',
        or the new component after Utbytt."""
        self.ensure_one()
        text = dict(self._outcome_options())[self.outcome]
        if self.outcome_action:
            text = f"{text} ({self.outcome_action})"
        if self.outcome == "RENEWED":
            if self.renewal_ncs_code:
                text = f"{text}, ny färg {self.renewal_ncs_code}"
            if self.renewal_subtype_name:
                text = f"{text}, nytt material {self.renewal_subtype_name}"
        elif self.outcome == "REPLACED":
            text = f"{text}{self._replacement_text()}"
        return text

    def _replacement_text(self):
        """', ny modell X, serienummer Y, installerad Z, ny komponent W' with
        the parts that are set, or ', ny komponent saknas' without a model."""
        self.ensure_one()
        if not self.replacement_model_id:
            return ", ny komponent saknas"
        text = ""
        if self.replacement_model_name:
            text = f"{text}, ny modell {self.replacement_model_name}"
        if self.replacement_serial_number:
            text = f"{text}, serienummer {self.replacement_serial_number}"
        if self.replacement_installation_date:
            text = f"{text}, installerad {self.replacement_installation_date.isoformat()}"
        if self.replacement_component_id:
            text = f"{text}, ny komponent {self.replacement_component_id}"
        return text

    def _summary_name(self):
        """Name, subtype and space, e.g. 'Spis – Elspis (Kök)'."""
        self.ensure_one()
        name = self.component_name
        if self.subtype_name:
            name = f"{name} – {self.subtype_name}"
        if self.space_name:
            name = f"{name} ({self.space_name})"
        return name

    # Contractors may not change components once the ärende is in Utförd,
    # Avslutad or Återsänd (restricted_external)
    def _check_contractor_may_change(self, requests):
        if self.env.su:
            return
        service = ExternalContractorService(self.env)
        if not service.is_external_contractor():
            return
        restricted_stages = service.restricted_stages()
        # sudo only to read the stage; the record rules still decide access
        for request in requests.sudo():
            if request.stage_id in restricted_stages:
                raise AccessError(
                    _(
                        "Entreprenörer kan inte ändra komponenter på ett ärende som är %s.",
                        request.stage_id.name,
                    )
                )

    def _stamp_outcome_user(self):
        """Set outcome_user_id and outcome_recorded_at to the current user and
        time on components with an outcome, and clear both on components
        without one."""
        with_outcome = self.filtered("outcome")
        to_clear = (self - with_outcome).filtered(
            lambda c: c.outcome_user_id or c.outcome_recorded_at
        )
        if with_outcome:
            super(MaintenanceRequestComponent, with_outcome).write(
                {
                    "outcome_user_id": self.env.uid,
                    "outcome_recorded_at": fields.Datetime.now(),
                }
            )
        if to_clear:
            super(MaintenanceRequestComponent, to_clear).write(
                {"outcome_user_id": False, "outcome_recorded_at": False}
            )

    def _queue_events(self, old_event_types=None, trigger=True):
        """Queue the components whose event type changed for the sync cron:
        pending when the new outcome is sent to OneCore, empty when it isn't,
        both without the last result. Triggers the cron once when any
        component is pending.

        :param old_event_types: {id: event type or None} from before the
            write; None (create) takes every component
        :param trigger: False leaves triggering the cron to the caller
        """
        pending_ids, cleared_ids = [], []
        for component in self:
            event_type = ComponentEventSyncService.event_type(component)
            if old_event_types is not None and event_type == old_event_types[component.id]:
                continue
            if event_type:
                pending_ids.append(component.id)
            elif (
                component.sync_state
                or component.sync_error
                or component.core_event_id
                or component.replacement_component_id
                or component.sync_attempted_at
            ):
                cleared_ids.append(component.id)
        no_result = {
            "sync_error": False,
            "core_event_id": False,
            "replacement_component_id": False,
            "sync_attempted_at": False,
        }
        if cleared_ids:
            super(MaintenanceRequestComponent, self.browse(cleared_ids)).write(
                {"sync_state": False, **no_result}
            )
        if pending_ids:
            super(MaintenanceRequestComponent, self.browse(pending_ids)).write(
                {"sync_state": "pending", **no_result}
            )
            if trigger:
                self._trigger_sync()

    def _queue_again(self):
        """Put the failed and rejected rows back in the queue without their
        last result, as when their outcome was saved, and trigger the sync
        cron when any row waits to be sent."""
        self.filtered(lambda c: c.sync_state in ("failed", "rejected"))._queue_events(
            trigger=False
        )
        if self.filtered(lambda c: c.sync_state == "pending"):
            self._trigger_sync()

    @api.model
    def _trigger_sync(self):
        """Run the sync cron once this transaction is committed."""
        cron = self.env.ref(SYNC_CRON, raise_if_not_found=False)
        if cron:
            cron.sudo()._trigger()

    @api.model
    def _cron_sync_component_events(self):
        """Scheduled action (every 15 minutes, and triggered by every queued
        outcome): send the queued outcomes to OneCore as component events."""
        return ComponentEventSyncService(self.env).sync_queued()

    @api.model_create_multi
    def create(self, vals_list):
        vals_list = [self._stripped_replacement(vals) for vals in vals_list]
        records = super().create(vals_list)
        # After create: the ärende may come from a context default, not vals.
        # For the same reason the stamps and the queue overwrite the
        # server-set fields on the created rows, whatever vals said.
        self._check_contractor_may_change(records.maintenance_request_id)
        if not self.env.su:
            records._stamp_outcome_user()
            auto_matched = records.filtered("auto_matched")
            if auto_matched:
                super(MaintenanceRequestComponent, auto_matched).write(
                    {"auto_matched": False}
                )
        records._queue_events()
        return records

    def write(self, vals):
        vals = self._stripped_replacement(vals)
        self._check_replacement_kept(vals)
        if "outcome" in vals and "outcome_action" not in vals:
            moved = self.filtered(
                lambda c: c.outcome_action
                and (c.outcome or False) != (vals["outcome"] or False)
            )
            if moved:
                rest = self - moved
                result = moved.write({**vals, "outcome_action": False})
                return rest.write(vals) if rest else result
        requests = self.maintenance_request_id
        if vals.get("maintenance_request_id"):
            requests |= self.env["maintenance.request"].browse(
                vals["maintenance_request_id"]
            )
        self._check_contractor_may_change(requests)
        # outcome_user_id follows the work: set on the components whose
        # outcome or note changes, kept where both are written unchanged
        changed = self.browse()
        if not self.env.su:
            vals = self._without_server_set(vals)
            changed = self.filtered(lambda c: c._outcome_changes(vals))
        old_event_types = (
            {c.id: ComponentEventSyncService.event_type(c) for c in self}
            if "outcome" in vals or "replacement_model_id" in vals
            else None
        )
        result = super().write(vals)
        changed._stamp_outcome_user()
        if old_event_types is not None:
            self._queue_events(old_event_types)
        return result

    @staticmethod
    def _stripped_replacement(vals):
        """vals with the new component's texts stripped, False when blank."""
        texts = ("replacement_model_id", "replacement_model_name", "replacement_serial_number")
        if not any(isinstance(vals.get(field), str) for field in texts):
            return vals
        return {
            **vals,
            **{
                field: vals[field].strip() or False
                for field in texts
                if isinstance(vals.get(field), str)
            },
        }

    @staticmethod
    def _without_server_set(vals):
        return {key: value for key, value in vals.items() if key not in SERVER_SET_FIELDS}

    def _outcome_changes(self, vals):
        """Whether vals change this component's outcome, action, note or
        what the outcome put in place."""
        self.ensure_one()
        return any(
            field in vals
            and (self[field] or False) != self._comparable(field, vals[field])
            for field in (
                "outcome",
                "outcome_action",
                "outcome_note",
                *RENEWAL_FIELDS,
                *REPLACEMENT_FIELDS,
            )
        )

    def _comparable(self, field, value):
        """value as the record holds it: a date for a date field written as
        a string. A value that doesn't parse is returned as is."""
        if value and self._fields[field].type == "date":
            try:
                return fields.Date.to_date(value)
            except ValueError:
                return value
        return value or False

    def unlink(self):
        self._check_contractor_may_change(self.maintenance_request_id)
        return super().unlink()
