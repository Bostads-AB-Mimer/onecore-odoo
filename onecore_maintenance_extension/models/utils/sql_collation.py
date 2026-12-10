"""ICU collations: set one on a database column, or use one in a query."""

import logging

import psycopg2

from odoo.tools import SQL

_logger = logging.getLogger(__name__)


def ensure_column_collation(
    cr, table: str, column: str, collation: str, icu_locale: str
) -> bool:
    """Give the column the ICU collation, creating the collation if needed.

    Returns True when the column has the collation, and False when the column is
    missing or PostgreSQL refuses, which is logged and does not raise. The
    savepoints don't flush: this runs from ``init()``, in the middle of the
    schema update, where a rollback must not discard pending computations.
    """
    try:
        with cr.savepoint(flush=False):
            cr.execute(
                SQL(
                    "CREATE COLLATION IF NOT EXISTS %s (provider = icu, locale = %s)",
                    SQL.identifier(collation),
                    icu_locale,
                ),
                log_exceptions=False,
            )
    except psycopg2.Error as error:
        _logger.warning(
            "Could not create collation %s for %s.%s: %s",
            collation,
            table,
            column,
            error,
        )
        return False

    cr.execute(
        SQL(
            """
            SELECT c.collname, format_type(a.atttypid, a.atttypmod)
              FROM pg_attribute a
              LEFT JOIN pg_collation c ON c.oid = a.attcollation
             WHERE a.attrelid = to_regclass(%s)
               AND a.attname = %s
               AND NOT a.attisdropped
            """,
            table,
            column,
        )
    )
    row = cr.fetchone()
    if not row:
        _logger.info(
            "%s.%s does not exist, collation %s not set.", table, column, collation
        )
        return False
    current_collation, column_type = row
    if current_collation == collation:
        return True

    try:
        with cr.savepoint(flush=False):
            cr.execute(
                SQL(
                    "ALTER TABLE %s ALTER COLUMN %s TYPE %s COLLATE %s",
                    SQL.identifier(table),
                    SQL.identifier(column),
                    SQL(column_type),
                    SQL.identifier(collation),
                ),
                log_exceptions=False,
            )
            # PostgreSQL drops the column's statistics with the old collation.
            cr.execute(
                SQL("ANALYZE %s (%s)", SQL.identifier(table), SQL.identifier(column)),
                log_exceptions=False,
            )
    except psycopg2.Error as error:
        _logger.warning(
            "Could not set collation %s on %s.%s: %s",
            collation,
            table,
            column,
            error,
        )
        return False

    _logger.info("Set collation %s on %s.%s.", collation, table, column)
    return True


def collation_exists(cr, collation: str) -> bool:
    """Whether the database has the collation, asked once per cursor."""
    key = ("onecore.collation_exists", collation)
    if key not in cr.cache:
        cr.execute(SQL("SELECT 1 FROM pg_collation WHERE collname = %s", collation))
        cr.cache[key] = bool(cr.fetchone())
    return cr.cache[key]


def collate_if_available(cr, expr: SQL, collation: str) -> SQL:
    """The expression in the collation, or as it is when the database lacks it."""
    if not collation_exists(cr, collation):
        return expr
    return SQL("(%s) COLLATE %s", expr, SQL.identifier(collation))
