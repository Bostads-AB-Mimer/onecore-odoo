/** @odoo-module **/

import { ChatHub } from "@mail/core/common/chat_hub";
import { Thread } from "@mail/core/common/thread_model";
import { DiscussAppCategory } from "@mail/discuss/core/public_web/discuss_app_category_model";
import { AvatarCardPopover } from "@mail/discuss/web/avatar_card/avatar_card_popover";
import { patch } from "@web/core/utils/patch";
import { canChat } from "./can_chat";

// The Discuss app opens for everyone from inbox notifications; its sidebar
// categories list chats and channels, so they are hidden from non-admins.
patch(DiscussAppCategory.prototype, {
    get isVisible() {
        if (!canChat()) {
            return false;
        }
        return super.isVisible;
    },
});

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
