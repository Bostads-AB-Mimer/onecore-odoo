"""Bring the P1 alarm up to date on databases that already have it.

The template, rule and actions in data/helpdesk_p1_alarm_data.xml are loaded
with noupdate="1", so an upgrade alone never rewrites them. Loading the file in
init mode does, and replaces changes made to them in the UI. No ticket is
touched.
"""


def migrate(cr, version):
    from odoo import SUPERUSER_ID, api
    from odoo.tools import convert_file

    env = api.Environment(cr, SUPERUSER_ID, {})
    convert_file(
        env,
        "onecore_helpdesk",
        "data/helpdesk_p1_alarm_data.xml",
        {},
        "init",
        noupdate=False,
    )
