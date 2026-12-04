/** @odoo-module **/

import { Attachment } from "@mail/core/common/attachment_model";
import { registry } from "@web/core/registry";
import { user } from "@web/core/user";
import { patch } from "@web/core/utils/patch";

// The same group ExternalContractorService.is_external_contractor() tests.
const EXTERNAL_CONTRACTOR_GROUP =
    "onecore_maintenance_extension.group_external_contractor";

// Reads the group once at startup, so getters can read it synchronously. The
// server sends it with the session, so this makes no call of its own. The
// server refuses the removal anyway; this only hides the buttons.
export const externalContractorService = {
    async start() {
        let contractor = false;
        try {
            contractor = Boolean(await user.hasGroup(EXTERNAL_CONTRACTOR_GROUP));
        } catch {
            contractor = false;
        }
        return { isExternalContractor: contractor };
    },
};

registry
    .category("services")
    .add("onecore_external_contractor", externalContractorService);

export function isExternalContractor(env) {
    return Boolean(
        env?.services?.onecore_external_contractor?.isExternalContractor
    );
}

// External contractors cannot remove files shown on an ärende, so the Remove
// action is hidden on them: files of the ärende and files of its log messages
// (a completed activity's files belong to the message). Files still in the
// composer keep their remove button (the attachment list shows it there
// regardless).
patch(Attachment.prototype, {
    get isDeletable() {
        const onRequest = [this.thread, this.message?.thread].some(
            (thread) => thread?.model === "maintenance.request"
        );
        if (onRequest && isExternalContractor(this.store.env)) {
            return false;
        }
        return super.isDeletable;
    },
});
