from odoo import api, fields, models, _
from odoo.exceptions import ValidationError

from .constants import PRIORITY_CUSTOM, PRIORITY_MAX_WEEKS, PRIORITY_PRESETS


class OnecoreMaintenanceRequestCategory(models.Model):
    _name = "maintenance.request.category"
    _description = "Maintenance Request Category"

    name = fields.Char("Namn", required=True)
    active = fields.Boolean(default=True)
    color = fields.Integer("Färg", default=0)
    # Read by OrderingDepartmentService when a member of Kundcenter creates
    # an ärende in the category.
    kundcenter_orders = fields.Boolean(
        "Kundcenter beställer",
        help="Ärenden som Kundcenter skapar i kategorin räknas som Kundcenters "
        "beställningar, t.ex. nycklar. I andra kategorier förmedlar Kundcenter "
        "bara ärendet och står inte som beställande enhet.",
    )
    default_priority_expanded = fields.Selection(
        PRIORITY_PRESETS,
        string="Standardprioritet",
        help="Nya ärenden i kategorin får prioriteten när ingen annan har valts. "
        "Tomt betyder ingen automatisk prioritet.",
    )
    default_priority_weeks = fields.Integer("Antal veckor")

    @api.constrains("default_priority_expanded", "default_priority_weeks")
    def _check_default_priority_weeks(self):
        for category in self:
            if category.default_priority_expanded != PRIORITY_CUSTOM:
                continue
            if not 1 <= category.default_priority_weeks <= PRIORITY_MAX_WEEKS:
                raise ValidationError(
                    _("Antal veckor måste vara mellan 1 och %s.") % PRIORITY_MAX_WEEKS
                )

    def _default_priority_vals(self) -> dict:
        """The priority values a new ärende in the category gets, empty when
        the category has no default priority."""
        self.ensure_one()
        priority = self.default_priority_expanded
        if not priority:
            return {}
        weeks = self.default_priority_weeks if priority == PRIORITY_CUSTOM else 0
        return {"priority_expanded": priority, "priority_weeks": weeks}
