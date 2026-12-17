"""Turn the old call notes on ärenden into internal notes.

The phone button posts "Ringde hyresgästen på …" as a comment with
mail.mt_note, like Logga notering. Older call notes were posted as
notification with mail.mt_note, which the log's default view hides. This
script sets those to comment.

A note matches only when its body starts with the sentence, with or without a
<p> wrapper, so a change note that quotes the sentence stays as it is. Raw SQL
keeps the ORM out: write_date and write_uid stay as they are, and no change
note is posted. The ids of the moved messages are logged. Only notifications
match, so the script can be re-run.
"""

import logging

from odoo import SUPERUSER_ID, api
from odoo.tools.misc import split_every

_logger = logging.getLogger(__name__)

CALL_NOTE_BODY_PATTERN = "^(<p>)?Ringde hyresgästen på "

LOGGED_IDS_PER_LINE = 500


def migrate(cr, version):
    cr.execute(
        "SELECT res_id FROM ir_model_data WHERE module = 'mail' AND name = 'mt_note'"
    )
    row = cr.fetchone()
    if not row:
        _logger.info("No mail.mt_note subtype, no call notes moved.")
        return
    note_subtype_id = row[0]
    cr.execute(
        """
        UPDATE mail_message
           SET message_type = 'comment'
         WHERE model = 'maintenance.request'
           AND message_type = 'notification'
           AND subtype_id = %s
           AND body ~ %s
        RETURNING id
        """,
        (note_subtype_id, CALL_NOTE_BODY_PATTERN),
    )
    ids = sorted(r[0] for r in cr.fetchall())
    _logger.info("Moved %d call note(s) from notification to comment.", len(ids))
    for chunk in split_every(LOGGED_IDS_PER_LINE, ids):
        _logger.info(
            "Moved call notes from notification to comment, ids: %s",
            ",".join(map(str, chunk)),
        )
    if ids:
        # The statement above bypasses the ORM cache.
        api.Environment(cr, SUPERUSER_ID, {}).invalidate_all()
