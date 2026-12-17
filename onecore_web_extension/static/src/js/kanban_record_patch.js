/** @odoo-module **/

import { patch } from "@web/core/utils/patch";
import { useService } from "@web/core/utils/hooks";
import { user } from "@web/core/user";
import { KanbanRecord } from "@web/views/kanban/kanban_record";
import { _t } from "@web/core/l10n/translation";
import ConfirmDialog from "./confirm_dialog";
import { confirmReturnToTeam } from "./confirm_return_dialog";
import { askComponentQuestion } from "./component_question_dialog";
import { openComponentWizardDialog } from "./open_component_wizard_dialog";
import {
  askLoanProductAtPerformed,
  confirmLoanProductReturnedAtClose,
  loanProductQuestion,
} from "./loan_product_dialog";

/**
 * Records that answered "Ja" to the component question and are waiting for
 * their stage write to commit before the component wizard opens.
 * Module-level because the model hooks are reassigned per KanbanRecord
 * instance — per-instance state would be unsafe. Keyed by resId, value is
 * the target stage id (revalidated after save).
 *
 * Component question popup disabled — this Map is currently unused. Kept
 * commented for easy re-enabling alongside the component question.
 */
// const pendingComponentWizard = new Map();

/**
 * Gets the stage name for a given stage ID by looking up the groups.
 * @param {Object} record - The kanban record
 * @param {number} stageId - The stage ID to look up
 * @returns {string|null} - The stage name or null if not found
 */
const getStageName = (record, stageId) => {
  const groups = record.model.root.groups;
  if (!groups) return null;
  const targetGroup = groups.find((g) => g.value === stageId);
  return targetGroup?.displayName || null;
};

patch(KanbanRecord.prototype, {
  setup() {
    super.setup();
    this.dialogService = useService("dialog");
    this.orm = useService("orm");
    this.actionService = useService("action");
    this.notificationService = useService("notification");
    this.uiService = useService("ui");

    const isMaintenanceRequest =
      this.props.record.model.config.resModel === "maintenance.request";

    this.props.record.model.hooks.onWillSaveRecord = async (
      record,
      changes
    ) => {
      // Only apply validation for maintenance requests with stage changes
      if (!isMaintenanceRequest || changes.stage_id === undefined) {
        return true;
      }

      // The Makulerade column (group value -1) is no stage: cancelling needs
      // a reason, given through the Makulera button.
      if (changes.stage_id === -1) {
        this.notificationService.add(_t("Använd knappen Makulera i ärendet."), {
          type: "warning",
        });
        return false;
      }

      // A cancelled ärende keeps its stage until it is reopened.
      if (record.data.archive) {
        this.notificationService.add(
          _t("Ärendet är makulerat. Återöppna det först."),
          { type: "warning" }
        );
        return false;
      }

      const targetStageName = getStageName(record, changes.stage_id);

      // A loan product out is asked about at Utförd and must be returned
      // before Avslutad. "Återlämnad" saves has_loan_product = false with
      // the stage.
      const loanQuestion = loanProductQuestion(record, changes.stage_id);
      const loanDetails = record.data.loan_product_details || "";
      if (loanQuestion === "closed") {
        const confirmed = await confirmLoanProductReturnedAtClose(
          this.dialogService,
          loanDetails
        );
        if (!confirmed) {
          return false;
        }
        changes.has_loan_product = false;
        return true;
      }
      let loanAskedAtPerformed = false;
      if (loanQuestion === "performed") {
        const answer = await askLoanProductAtPerformed(
          this.dialogService,
          loanDetails,
          await user.hasGroup(
            "onecore_maintenance_extension.group_external_contractor"
          )
        );
        if (answer === "abort") {
          return false;
        }
        if (answer === "returned") {
          changes.has_loan_product = false;
        }
        loanAskedAtPerformed = true;
      }

      // MIM-486: all users confirm before returning a request, and are told
      // which team it goes back to — the same dialog as the form statusbar
      // (MIM-2058: dragging the card used to show only the generic text).
      if (targetStageName === "Återsänd") {
        return await confirmReturnToTeam(
          this.orm,
          this.dialogService,
          record.resId,
          changes.stage_id
        );
      }

      if (changes.stage_id === record.data.performed_stage_id?.id) {
        // user.hasGroup returns a Promise and MUST be awaited — the previous
        // unawaited call was always truthy, so the confirm fired for all
        // users, not just external contractors.
        const userIsExternalContractor = await user.hasGroup(
          "onecore_maintenance_extension.group_external_contractor"
        );

        // External contractors keep the plain irreversibility confirm —
        // component functionality is internal-only for now. The loan
        // question already said it.
        if (userIsExternalContractor && !loanAskedAtPerformed) {
          return await ConfirmDialog(
            this.dialogService,
            "Bekräfta ändring",
            "Är du säker på att du vill ändra statusen till Utförd? Om du gör detta kan du inte ändra tillbaka."
          );
        }

        // Component question popup disabled: internal users moving an
        // apartment ärende to Utförd no longer get the "Har du bytt ut eller
        // ändrat..." prompt, so the stage change just commits. The component
        // wizard is still reachable via the "Uppdatera/lägg till Komponent"
        // button on the ärende. To re-enable, uncomment the block below (and
        // the onRecordSaved wizard-opener further down).
        // // Internal users on apartment ärenden: ask the component question
        // if (record.data.space_caption === "Lägenhet" && record.resId) {
        //   const answer = await askComponentQuestion(this.dialogService);
        //   if (answer === "abort") {
        //     return false;
        //   }
        //   if (answer === "yes") {
        //     pendingComponentWizard.set(record.resId, changes.stage_id);
        //   }
        //   return true;
        // }
      }

      return true;
    };

    // Component question popup disabled (see onWillSaveRecord above), so this
    // wizard-opener is dead: pendingComponentWizard is never populated. Kept
    // commented for easy re-enabling alongside the component question.
    // // Opens the component wizard AFTER the stage write committed. NOTE:
    // // model hooks are single-slot — another patch assigning onRecordSaved
    // // would clobber this (nothing else in the repo does today).
    // this.props.record.model.hooks.onRecordSaved = async (record) => {
    //   if (!isMaintenanceRequest) {
    //     return;
    //   }
    //   const targetStageId = pendingComponentWizard.get(record.resId);
    //   if (targetStageId === undefined) {
    //     return;
    //   }
    //   // Consume before opening — guards against double-fire
    //   pendingComponentWizard.delete(record.resId);
    //   if (record.data.stage_id?.id === targetStageId) {
    //     await openComponentWizardDialog(
    //       this.orm,
    //       this.actionService,
    //       this.notificationService,
    //       record.resId,
    //       this.uiService
    //     );
    //   }
    // };
  },
});
