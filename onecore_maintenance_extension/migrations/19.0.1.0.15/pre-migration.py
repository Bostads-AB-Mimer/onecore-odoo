"""Move leftover address/estate columns on maintenance_request aside.

Renames ``address`` to ``address_pre_2117`` and ``estate`` to
``estate_pre_2117``, so that init_models() creates the columns anew and
computes them for every row. The post-migration copies a renamed value back
where the compute leaves the field empty, then drops the renamed column.

A column is renamed only when it exists and its renamed copy does not, so the
script can be re-run.
"""

import logging

from odoo.tools.sql import column_exists

_logger = logging.getLogger(__name__)

TABLE = "maintenance_request"
# column -> its renamed copy, read back by the post-migration
RENAMED_COLUMNS = {
    "address": "address_pre_2117",
    "estate": "estate_pre_2117",
}


def migrate(cr, version):
    rename_leftover_location_columns(cr)


def rename_leftover_location_columns(cr):
    for column, renamed in RENAMED_COLUMNS.items():
        if not column_exists(cr, TABLE, column):
            _logger.info("%s.%s does not exist, nothing to rename.", TABLE, column)
            continue
        if column_exists(cr, TABLE, renamed):
            _logger.warning(
                "%s.%s already exists; leaving %s.%s as it is.",
                TABLE,
                renamed,
                TABLE,
                column,
            )
            continue
        # Odoo matches indexes by name: an index named for the column would
        # move with the rename and stop Odoo creating one on the new column.
        cr.execute(f'DROP INDEX IF EXISTS "{TABLE}__{column}_index"')
        cr.execute(f'ALTER TABLE {TABLE} RENAME COLUMN "{column}" TO "{renamed}"')
        _logger.info("Renamed %s.%s to %s.", TABLE, column, renamed)
