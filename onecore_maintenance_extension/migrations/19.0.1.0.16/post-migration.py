"""Stamp last_supplier_message_at on requests that already hold supplier notes.

message_post stamps the newest flagged note by an external contractor from now
on. This backfill gives existing requests the same stamp from their notes, so
supplier_message_unread is True exactly where such a note is newer than
Mimer's last acknowledgement (supplier_dialog_ack_at). Closed and archived
requests are included, and so are notes by contractors archived since.

Only moves a stamp forward, so it can be re-run and never undoes an
acknowledgement made after the upgrade.
"""

import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)

BATCH_SIZE = 1000


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    changed = backfill_supplier_messages(env)
    _logger.info(
        "Stamped last_supplier_message_at on %d maintenance request(s).", changed
    )


def backfill_supplier_messages(env):
    """Stamp each request with its newest supplier note.

    Returns the number of requests whose stamp changed.
    """
    note_subtype = env.ref("mail.mt_note", raise_if_not_found=False)
    if not note_subtype:
        _logger.warning("mail.mt_note is missing; no supplier notes to backfill.")
        return 0

    # active_test=False: notes by contractors archived since still count.
    Request = env["maintenance.request"].sudo().with_context(active_test=False)
    Message = env["mail.message"].sudo().with_context(active_test=False)
    domain = [
        ("model", "=", "maintenance.request"),
        ("res_id", "!=", False),
        ("message_type", "=", "comment"),
        ("subtype_id", "=", note_subtype.id),
        ("author_id", "!=", False),
        ("informs_opposite_party", "=", True),
        ("date", "!=", False),
    ]
    env.flush_all()

    latest_by_request = {}
    last_id = 0
    while True:
        batch = Message.search(
            domain + [("id", ">", last_id)], order="id", limit=BATCH_SIZE
        )
        if not batch:
            break
        last_id = batch[-1].id
        for note in Request._supplier_dialog_notes(batch):
            latest = latest_by_request.get(note.res_id)
            if not latest or note.date > latest:
                latest_by_request[note.res_id] = note.date
        env.invalidate_all()

    if not latest_by_request:
        return 0

    request_ids = list(latest_by_request)
    changed_ids = []
    for start in range(0, len(request_ids), BATCH_SIZE):
        ids = request_ids[start : start + BATCH_SIZE]
        # Raw SQL: write() on maintenance.request runs the stage rules and
        # the change notes. The WHERE moves a stamp forward only.
        env.cr.execute(
            """
            UPDATE maintenance_request mr
               SET last_supplier_message_at = v.latest
              FROM unnest(%s::int[], %s::timestamp[]) AS v(id, latest)
             WHERE mr.id = v.id
               AND (mr.last_supplier_message_at IS NULL
                    OR mr.last_supplier_message_at < v.latest)
            RETURNING mr.id
            """,
            (ids, [latest_by_request[request_id] for request_id in ids]),
        )
        changed_ids.extend(row[0] for row in env.cr.fetchall())

    if changed_ids:
        # The UPDATE bypasses the ORM, so the stored flag is recomputed here.
        env.invalidate_all()
        records = Request.browse(changed_ids)
        env.add_to_compute(Request._fields["supplier_message_unread"], records)
        env.flush_all()
    return len(changed_ids)
