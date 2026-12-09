from odoo import api, fields, models
from odoo.exceptions import UserError

from .maintenance_team import BUCKET_LABELS
from .services.area_overview_service import AreaOverviewService

# The numbers of an area box, each with its list (views/area_overview_views.xml).
STEWARD_LIST_BUCKETS = ("active", "performed", "new_info", "overdue")


class OnecoreMaintenanceKvvArea(models.Model):
    """Local master of OneCore's kvv areas (kvartersvärdsområden).

    Synced from GET /kvv-areas by the management-area cron (MIM-1967) so the
    request form can show "Nuvarande kvartersvärd" without HTTP on the read
    path (MIM-1869) and without snapshotting the steward on the request —
    vikarie/steward changes in OneCore show up on every request within one
    cron interval. Rows are only written by the sync (sudo); areas removed in
    OneCore are kept, since old requests still reference their code.
    """

    _name = "maintenance.kvv.area"
    _description = "Kvartersvärdsområde (OneCore)"
    _order = "code"

    # Reads and writes key on the code; two rows would split them silently
    # (e.g. a manual cron run overlapping the scheduled one). Declared as
    # models.Constraint: Odoo 19 dropped _sql_constraints and only logs a
    # warning for it, so that form never creates the index.
    _code_uniq = models.Constraint(
        "unique (code)",
        "Kvartersvärdsområdets kod måste vara unik.",
    )

    code = fields.Char("Kod", required=True, index=True)
    name = fields.Char("Namn")
    cost_center_code = fields.Char("Kostnadsställe (kod)")
    cost_center_name = fields.Char("Distrikt")
    responsible_name = fields.Char("Kvartersvärd")
    responsible_email = fields.Char("Kvartersvärd e-post")
    responsible_phone = fields.Char("Kvartersvärd telefon")
    # Distriktschef/biträdande deliberately not here: they are attributes of
    # the cost center, and OneCore will serve them from GET /cost-centers.
    # That card (under MIM-1968) adds its own master keyed on
    # cost_center_code, which the request already carries.
    # Keycloak sub — equals res.users.oauth_uid; kept for the coming
    # "mina områden"-filters (MIM-1969)
    responsible_keycloak_id = fields.Char("Kvartersvärd Keycloak-id")
    synced_at = fields.Datetime("Senast ändrad vid synk", readonly=True)

    @api.depends("code", "name")
    def _compute_display_name(self):
        for area in self:
            area.display_name = area.name or area.code

    @api.model
    def get_overview(self):
        """The overview's district and kvv-area boxes for the current user
        (AreaOverviewService.overview). Counted in the user's own env."""
        self.env["maintenance.request"].check_access("read")
        return AreaOverviewService(self.env).overview()

    def action_open_steward_requests(self):
        """The requests behind one number of the area box (context:
        request_bucket). Returns the bucket's act_window record, which keeps
        its path, so the list survives a new tab, a shared link or Back."""
        self.check_access("read")
        self.ensure_one()
        bucket = self.env.context.get("request_bucket")
        if bucket not in STEWARD_LIST_BUCKETS:
            raise UserError(f"Okänd siffra i kvartersvärdsområdet: {bucket!r}.")
        action = self.env["ir.actions.act_window"]._for_xml_id(
            f"onecore_maintenance_extension.action_steward_{bucket}"
        )
        heading = " ".join(part for part in (self.code, self.responsible_name) if part)
        title = f"{heading}: {BUCKET_LABELS[bucket]}"
        action.update(name=title, display_name=title)
        return action
