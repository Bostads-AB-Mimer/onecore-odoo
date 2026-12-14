"""Set the mail template of the Löst stage on databases that already have it.

The stage is loaded with noupdate="1", so an upgrade creates the template but
never writes it on the existing stage.

Only fills the field when it is empty: a template set in the UI is kept.
"""


def migrate(cr, version):
    from odoo import SUPERUSER_ID, api

    env = api.Environment(cr, SUPERUSER_ID, {})
    stage = env.ref("onecore_helpdesk.stage_solved", raise_if_not_found=False)
    template = env.ref(
        "onecore_helpdesk.mail_template_ticket_solved", raise_if_not_found=False
    )
    if stage and template and not stage.mail_template_id:
        stage.mail_template_id = template
