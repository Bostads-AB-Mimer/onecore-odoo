/** @odoo-module **/

import { Chatter } from "@mail/chatter/web_portal/chatter";
import { Message } from "@mail/core/common/message";
import { ConfirmationDialog } from "@web/core/confirmation_dialog/confirmation_dialog";
import { patch } from "@web/core/utils/patch";
import { rpc } from "@web/core/network/rpc";
import { _t } from "@web/core/l10n/translation";
import { ONECORE_DEFAULT_LOG_FILTER } from "./log_filters";
import { confirmLoanProductReturnedAtClose } from "@onecore_web_extension/js/loan_product_dialog";

patch(Chatter, {
  components: { ...Chatter.components, Message },
});

// Odoo's Chatter auto-saves the underlying record when Send message / Log note /
// Activity is clicked on an unsaved record. For maintenance.request this triggers
// the creation SMS to the tenant (HG = hyresgäst) before the user has confirmed —
// see MIM-1701. Gate these actions behind an explicit confirmation dialog.
patch(Chatter.prototype, {
  setup() {
    super.setup();
    this.dialogService = this.env.services.dialog;
    // Guards the pill row and Visa against a second click landing while a
    // filter-triggered fetch is already in flight (see onClickLogFilter).
    this.state.onecoreLogFilterBusy = false;
    // A jump (inbox, ?highlight_message_id=, a link in a note) to a message the
    // active filter hides switches the log to Alla first; the highlight then
    // loads the message around itself.
    const messageHighlight = this.messageHighlight;
    if (messageHighlight) {
      const highlightMessage = messageHighlight.highlightMessage;
      messageHighlight.highlightMessage = async (message, thread) => {
        if (thread?.onecoreHidesMessage?.(message)) {
          if (!(await this._onecoreShowAll(thread))) {
            return;
          }
        }
        return highlightMessage.call(messageHighlight, message, thread);
      };
    }
    // MIM-2036 — same guard for the close-request buttons, so a double click
    // cannot send the accept twice.
    this.state.onecoreCloseRequestBusy = false;
  },

  get pinnedMessages() {
    const thread = this.state.thread;
    if (!thread?.allMessages) {
      return [];
    }
    // Read allMessages (the full store-backed set), not the paginated
    // thread.messages: the chatter only loads the 30 most recent messages, so a
    // message pinned before that window is absent from thread.messages until
    // scrolled into view. _fetchPinnedMessages loads every pinned message into
    // the store so it is present in allMessages here (MIM-1301 review).
    // Newest first (descending id), matching the log's order="desc" display.
    return thread.allMessages
      .filter((m) => m.pinned_at)
      .sort((a, b) => b.id - a.id);
  },

  // Every saved ärende opens on the default log filter; other records and
  // unsaved ärenden show the whole log. The Thread record is a store singleton
  // that outlives this component, so the choice made last time would otherwise
  // survive navigation between ärenden.
  //
  // changeThread — not load — is the hook for that reset. Base calls load()
  // after EVERY post and after the full composer closes as well
  // (mail/static/src/chatter/web_portal/chatter.js: onPostCallback,
  // onCloseFullComposerCallback), so resetting in load() would throw the user's
  // filter away mid-session. changeThread runs exactly on chatter mount and on
  // a record switch. No fetch here — base load() follows.
  changeThread(threadModel, threadId) {
    super.changeThread(threadModel, threadId);
    const thread = this.state.thread;
    const filterId =
      threadModel === "maintenance.request" && threadId
        ? ONECORE_DEFAULT_LOG_FILTER
        : undefined;
    if (thread && (thread.onecoreLogCategory ?? undefined) !== filterId) {
      thread.onecoreSetLogFilter(filterId);
    }
  },

  // Base fetchNewMessages/fetchMessages silently no-op while
  // thread.status === "loading" (thread_model.js) — and that state isn't only
  // set by fetches this module starts. Base's fetchThreadData fires
  // fetchNewMessages() unawaited on every chatter mount, and onPostCallback,
  // MAIL:RELOAD-THREAD and _acknowledgeSignals all land the thread in
  // "loading" too. Clearing thread.messages (onecoreSetLogFilter) while one
  // of those is in flight, then having our own fetchNewMessages no-op against
  // it, leaves an emptied list for the in-flight unfiltered fetch to splice
  // its results into — an active pill over an unfiltered page (review on
  // this PR). Wait it out instead of racing it.
  async _onecoreAwaitThreadReady(thread) {
    while (thread.status === "loading") {
      await new Promise((resolve) => setTimeout(resolve, 50));
    }
  },

  // Switches the log to Alla without fetching, once no load is in flight.
  // False when the chatter has moved to another thread meanwhile.
  async _onecoreShowAll(thread) {
    await this._onecoreAwaitThreadReady(thread);
    if (!this.state.thread?.eq(thread)) {
      return false;
    }
    if (thread.onecoreLogCategory) {
      thread.onecoreSetLogFilter(undefined);
    }
    return true;
  },

  async load(thread, requestList) {
    await super.load(thread, requestList);
    await this._fetchPinnedMessages(thread);
  },

  async _fetchPinnedMessages(thread) {
    // Loads all pinned messages for the thread into the store, independent of
    // the chatter's 30-message pagination, so pinnedMessages (reading
    // allMessages) always renders the complete "Fästa" section on first paint.
    // Mirrors the current-thread guard in the base Chatter.load.
    if (!thread?.id || !this.state.thread?.eq(thread)) {
      return;
    }
    const result = await rpc("/mail/thread/pinned_messages", {
      thread_model: thread.model,
      thread_id: thread.id,
    });
    this.store.insert(result.data);
  },

  // Händelselogg filter. Single-select, reset to the default on
  // every record open: the choice is deliberately not persisted, so every
  // ärende opens the same way.
  get onecoreLogFilters() {
    return [
      { id: ONECORE_DEFAULT_LOG_FILTER, label: _t("Noteringar & kommunikation") },
      { id: undefined, label: _t("Alla") },
      { id: "event", label: _t("Händelser") },
      { id: "internal_note", label: _t("Interna noteringar") },
      { id: "communication", label: _t("Kommunikation") },
    ];
  },

  showLogFilter() {
    return (
      this.props.record?.resModel === "maintenance.request" &&
      !!this.state.thread?.id &&
      !this.state.isSearchOpen
    );
  },

  isActiveLogFilter(filterId) {
    return (this.state.thread?.onecoreLogCategory ?? undefined) === filterId;
  },

  async onClickLogFilter(filterId) {
    const thread = this.state.thread;
    if (
      !thread ||
      this.isActiveLogFilter(filterId) ||
      this.state.onecoreLogFilterBusy
    ) {
      return;
    }
    // Busy-guard against rapid pill-switching: base
    // fetchNewMessages silently no-ops while thread.status === "loading", so
    // a second click landing mid-fetch would set onecoreLogCategory to the
    // new pill without ever sending its RPC — leaving the active pill and
    // thread.messages out of sync. Disabling the row for the duration of the
    // fetch (see the template's t-att-disabled) makes that click impossible
    // rather than racing it.
    this.state.onecoreLogFilterBusy = true;
    try {
      // A load started elsewhere (chatter mount, post, save, ack) may already
      // be in flight — see _onecoreAwaitThreadReady. Let it settle before
      // tearing down thread.messages, then re-check: it may have made this
      // click stale (record switched, or the filter already changed).
      await this._onecoreAwaitThreadReady(thread);
      if (!this.state.thread?.eq(thread) || this.isActiveLogFilter(filterId)) {
        return;
      }
      thread.onecoreSetLogFilter(filterId);
      await thread.fetchNewMessages();
    } finally {
      this.state.onecoreLogFilterBusy = false;
    }
  },

  // Opening search switches the log to Alla. Search is NOT composed with
  // the pills: store.searchMessagesInThread builds its RPC from
  // thread.getFetchRoute() + thread.getFetchParams() (core/common/
  // store_service.js), both of which our Thread patches hook, so an active
  // category would silently scope the search to it — while showLogFilter()
  // hides the pills, leaving the user no way to see why their term is not
  // found. Closing search leaves the log on Alla, not on the default filter.
  async onClickSearch() {
    super.onClickSearch();
    const thread = this.state.thread;
    if (this.state.isSearchOpen && thread?.onecoreLogCategory) {
      // Same race as onClickLogFilter: don't clear thread.messages ahead of a
      // load already in flight elsewhere, or our own fetchNewMessages below
      // no-ops against it and leaves the log empty with no recovery.
      if (!(await this._onecoreShowAll(thread))) {
        return;
      }
      await thread.fetchNewMessages();
    }
  },

  _isUnsavedMaintenanceRequest() {
    return (
      this.props.record?.resModel === "maintenance.request" &&
      !this.state.thread.id
    );
  },

  _confirmSaveBeforeChatterAction() {
    return new Promise((resolve) => {
      this.dialogService.add(ConfirmationDialog, {
        title: _t("Spara ärendet först"),
        body: _t(
          "Ärendet är inte sparat ännu. Om du fortsätter skapas ärendet och ett SMS kan skickas till hyresgästen om att vi mottagit ärendet. Vill du spara ärendet nu?",
        ),
        confirm: () => resolve(true),
        cancel: () => resolve(false),
        confirmLabel: _t("Spara ärendet"),
        cancelLabel: _t("Avbryt"),
      });
    });
  },

  async toggleComposer(mode = false, options = {}) {
    if (mode && this._isUnsavedMaintenanceRequest()) {
      const confirmed = await this._confirmSaveBeforeChatterAction();
      if (!confirmed) {
        return;
      }
    }
    return super.toggleComposer(mode, options);
  },

  async scheduleActivity() {
    if (this._isUnsavedMaintenanceRequest()) {
      const confirmed = await this._confirmSaveBeforeChatterAction();
      if (!confirmed) {
        return;
      }
    }
    return super.scheduleActivity();
  },

  // Unread acknowledge signals for the current viewer, in display order.
  // supplier/internal dialog collapse into one "Meddelande" signal (only one
  // is ever set for a given viewer). Labels/names are Swedish.
  _unreadAckSignals() {
    const data = this.props.record?.data ?? {};
    const signals = [];
    if (data.has_unread_supplier_dialog || data.has_unread_internal_dialog) {
      signals.push({
        name: _t("Meddelande"),
        buttonLabel: _t("Markera meddelande som läst"),
        method: "action_acknowledge_dialog",
      });
    }
    if (data.has_unread_master_key_change) {
      signals.push({
        name: _t("Huvudnyckeländring"),
        buttonLabel: _t("Markera huvudnyckeländring som läst"),
        method: "action_acknowledge_master_key_change",
        hiddenInLog: true,
      });
    }
    if (data.has_unread_new_customer_info) {
      signals.push({
        name: _t("Ny kund"),
        buttonLabel: _t("Markera ny kund som läst"),
        method: "action_acknowledge_new_customer_info",
        hiddenInLog: true,
      });
    }
    if (data.has_unread_customer_message) {
      signals.push({
        name: _t("Meddelande från kund"),
        buttonLabel: _t("Markera meddelande från kund som läst"),
        method: "action_acknowledge_customer_message",
      });
    }
    if (data.customer_info_marked) {
      signals.push({
        name: _t("Ny kundinfo"),
        buttonLabel: _t("Markera ny kundinfo som läst"),
        method: "action_acknowledge_customer_info_mark",
      });
    }
    return signals;
  },

  showAckButton() {
    return (
      this.props.record?.resModel === "maintenance.request" &&
      this._unreadAckSignals().length > 0
    );
  },

  ackButtonLabel() {
    const signals = this._unreadAckSignals();
    return signals.length === 1 ? signals[0].buttonLabel : _t("Markera som läst");
  },

  // Visa: for unread signals whose message the default filter hides.
  showSignalInLog() {
    return (
      this.props.record?.resModel === "maintenance.request" &&
      this._unreadAckSignals().some((s) => s.hiddenInLog)
    );
  },

  // Switches the log to Alla and highlights the message behind the unread
  // signal; with none found, Alla opens without a highlight. A failed lookup
  // leaves the filter as it was.
  async onClickShowSignal() {
    const record = this.props.record;
    const thread = this.state.thread;
    if (!record?.resId || !thread || this.state.onecoreLogFilterBusy) {
      return;
    }
    this.state.onecoreLogFilterBusy = true;
    try {
      const messageId = await this.env.services.orm.call(
        "maintenance.request",
        "locate_unread_signal_message",
        [[record.resId]],
      );
      if (!(await this._onecoreShowAll(thread))) {
        return;
      }
      if (messageId && this.messageHighlight) {
        // Loads the log around the message, then highlights it.
        await this.messageHighlight.highlightMessage(
          this.store["mail.message"].insert({
            id: messageId,
            res_id: thread.id,
            model: thread.model,
            thread,
          }),
          thread,
        );
      } else {
        await thread.fetchNewMessages();
      }
    } finally {
      this.state.onecoreLogFilterBusy = false;
    }
  },

  async _acknowledgeSignals(signals) {
    const record = this.props.record;
    await Promise.all(
      signals.map((s) =>
        this.env.services.orm.call("maintenance.request", s.method, [
          [record.resId],
        ]),
      ),
    );
    // Reload so has_unread_* refresh -> the button relabels/hides.
    await record.load();
    // Re-fetch messages so is_dialog_unread_for_side re-serializes and the
    // orange highlight clears (acknowledging only changes computed flags on
    // existing messages, so fetchNewMessages() would not refresh them).
    await this.state?.thread?.fetchMessages();
  },

  async onClickAcknowledge() {
    const record = this.props.record;
    if (!record?.resId) {
      return;
    }
    const signals = this._unreadAckSignals();
    if (signals.length === 0) {
      return;
    }
    if (signals.length === 1) {
      await this._acknowledgeSignals(signals);
      return;
    }
    // Two or more unread signals: confirm acknowledging all of them.
    const names = signals.map((s) => s.name).join(", ");
    this.dialogService.add(ConfirmationDialog, {
      title: _t("Markera som läst"),
      body: _t("Vill du markera följande som läst?") + " " + names,
      confirmLabel: _t("Markera som läst"),
      cancelLabel: _t("Avbryt"),
      confirm: () => this._acknowledgeSignals(signals),
      // ConfirmationDialog renders the cancel button on t-if="props.cancel",
      // not on cancelLabel — without a callback there is no Avbryt at all and
      // the only way out is the X / Escape.
      cancel: () => {},
    });
  },

  // MIM-2036 — "Hyresgäst vill avsluta". Deliberately not one of
  // _unreadAckSignals: it asks for a decision, not an acknowledgement, so it
  // has its own strip with two actions and is never folded into "Markera som
  // läst".
  showCloseRequestSignal() {
    return (
      this.props.record?.resModel === "maintenance.request" &&
      !!this.props.record.data.close_request_pending
    );
  },

  // External contractors may never move a case to Avslutad
  // (ExternalContractorService.validate_stage_transition), so they are only
  // offered Avslå. The server refuses them regardless; this keeps a button
  // that could never succeed off their screen.
  canAcceptCloseRequest() {
    return !this.props.record?.data?.user_is_external_contractor;
  },

  async _refreshAfterCloseRequest() {
    // Reload so the stage, the badge and close_request_pending refresh, then
    // fetch the request's new chatter message (the decline or the stage note).
    await this.props.record.load();
    await this.state?.thread?.fetchNewMessages();
  },

  async _runCloseRequestAction(callback) {
    const record = this.props.record;
    if (!record?.resId || this.state.onecoreCloseRequestBusy) {
      return;
    }
    this.state.onecoreCloseRequestBusy = true;
    try {
      // The reload afterwards would drop unsaved edits in the form. Save
      // first; a form that cannot be saved stops here with its own message.
      if ((await record.isDirty()) && !(await record.save())) {
        return;
      }
      await callback(record);
    } finally {
      this.state.onecoreCloseRequestBusy = false;
    }
  },

  onClickAcceptCloseRequest() {
    return this._runCloseRequestAction(async (record) => {
      // A loan product out must be returned before the ärende is closed.
      const kwargs = {};
      if (record.data.has_loan_product) {
        const confirmed = await confirmLoanProductReturnedAtClose(
          this.dialogService,
          record.data.loan_product_details || "",
        );
        if (!confirmed) {
          return;
        }
        kwargs.loan_product_returned = true;
      }
      await this.env.services.orm.call(
        "maintenance.request",
        "action_accept_close_request",
        [[record.resId]],
        kwargs,
      );
      await this._refreshAfterCloseRequest();
    });
  },

  onClickDeclineCloseRequest() {
    return this._runCloseRequestAction(async (record) => {
      const action = await this.env.services.orm.call(
        "maintenance.request",
        "action_decline_close_request",
        [[record.resId]],
      );
      await this.env.services.action.doAction(action, {
        onClose: () => this._refreshAfterCloseRequest(),
      });
    });
  },
});
