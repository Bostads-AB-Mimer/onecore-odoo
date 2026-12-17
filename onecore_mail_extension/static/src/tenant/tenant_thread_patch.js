/** @odoo-module **/

import { Thread } from "@mail/core/common/thread_model";
import { Thread as ThreadComponent } from "@mail/core/common/thread";
import { patch } from "@web/core/utils/patch";
import { _t } from "@web/core/l10n/translation";
import {
  ONECORE_DEFAULT_LOG_FILTER,
  ONECORE_LOG_FILTER_CATEGORIES,
} from "./log_filters";

// The händelselogg filter. `thread.onecoreLogCategory` is set by the
// chatter (see tenant_chatter_patch.js) on ärenden only and is undefined
// everywhere else, so every patch below delegates straight to super() when it
// is unset. Discuss and all other chatters therefore take untouched code paths.

// --- Gate 1: fetching -------------------------------------------------------
// Routing the fetch through our own route is what makes "Load More" respect the
// filter: both hooks feed fetchMessagesData, which every fetch path uses
// (initial load, fetchMoreMessages, fetchNewMessages). So paging fetches 30
// more OF THAT CATEGORY rather than 30 messages that are then thinned out.
patch(Thread.prototype, {
  get fetchRouteChatter() {
    if (!this.onecoreLogCategory) {
      return super.fetchRouteChatter;
    }
    return "/onecore/mail/thread/messages";
  },

  getFetchParams() {
    const params = super.getFetchParams();
    if (this.onecoreLogCategory) {
      params.onecore_log_category = this.onecoreLogCategory;
    }
    return params;
  },

  // The one place that switches the log filter. Setting the filter alone is not
  // enough: the loaded window belongs to the OLD filter, so fetchNewMessages
  // would ask for messages after an id from it. Deliberately does NOT fetch:
  // changeThread must not, since base load() follows immediately.
  onecoreSetLogFilter(filterId) {
    this.onecoreLogCategory = filterId;
    this.messages = [];
    this.isLoaded = false;
    this.loadOlder = false;
    this.loadNewer = false;
  },

  // Whether the active filter keeps this message out of the log. A message
  // whose category is not known yet (not loaded, e.g. a jump target from the
  // URL) counts as hidden, so a jump to it switches to Alla.
  onecoreHidesMessage(message) {
    if (!this.onecoreLogCategory) {
      return false;
    }
    const categories =
      ONECORE_LOG_FILTER_CATEGORIES[this.onecoreLogCategory] ?? [];
    return (
      message?.onecore_log_category === undefined ||
      !categories.includes(message.onecore_log_category)
    );
  },
});

// --- Gate 2: rendering ------------------------------------------------------
// Thread.post ends at addOrReplaceMessage, which pushes a newly posted message
// straight into thread.messages without consulting any domain; bus-delivered
// messages do the same. So logging an intern notering while Kommunikation is
// active would make it pop into a list it does not belong in. The two patches
// below are the second gate. They compare the category serialized onto each
// message by mail.message._to_store_defaults, so the classification rules stay
// in Python only.

// Base decides between the message list and the empty state on
// thread.isEmpty (mail/static/src/core/common/thread.xml, the name="content"
// t-if), and base's isEmpty reads thread.messages — NOT the filtered list.
// Without this, a leaked message yields thread.messages.length === 1, isEmpty
// false, the content block rendered, the message dropped again by
// orderedMessages below, and an empty log area with no empty-state text at
// all.
//
// Narrowing isEmpty here rather than overriding base's t-if is deliberate:
// base's condition then keeps working untouched for every thread in the app,
// and no stale copy of it lives in our templates. Patching isEmpty on the
// Thread model is base-sanctioned — see
// mail/static/src/discuss/core/public_web/thread_model_patch.js, which
// narrows it the same way with super.isEmpty.
patch(Thread.prototype, {
  get isEmpty() {
    const categories = ONECORE_LOG_FILTER_CATEGORIES[this.onecoreLogCategory];
    if (!categories) {
      return super.isEmpty;
    }
    return !this.messages.some((m) =>
      categories.includes(m.onecore_log_category),
    );
  },
});

patch(ThreadComponent.prototype, {
  get orderedMessages() {
    const messages = super.orderedMessages;
    const categories =
      ONECORE_LOG_FILTER_CATEGORIES[this.props.thread?.onecoreLogCategory];
    if (!categories) {
      return messages;
    }
    return messages.filter((msg) =>
      categories.includes(msg.onecore_log_category),
    );
  },

  get onecoreEmptyText() {
    switch (this.props.thread?.onecoreLogCategory) {
      case ONECORE_DEFAULT_LOG_FILTER:
        return _t("Inga noteringar eller kommunikation ännu.");
      case "event":
        return _t("Inga händelser att visa.");
      case "internal_note":
        return _t("Inga interna noteringar att visa.");
      case "communication":
        return _t("Ingen kommunikation att visa.");
      default:
        return _t("Inga meddelanden av den här typen.");
    }
  },
});
