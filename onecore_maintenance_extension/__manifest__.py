# -*- coding: utf-8 -*-

{
    "author": "Bostads-AB-Mimer",
    "name": "ONECore Maintenance Extension",
    "version": "19.0.1.0.16",
    "sequence": 100,
    "category": "Manufacturing/Maintenance",
    "description": "Extends the maintenance module with ONECore features.",
    # auth_oauth: res.users.oauth_uid, read by the ordering-department rules.
    # onecore_base_extension: the Menyanpassning (action_id) field on the
    # user form, which views/res_users_view.xml limits to the start pages.
    # mail: the JS patches and templates in contractor_contact_privacy.
    "depends": [
        "maintenance",
        "onecore_ui",
        "auth_oauth",
        "onecore_base_extension",
        "mail",
    ],
    "summary": "Extends the maintenance module with ONECore features.",
    "website": "https://www.odoo.com/app/maintenance",
    "data": [
        "security/maintenance.xml",
        "security/ir.model.access.csv",
        "views/maintenance_views.xml",
        "views/maintenance_request_category_views.xml",
        "views/maintenance_team_view.xml",
        "views/mobile_view.xml",
        "views/my_district_views.xml",
        "views/my_kvv_area_views.xml",
        "views/area_overview_views.xml",
        "views/maintenance_component_wizard_view.xml",
        "views/backfill_wizard_view.xml",
        "views/close_request_decline_wizard_view.xml",
        "views/cancel_request_wizard_view.xml",
        "views/customer_info_wizard_view.xml",
        "views/res_users_view.xml",
        "views/maintenance_time_report_wizard_views.xml",
        # Load initial Data
        "data/maintenance.team.csv",
        "data/maintenance.request.category.csv",
        "data/mail_message_subtype.xml",
        "data/ir_cron.xml",
        "data/ir_filters.xml",
    ],
    "assets": {
        "web.assets_backend": [
            "onecore_maintenance_extension/static/src/js/*.js",
            "onecore_maintenance_extension/static/src/views/*.xml",
            "onecore_maintenance_extension/static/src/scss/*.scss",
        ],
    },
    "post_init_hook": "_post_init_hook",
    # Auto-installs once maintenance and onecore_ui are installed, and pulls
    # in auth_oauth.
    "auto_install": ["maintenance", "onecore_ui"],
    "license": "LGPL-3",
}
