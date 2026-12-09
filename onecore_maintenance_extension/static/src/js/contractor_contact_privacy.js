/** @odoo-module **/

import { Composer } from "@mail/core/common/composer";
import { composerActionsRegistry } from "@mail/core/common/composer_actions";
import { Message } from "@mail/core/common/message";
import { Message as MessageModel } from "@mail/core/common/message_model";
import { Follower } from "@mail/core/web/follower";
import { FollowerList } from "@mail/core/web/follower_list";
import { AvatarCardPopover } from "@mail/discuss/web/avatar_card/avatar_card_popover";
import { Many2OneField } from "@web/views/fields/many2one/many2one_field";
import { useService } from "@web/core/utils/hooks";
import { patch } from "@web/core/utils/patch";

import { isExternalContractor } from "./attachment_delete_guard";

// External contractors must not see employees' email addresses in the UI
// (phone numbers stay). This only hides them in the client; the server still
// sends the data.

// The person card shows no email and no "Visa profil" button.
patch(AvatarCardPopover.prototype, {
    get email() {
        return isExternalContractor(this.env) ? undefined : super.email;
    },
    get showViewProfileBtn() {
        return isExternalContractor(this.env) ? false : super.showViewProfileBtn;
    },
});

// Many2one fields to users and partners (Resurs, Beställare, ...) do not open
// the record, whose form shows the email.
patch(Many2OneField.prototype, {
    get m2oProps() {
        const props = super.m2oProps;
        const relation = this.props.record.fields[this.props.name]?.relation;
        if (
            isExternalContractor(this.env) &&
            ["res.users", "res.partner"].includes(relation)
        ) {
            return { ...props, canOpen: false };
        }
        return props;
    },
});

// @-mention suggestions show no email.
patch(Composer.prototype, {
    get navigableListProps() {
        const props = super.navigableListProps;
        if (!isExternalContractor(this.env)) {
            return props;
        }
        return {
            ...props,
            options: props.options.map((option) =>
                option.partner ? { ...option, hideEmail: true } : option
            ),
        };
    },
});

// The envelope of an incoming email (To/Cc addresses) is hidden.
patch(Message.prototype, {
    get onecoreHideEmails() {
        return isExternalContractor(this.env);
    },
});

// Forwarding and Svara alla (which needs canForward) would expose addresses.
patch(MessageModel.prototype, {
    canForward(thread) {
        if (isExternalContractor(this.store.env)) {
            return false;
        }
        return super.canForward(thread);
    },
});

// A follower opens the person card (name and phone) instead of the partner
// form. The dropdown closes on click and unmounts the follower, so the card
// is added through the popover service, anchored to the followers button.
patch(Follower.prototype, {
    setup() {
        super.setup(...arguments);
        this.onecorePopover = useService("popover");
    },
    onClickDetails(ev) {
        if (!isExternalContractor(this.env)) {
            return super.onClickDetails(...arguments);
        }
        const target =
            document.querySelector(".o-mail-Followers-button") || ev.currentTarget;
        this.onecorePopover.add(
            target,
            AvatarCardPopover,
            { id: this.props.follower.partner_id.id, model: "res.partner" },
            { position: "bottom-start" }
        );
        this.props.close?.();
    },
});

// Contractors cannot add followers (the wizard lists employees' emails).
patch(FollowerList.prototype, {
    get onecoreCanAddFollowers() {
        return !isExternalContractor(this.env);
    },
});

// The full composer shows recipients' emails (@-mentions, recipient tags), so
// external contractors don't get the "Open Full Composer" action.
const fullComposerAction = composerActionsRegistry.get("open-full-composer");
const fullComposerCondition = fullComposerAction.condition;
fullComposerAction.condition = (component) =>
    !isExternalContractor(component.owner.env) && fullComposerCondition(component);
