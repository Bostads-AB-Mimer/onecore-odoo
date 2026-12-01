"""Drop leftover address/estate columns on maintenance_request.

Until September 2024 ``address`` and ``estate`` were stored Char fields on
maintenance.request. They then became non-stored related fields, and Odoo
leaves the column of a field that stops being stored in place. Now they are
stored computes again. Odoo computes a stored compute for existing rows only
when it creates the column (Field.update_db returns whether the column is
new), so a leftover column would keep NULL or 2024 values on every existing
ärende.

Dropping the columns here, before init_models(), makes Odoo create them anew
and compute them for every row. Each column is guarded, so the script is a
no-op where they don't exist and can be re-run.
"""

import logging

from odoo.tools.sql import column_exists

_logger = logging.getLogger(__name__)

TABLE = "maintenance_request"
LOCATION_COLUMNS = ("address", "estate")


def migrate(cr, version):
    drop_leftover_location_columns(cr)


def drop_leftover_location_columns(cr):
    for column in LOCATION_COLUMNS:
        if not column_exists(cr, TABLE, column):
            _logger.info("%s.%s does not exist, nothing to drop.", TABLE, column)
            continue
        cr.execute(f'ALTER TABLE {TABLE} DROP COLUMN "{column}"')
        _logger.info("Dropped %s.%s so it is recomputed.", TABLE, column)
