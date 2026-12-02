"""Copy renamed address/estate values back where the compute found nothing.

Restores the old values on rows whose new, computed address is empty: the
compute's address falls back to its estate, so those are the rows where it
found no place at all. A row the compute filled keeps the computed values in
both columns. As the compute does, an empty old address falls back to the old
estate. Then drops the renamed columns.

Skips a renamed column that does not exist, so the script can be re-run.
"""

import logging

from odoo import SUPERUSER_ID, api
from odoo.tools.sql import column_exists

_logger = logging.getLogger(__name__)

TABLE = "maintenance_request"
OLD_ADDRESS = "address_pre_2117"
OLD_ESTATE = "estate_pre_2117"


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    restore_renamed_location_columns(env)


def _old_value(cr, renamed):
    if not column_exists(cr, TABLE, renamed):
        _logger.info("%s.%s does not exist, nothing to restore.", TABLE, renamed)
        return None
    return f"NULLIF(btrim(\"{renamed}\"), '')"


def restore_renamed_location_columns(env):
    cr = env.cr
    # init_models() has written the computes already; nothing is left
    # pending to overwrite a restored value.
    env.flush_all()
    old_address = _old_value(cr, OLD_ADDRESS)
    old_estate = _old_value(cr, OLD_ESTATE)
    if old_address is None and old_estate is None:
        return
    if not (column_exists(cr, TABLE, "address") and column_exists(cr, TABLE, "estate")):
        _logger.warning(
            "%s.address or %s.estate is missing; keeping the renamed columns.",
            TABLE,
            TABLE,
        )
        return

    new_estate = old_estate or "NULL"
    new_address = f"COALESCE({old_address or 'NULL'}, {new_estate})"
    cr.execute(
        f"""
        UPDATE {TABLE}
           SET address = {new_address},
               estate = {new_estate}
         WHERE address IS NULL
           AND {new_address} IS NOT NULL
        """
    )
    _logger.info(
        "Restored old address/estate on %s %s rows the compute left empty.",
        cr.rowcount,
        TABLE,
    )
    for renamed in (OLD_ADDRESS, OLD_ESTATE):
        if column_exists(cr, TABLE, renamed):
            cr.execute(f'ALTER TABLE {TABLE} DROP COLUMN "{renamed}"')
            _logger.info("Dropped %s.%s.", TABLE, renamed)
    env.invalidate_all()
