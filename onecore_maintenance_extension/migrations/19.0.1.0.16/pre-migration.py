"""Add maintenance_request.supplier_message_unread before init_models() does.

For a new stored computed field Odoo computes every row, which also moves
write_date and write_uid on all requests (OneCore shows write_date as "last
changed"). With the column in place it computes nothing; the post-migration
sets the flag on the requests that hold supplier notes.

Does nothing when the column exists, so the script can be re-run.
"""

from odoo.tools.sql import column_exists


def migrate(cr, version):
    if column_exists(cr, "maintenance_request", "supplier_message_unread"):
        return
    # DEFAULT fills the existing rows without rewriting the table; the ORM
    # supplies the value from then on.
    cr.execute(
        "ALTER TABLE maintenance_request "
        "ADD COLUMN supplier_message_unread boolean DEFAULT false"
    )
    cr.execute(
        "ALTER TABLE maintenance_request "
        "ALTER COLUMN supplier_message_unread DROP DEFAULT"
    )
