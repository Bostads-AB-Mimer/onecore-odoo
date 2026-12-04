/** @odoo-module **/

import { user } from "@web/core/user";

/**
 * Chats, groups and channels are only for system administrators.
 * The server enforces the same rule on discuss.channel.
 */
export function canChat() {
    return Boolean(user.isSystem);
}
