/** @odoo-module **/

import { Message } from "@mail/core/common/message_model";
import { patch } from "@web/core/utils/patch";

import { isExternalContractor } from "./attachment_delete_guard";

// Editing or deleting a message removes its files, which external
// contractors may not do on an ärende. Edit and Delete (and Up-arrow edit)
// all read `editable`, so a contractor's message with files on an ärende is
// not editable. Messages without files stay editable.
patch(Message.prototype, {
    get editable() {
        if (
            this.thread?.model === "maintenance.request" &&
            this.attachment_ids.length > 0 &&
            isExternalContractor(this.store.env)
        ) {
            return false;
        }
        return super.editable;
    },
});
