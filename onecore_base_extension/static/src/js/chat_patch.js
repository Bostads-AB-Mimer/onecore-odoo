/** @odoo-module **/

import { ChatHub } from "@mail/core/common/chat_hub";
import { Thread } from "@mail/core/common/thread_model";
import { AvatarCardPopover } from "@mail/discuss/web/avatar_card/avatar_card_popover";
import { patch } from "@web/core/utils/patch";
import { canChat } from "./can_chat";

patch(ChatHub.prototype, {
    get onecoreCanChat() {
        return canChat();
    },
});

patch(Thread.prototype, {
    async notifyMessageToUser(message) {
        if (!canChat() && this.model === "discuss.channel") {
            return;
        }
        return super.notifyMessageToUser(...arguments);
    },
});

patch(AvatarCardPopover.prototype, {
    get onecoreCanChat() {
        return canChat();
    },
});
