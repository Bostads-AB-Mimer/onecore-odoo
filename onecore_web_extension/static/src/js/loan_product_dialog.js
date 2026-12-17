/** @odoo-module **/

import { Component } from "@odoo/owl";
import { Dialog } from "@web/core/dialog/dialog";
import { ConfirmationDialog } from "@web/core/confirmation_dialog/confirmation_dialog";
import { _t } from "@web/core/l10n/translation";

/**
 * The loan product question asked when a maintenance request with a loan
 * product out is marked Utförd. Återlämnad, Inte ännu and Ångra are buttons;
 * X or Esc is Ångra.
 */
export class LoanProductPerformedDialog extends Component {
  static template = "onecore_web_extension.LoanProductPerformedDialog";
  static components = { Dialog };
  static props = {
    close: Function, // injected by the dialog service
    answer: Function, // callback("returned" | "not_yet" | "abort")
    details: { type: String, optional: true },
    contractor: { type: Boolean, optional: true },
  };

  _answer(value) {
    this.props.answer(value);
    this.props.close();
  }

  onReturned() {
    this._answer("returned");
  }

  onNotYet() {
    this._answer("not_yet");
  }

  onAbort() {
    this._answer("abort");
  }
}

/**
 * Asks about the loan product at Utförd.
 *
 * @param {Object} dialogService - the "dialog" service
 * @param {string} details - the loan product details, may be empty
 * @param {boolean} contractor - also say that Utförd can't be undone
 * @returns {Promise<"returned"|"not_yet"|"abort">}
 */
export function askLoanProductAtPerformed(
  dialogService,
  details,
  contractor = false
) {
  return new Promise((resolve) => {
    let resolved = false;
    const answer = (value) => {
      if (!resolved) {
        resolved = true;
        resolve(value);
      }
    };
    dialogService.add(
      LoanProductPerformedDialog,
      { answer, details: details || "", contractor: Boolean(contractor) },
      { onClose: () => answer("abort") }
    );
  });
}

/**
 * Asks whether the loan product is returned before closing (Avslutad).
 *
 * @param {Object} dialogService - the "dialog" service
 * @param {string} details - the loan product details, may be empty
 * @returns {Promise<boolean>} true for "Återlämna och avsluta"
 */
export function confirmLoanProductReturnedAtClose(dialogService, details) {
  return new Promise((resolve) => {
    const body = details
      ? _t(
          "Det finns en låneprodukt (%s) i ärendet. Har kunden lämnat tillbaka låneprodukten?",
          details
        )
      : _t(
          "Det finns en låneprodukt i ärendet. Har kunden lämnat tillbaka låneprodukten?"
        );

    dialogService.add(ConfirmationDialog, {
      title: _t("Låneprodukt ej återlämnad"),
      body,
      confirm: () => resolve(true),
      cancel: () => resolve(false),
      confirmLabel: _t("Återlämna och avsluta"),
      cancelLabel: _t("Ångra"),
    });
  });
}

/**
 * Which loan product question a move of `record` to `targetStageId` asks:
 * "performed" for Utförd, "closed" for Avslutad, or null. Only a record with
 * a loan product out that really changes stage gets one. The stage it moves
 * from is the saved one: in Odoo 19 a kanban drag has already put the target
 * stage in record.data when the save hook runs, while the private
 * record._values still holds the saved stage.
 *
 * @param {Object} record - a maintenance.request record
 * @param {number} targetStageId
 * @returns {"performed"|"closed"|null}
 */
export function loanProductQuestion(record, targetStageId) {
  const data = record.data;
  if (!data.has_loan_product || !targetStageId) {
    return null;
  }
  const savedStage = record._values?.stage_id ?? data.stage_id;
  if (targetStageId === savedStage?.id) {
    return null;
  }
  if (targetStageId === data.performed_stage_id?.id) {
    return "performed";
  }
  if (targetStageId === data.closed_stage_id?.id) {
    return "closed";
  }
  return null;
}
