{
    "author": "Bostads-AB-Mimer",
    "name": "ONECore Helpdesk",
    "version": "19.0.1.3.0",
    "sequence": 100,
    "category": "ONECore",
    "summary": "IT tickets on top of OCA helpdesk_mgmt",
    "description": "Mimer-specific configuration for IT tickets (teams, stages, "
    "categories, automations), built on the vendored OCA helpdesk modules. "
    "Separate from the property work orders in onecore_maintenance_extension.",
    "depends": [
        "base_automation",
        "helpdesk_mgmt",
        "helpdesk_ticket_partner_response",
        "helpdesk_ticket_close_inactive",
    ],
    "data": [
        "security/ir.model.access.csv",
        "security/helpdesk_security.xml",
        "views/helpdesk_ticket_form_views.xml",
        "views/helpdesk_ticket_category_views.xml",
        "views/helpdesk_ticket_team_views.xml",
        "views/helpdesk_ticket_views.xml",
        "views/portal_templates.xml",
        "views/portal_my_tickets_templates.xml",
        "views/helpdesk_menus.xml",
        "data/helpdesk_priority_data.xml",
        "data/helpdesk_status_mail_data.xml",
        "data/helpdesk_it_team_data.xml",
        "data/helpdesk_mail_alias_data.xml",
        "data/helpdesk_it_form_data.xml",
        "data/helpdesk_p1_alarm_data.xml",
    ],
    "assets": {
        "web.assets_backend": [
            "onecore_helpdesk/static/src/properties/**/*",
        ],
        "web.assets_frontend": [
            "onecore_helpdesk/static/src/portal/**/*",
        ],
    },
    "installable": True,
    "auto_install": False,
    "license": "AGPL-3",
}
