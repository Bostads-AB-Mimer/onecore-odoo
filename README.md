# onecore-odoo

## Local development

- Get Odoo 19 up and running locally by following this [guide](https://www.odoo.com/documentation/19.0/administration/on_premise/source.html)
- Clone this repo (duh)
- Run Odoo with `ENV=local python3 odoo-bin --addons-path="addons, {PATH TO onecore-odoo}" -d odoo --db_user={DB_USER} --db_host={DB_HOST} --db_port={DB_PORT} -i base -u onecore_maintenance_extension -u onecore_mail_extension -u onecore_ui -u onecore_web_extension --dev xml`

### Tests

- Run native Odoo test suite with `bash run_tests.sh`
- Navigate to onecore_api and follow README to run ONECore specific tests

## Vendored OCA modules

`helpdesk_mgmt`, `helpdesk_ticket_partner_response`, `helpdesk_ticket_close_inactive` and `helpdesk_type` are copied unchanged from [OCA/helpdesk](https://github.com/OCA/helpdesk/tree/19.0), branch `19.0`, commit `68c7efd786f5f483ce94bd5fee07e464db35fbca` (2026-10-13). License AGPL-3. Mimer-specific changes go in `onecore_helpdesk`, never in these folders.

To update: copy the module folders from a newer commit of the same branch, update the commit above, and upgrade the modules in Odoo.

Note: from `odoo-git-installer` 1.0.49, the `odoo-git-install` job copies every folder with a `__manifest__.py` (and every `onecore_*` folder), and `odoo-module-upgrade` upgrades those that are installed. Neither job installs a new module: after its first release, install it by hand under Appar.

## Deploying to test environment

This assumes you are using [Lens](https://k8slens.dev/), but you can of course use for example `kubectl` instead if you want.
A kubeconfig for connecting to the cluster can be found in [Bitwarden](https://vault.bitwarden.com/#/vault?organizationId=265c1f3b-719f-429e-a890-b11e00f8b5b1&itemId=f197ed0d-250c-41cc-a0ba-b1700099d192&action=view).

- Go to _Workloads_ > _Cron Jobs_ and select the `odoo-test` namespace
- Select `odoo-git-install`, and click "Trigger"
  - You can see logs for the job under _Jobs_ if there are any errors
- Go to _Deployments_, select `odoo`, and click on "Restart"
- When the pod is up and running, log in to https://odoo-test.mimer.nu and manually update the OneCore apps that have been changed (or all of them if you are not sure)

## Enabling SSO with Azure

https://www.odoo.com/documentation/19.0/applications/general/users/azure.html

## Restore backup db

IMPORTANT! When restoring a backup db the owner of the db needs to be `odoo` for Odoo to recognize it.

## Migrations

Whenever you need to make a change to an existing model you need to create a migration to prevent data in that model to be lost. Roughly what you do is this:

- Create a `migrations` folder unless one exists already.

- Increase the version in the manifest file of your module and create a folder inside the migrations folder named {odoo-version}.{module-version}. Eg. if Odoo 19.0 and module version 1.1 the migration folder should be named `19.0.1.1`.

- Inside the migration folder you create your pre-, post- and/or end-scripts. The order of execution if you have several scripts of the same kind is lexical, like this:

  1. `pre-10-do_something.py`
  2. `pre-20-something_else.py`
  3. `post-do_something.py`
  4. `post-something.py`
  5. `end-01-migrate.py`
  6. `end-migrate.py`

- Upgrade your module.

Here's a complete [example](https://github.com/Bostads-AB-Mimer/onecore-odoo/tree/johanneskarlsson/mim-99-testa-migration-manager) of a migration that stores and restores the data of the `phone_number` field in the `maintenance_tenant_option` and `maintenance_tenant` models as the `phone_number` field type is converted from Char to Integer.

### Rollback migrations

I have yet to find a way to rollback migrations so for now I guess we need to create another commit that reverts the changes to the model and create another migration that reverts the changes to the data.

## Message categories in händelseloggen

The chatter filter (Alla / Händelser / Interna noteringar / Kommunikation)
derives its categories from `message_type` and the message subtype — nothing is
stored. **Kommunikation is the catch-all**, so a new `message_type` that is
neither `comment` nor `notification` will show up there by default, in the
filter handläggare read as the tenant conversation.

Before adding a `message_type`, read the comment on the `message_type` field in
`onecore_mail_extension/models/mail_message.py` and classify the new type in
`EXPECTED_CATEGORIES` at the bottom of that same file. The test suite
(`onecore_mail_extension/tests/test_log_category.py`) fails until you do.
