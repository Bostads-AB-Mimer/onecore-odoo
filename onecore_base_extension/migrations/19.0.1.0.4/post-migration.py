"""Put every internal user, archived ones included, in the inbox group so
their notifications arrive "In Odoo". Users already in the group are skipped,
so the migration can be re-run."""

import logging

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    from odoo import SUPERUSER_ID, api

    env = api.Environment(cr, SUPERUSER_ID, {})
    inbox_group = env.ref("mail.group_mail_notification_type_inbox")
    users = (
        env["res.users"]
        .with_context(active_test=False)
        .search([("share", "=", False), ("group_ids", "not in", inbox_group.id)])
    )
    users._link_inbox_notifications()
    _logger.info("Linked %d internal user(s) to inbox notifications.", len(users))
