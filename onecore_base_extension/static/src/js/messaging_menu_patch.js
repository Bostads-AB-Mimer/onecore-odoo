/** @odoo-module **/

import { MessagingMenu } from "@mail/core/public_web/messaging_menu";
import { patch } from "@web/core/utils/patch";
import { canChat } from "./can_chat";

const CHAT_TABS = ["chat", "channel"];

patch(MessagingMenu.prototype, {
    setup() {
        super.setup(...arguments);
        if (!canChat() && CHAT_TABS.includes(this.store.discuss.activeTab)) {
            this.store.discuss.activeTab = "notification";
        }
    },

    get onecoreCanChat() {
        return canChat();
    },

    get threads() {
        const threads = super.threads;
        if (canChat()) {
            return threads;
        }
        return threads.filter((thread) => thread.model !== "discuss.channel");
    },

    get tabs() {
        const tabs = super.tabs;
        if (canChat()) {
            return tabs;
        }
        return tabs.filter((tab) => !CHAT_TABS.includes(tab.id));
    },

    get counter() {
        const value = super.counter;
        if (canChat()) {
            return value;
        }
        return Math.max(0, value - this._onecoreChannelsUnreadCount());
    },

    /**
     * The discuss.channel share of store.globalCounter: one per channel with
     * unread or needaction messages (mail's discuss store patch adds it on
     * top of the inbox counter, after removing the channels' needactions).
     */
    _onecoreChannelsUnreadCount() {
        const store = this.store;
        if (store.channels?.status !== "fetched") {
            return store.initChannelsUnreadCounter || 0;
        }
        return Object.values(store.Thread.records).filter(
            (thread) =>
                thread.displayToSelf &&
                !thread.self_member_id?.mute_until_dt &&
                (thread.self_member_id?.message_unread_counter ||
                    thread.message_needaction_counter)
        ).length;
    },
});
