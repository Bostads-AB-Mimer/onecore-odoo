"""Move ärenden, categories and stored defaults off the removed presets "5" and "10".

"5" (5 dagar) becomes "7" (7 dagar) with 0 weeks; "10" (10 dagar) becomes
Antal veckor with 2 weeks. Every ärende is moved, closed and archived ones
included, and priority_days and priority_label are rewritten to match. Raw SQL
keeps the ORM out: due_date, write_date and write_uid stay as they are, and no
change note is posted.

priority_days and priority_label are created by the 19.0.1.0.12 upgrade's
init_models. On a database below 19.0.1.0.12 they do not exist yet when this
runs, so only priority_expanded and priority_weeks are written and
init_models computes the other two.

Categories get the same mapping on default_priority_expanded and
default_priority_weeks. Databases where the category columns do not exist yet
are skipped.

Stored ir.default rows on "5" or "10" for priority_expanded or
default_priority_expanded are deleted: Odoo does not validate them on read, so
every create would fail. "10" cannot be remapped without a weeks default in
the same scope, so both values are deleted.

The ids of every moved or deleted row are logged, with the old value. Each
statement matches only the removed values, so the script can be re-run.
"""

import json
import logging

from odoo import SUPERUSER_ID, api
from odoo.tools.misc import split_every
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

# Removed preset -> (new preset, weeks).
REMAPPED_PRESETS = {
    "5": ("7", 0),
    "10": (PRIORITY_CUSTOM, 2),
}

# (model, field) whose stored ir.default rows may hold a removed preset.
DEFAULT_FIELDS = [
    ("maintenance.request", "priority_expanded"),
    ("maintenance.request.category", "default_priority_expanded"),
]

LOGGED_IDS_PER_LINE = 500


def migrate(cr, version):
    _remap_requests(cr)
    _remap_categories(cr)
    _delete_stored_defaults(cr)
    # The statements above bypass the ORM cache.
    api.Environment(cr, SUPERUSER_ID, {}).invalidate_all()


def _log_ids(what, old_value, new_value, ids):
    _logger.info(
        "Moved %d %s from priority %s to %s.", len(ids), what, old_value, new_value
    )
    for chunk in split_every(LOGGED_IDS_PER_LINE, sorted(ids)):
        _logger.info(
            "Moved %s from priority %s to %s, ids: %s",
            what,
            old_value,
            new_value,
            ",".join(map(str, chunk)),
        )


def _remap_requests(cr):
    """Move ärenden off the removed presets. Returns the number of rows changed."""
    has_computed_columns = column_exists(
        cr, TABLE, "priority_days"
    ) and column_exists(cr, TABLE, "priority_label")
    changed = 0
    for old_value, (new_value, weeks) in REMAPPED_PRESETS.items():
        values = {"priority_expanded": new_value, "priority_weeks": weeks}
        if has_computed_columns:
            days = priority_days_from(new_value, weeks)
            values["priority_days"] = days
            values["priority_label"] = priority_label_for(days)
        assignments = ", ".join(f"{column} = %s" for column in values)
        cr.execute(
            f"UPDATE {TABLE} SET {assignments} WHERE priority_expanded = %s "
            "RETURNING id",
            (*values.values(), old_value),
        )
        ids = [row[0] for row in cr.fetchall()]
        _log_ids("maintenance request(s)", old_value, new_value, ids)
        changed += len(ids)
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
        cr.execute(
            f"UPDATE {CATEGORY_TABLE} "
            "SET default_priority_expanded = %s, default_priority_weeks = %s "
            "WHERE default_priority_expanded = %s RETURNING id",
            (new_value, weeks, old_value),
        )
        ids = [row[0] for row in cr.fetchall()]
        _log_ids("maintenance category default(s)", old_value, new_value, ids)
        changed += len(ids)
    return changed


def _delete_stored_defaults(cr):
    """Delete ir.default rows that hold a removed preset. Returns the number of
    rows deleted."""
    pairs = tuple(DEFAULT_FIELDS)
    json_values = tuple(json.dumps(value) for value in REMAPPED_PRESETS)
    cr.execute(
        """
        DELETE FROM ir_default d
        USING ir_model_fields f
        WHERE d.field_id = f.id
          AND (f.model, f.name) IN %s
          AND d.json_value IN %s
        RETURNING d.id, f.model, f.name, d.json_value, d.user_id, d.company_id,
                  d.condition
        """,
        (pairs, json_values),
    )
    rows = cr.fetchall()
    for row in rows:
        _logger.info(
            "Deleted ir.default %s for %s.%s with value %s "
            "(user_id %s, company_id %s, condition %s).",
            *row,
        )
    if rows:
        api.Environment(cr, SUPERUSER_ID, {}).registry.clear_cache()
    return len(rows)
