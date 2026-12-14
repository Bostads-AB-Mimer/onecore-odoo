"""Give the internal note and activity subtypes Odoo's default back.

Earlier versions set `default` on every internal subtype, on every model.
Followers of ärenden get them through onecore_maintenance_extension instead.
Existing follower rows are left as they are.
"""

import logging

_logger = logging.getLogger(__name__)

INTERNAL_SUBTYPE_XMLIDS = ("mail.mt_note", "mail.mt_activities")


def reset_internal_subtype_defaults(env):
    for xmlid in INTERNAL_SUBTYPE_XMLIDS:
        subtype = env.ref(xmlid, raise_if_not_found=False)
        if subtype and subtype.default:
            subtype.default = False
            _logger.info("Reset default to False on subtype %s", xmlid)


def migrate(cr, version):
    from odoo import api, SUPERUSER_ID

    reset_internal_subtype_defaults(api.Environment(cr, SUPERUSER_ID, {}))
