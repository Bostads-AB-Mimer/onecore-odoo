/** @odoo-module **/

import { patch } from "@web/core/utils/patch";
import { FormController } from "@web/views/form/form_controller";
import { _t } from "@web/core/l10n/translation";
import { ConfirmationDialog } from "@web/core/confirmation_dialog/confirmation_dialog";

// Object buttons on maintenance.request that act on what the form shows, so
// unsaved changes are saved before they run.
const SAVE_FIRST_BUTTONS = new Set(["action_assign_kvv_responsible"]);

patch(FormController.prototype, {
  /**
   * Override to prevent autosave specifically for maintenance requests
   * when leaving the form
   * @override
   */
  beforeUnload() {
    // For maintenance requests, show native browser warning if there are changes
    // The dirty flag rather than isDirty(): this hook is synchronous, the
    // browser will not wait for a promise.
    if (
      this.model.root.resModel === "maintenance.request" &&
      this.model.root.dirty
    ) {
      return _t("You have unsaved changes. Are you sure you want to leave?");
    }

    return super.beforeUnload(...arguments);
  },

  /**
   * Override to check for unsaved changes before leaving
   * @override
   */
  canLeave() {
    if (this.model.root.resModel === "maintenance.request") {
      return true;
    }
    return super.canLeave(...arguments);
  },

  /**
   * Override to show warning dialog for maintenance requests when navigating away
   * @override
   */
  async beforeLeave() {
    if (
      this.model.root.resModel === "maintenance.request" &&
      (await this.model.root.isDirty())
    ) {
      const dialogService = this.env.services.dialog;
      if (dialogService) {
        return new Promise((resolve) => {
          dialogService.add(ConfirmationDialog, {
            title: _t("Warning"),
            body: _t(
              "Du har osparade ändringar. Är du säker på att du vill lämna sidan utan att spara?"
            ),
            confirm: () => resolve(true),
            cancel: () => resolve(false),
            confirmLabel: _t("Lämna sidan utan att spara"),
            cancelLabel: _t("Avbryt"),
          });
        });
      }
    }
    return super.beforeLeave(...arguments);
  },

  /**
   * Override to prevent auto-save for maintenance requests when clicking buttons
   * @override
   */
  async beforeExecuteActionButton(actionData) {
    // For maintenance requests, don't save automatically when clicking specific buttons
    if (this.model.root.resModel === "maintenance.request") {
      // A form that cannot be saved stops here with its own message.
      if (
        SAVE_FIRST_BUTTONS.has(actionData.name) &&
        (await this.model.root.isDirty()) &&
        !(await this.model.root.save())
      ) {
        return false;
      }

      // Skip save but preserve form changes
      const orm = this.env.services.orm;
      const result = await orm.call(
        this.model.root.resModel,
        actionData.name,
        [[this.model.root.resId]],
        { ...actionData.context }
      );

      if (result && result.type) {
        if (result.type === "ir.actions.act_url") {
          if (this.model.root.dirty) {
            const canLeave = await this.beforeLeave();
            if (!canLeave) {
              return false;
            }
          }
          // Same tab whatever the action's target: a window.open after the
          // awaited call above is blocked on phones and in the installed app.
          // A link that should open in a new tab is a plain anchor in the
          // view (widget mimer_icon_link), not an object button.
          window.location.href = result.url;
        } else {
          await this.env.services.action.doAction(result);
          // Stock Odoo reloads the record after a button action (via
          // doActionButton -> onClose -> reload). We bypass that pipeline
          // above, so honour the same contract explicitly: an action that
          // chains act_window_close is asking for the form to show what the
          // method just wrote. Without this the view keeps stale values until
          // the user presses F5 (MIM-1967, "Tilldela resursgrupp").
          //
          // Never when the form is dirty: reloading would drop the user's
          // unsaved edits, and not saving them is the whole point of this
          // patch. A stale field is recoverable, typed-in work is not.
          // isDirty(), not the dirty flag: pending changes may not have been
          // notified yet (record.js warns about exactly this), so a debounced
          // field would read as clean and get discarded.
          if (
            result.params?.next?.type === "ir.actions.act_window_close" &&
            !(await this.model.root.isDirty())
          ) {
            await this.model.root.load();
          }
        }
      }

      return false;
    }

    return super.beforeExecuteActionButton(...arguments);
  },

  /**
   * Override to intercept the 'create' button (new record) action
   * @override
   */
  async create() {
    // For maintenance requests with unsaved changes, show confirmation dialog
    if (
      this.model.root.resModel === "maintenance.request" &&
      (await this.model.root.isDirty())
    ) {
      const dialogService = this.env.services.dialog;

      const confirmed = await new Promise((resolve) => {
        dialogService.add(ConfirmationDialog, {
          title: _t("Warning"),
          body: _t(
            "Du har osparade ändringar. Är du säker på att du vill skapa ett nytt ärende utan att spara?"
          ),
          confirm: () => resolve(true),
          cancel: () => resolve(false),
          confirmLabel: _t("Skapa nytt utan att spara"),
          cancelLabel: _t("Avbryt"),
        });
      });

      if (!confirmed) {
        return;
      }

      await this.model.root.discard();
    }

    return super.create(...arguments);
  },
});
