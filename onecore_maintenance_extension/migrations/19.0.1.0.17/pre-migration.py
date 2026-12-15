"""Move ärenden and categories off the removed presets "5" and "10".

"5" (5 dagar) becomes "7" (7 dagar); "10" (10 dagar) becomes Antal veckor
with 2 weeks. Every ärende is moved, closed and archived ones included, and
priority_days and priority_label are rewritten to match. Raw SQL keeps the
ORM out: due_date, write_date and write_uid stay as they are, and no change
note is posted.

Categories get the same mapping on default_priority_expanded, with
default_priority_weeks 2 for "10". Databases where the category columns do
not exist yet are skipped.

Each UPDATE matches only the removed values, so the script can be re-run.
"""

import logging

from odoo import SUPERUSER_ID, api
from odoo.tools.sql import column_exists

from odoo.addons.onecore_maintenance_extension.models.constants import (
    PRIORITY_CUSTOM,
)
from odoo.addons.onecore_maintenance_extension.models.utils.priority import (
    priority_days_from,
    priority_label_for,
)

_logger = logging.getLogger(__name__)

TABLE = "maintenance_request"
CATEGORY_TABLE = "maintenance_request_category"

# Removed preset -> (new preset, weeks). Weeks are used only for PRIORITY_CUSTOM.
REMAPPED_PRESETS = {
    "5": ("7", 0),
    "10": (PRIORITY_CUSTOM, 2),
}


def migrate(cr, version):
    _remap_requests(cr)
    _remap_categories(cr)
    # The UPDATEs bypass the ORM cache.
    api.Environment(cr, SUPERUSER_ID, {}).invalidate_all()


def _remap_requests(cr):
    """Move ärenden off the removed presets. Returns the number of rows changed."""
    changed = 0
    for old_value, (new_value, weeks) in REMAPPED_PRESETS.items():
        days = priority_days_from(new_value, weeks)
        values = {
            "priority_expanded": new_value,
            "priority_days": days,
            "priority_label": priority_label_for(days),
        }
        if new_value == PRIORITY_CUSTOM:
            values["priority_weeks"] = weeks
        assignments = ", ".join(f"{column} = %s" for column in values)
        cr.execute(
            f"UPDATE {TABLE} SET {assignments} WHERE priority_expanded = %s",
            (*values.values(), old_value),
        )
        changed += cr.rowcount
    _logger.info(
        "Moved %d maintenance request(s) off the priorities 5 and 10 dagar.", changed
    )
    return changed


def _remap_categories(cr):
    """Move category defaults off the removed presets. Returns the number of
    rows changed, or 0 when the category priority columns do not exist."""
    if not (
        column_exists(cr, CATEGORY_TABLE, "default_priority_expanded")
        and column_exists(cr, CATEGORY_TABLE, "default_priority_weeks")
    ):
        return 0
    changed = 0
    for old_value, (new_value, weeks) in REMAPPED_PRESETS.items():
        values = {"default_priority_expanded": new_value}
        if new_value == PRIORITY_CUSTOM:
            values["default_priority_weeks"] = weeks
        assignments = ", ".join(f"{column} = %s" for column in values)
        cr.execute(
            f"UPDATE {CATEGORY_TABLE} SET {assignments} "
            "WHERE default_priority_expanded = %s",
            (*values.values(), old_value),
        )
        changed += cr.rowcount
    _logger.info(
        "Moved %d maintenance category default(s) off the priorities 5 and 10 dagar.",
        changed,
    )
    return changed
