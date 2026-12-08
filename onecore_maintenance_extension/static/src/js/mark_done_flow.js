/** @odoo-module **/

import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { useDebounced } from "@web/core/utils/timing";
import { browser } from "@web/core/browser/browser";
import { user } from "@web/core/user";
import { RPCError } from "@web/core/network/rpc";
import { Dialog } from "@web/core/dialog/dialog";
import {
    AlertDialog,
    ConfirmationDialog,
} from "@web/core/confirmation_dialog/confirmation_dialog";
import { standardWidgetProps } from "@web/views/widgets/standard_widget_props";
import { Component, status, useEffect, useRef, useState } from "@odoo/owl";

const DRAFT_PREFIX = "onecore_mark_done:";
const DRAFT_MAX_AGE_MS = 7 * 24 * 60 * 60 * 1000;
const RENEWED = "RENEWED";
const NO_ACTION = "NO_ACTION";
const NCS_MAX = 15;
const NO_RENEWAL = { ncsCode: "", subtypeId: false, subtypeName: "" };

/**
 * Removes stored answers older than a week, for every ärende and user on this
 * device. Storage can be blocked or full: the flow then runs without it.
 */
function removeOldDrafts() {
    try {
        const storage = browser.localStorage;
        const old = [];
        for (let i = 0; i < storage.length; i++) {
            const key = storage.key(i);
            if (!key?.startsWith(DRAFT_PREFIX)) {
                continue;
            }
            let savedAt = 0;
            try {
                savedAt = JSON.parse(storage.getItem(key))?.savedAt || 0;
            } catch {
                savedAt = 0;
            }
            if (Date.now() - savedAt > DRAFT_MAX_AGE_MS) {
                old.push(key);
            }
        }
        for (const key of old) {
            storage.removeItem(key);
        }
    } catch {
        // Storage blocked
    }
}

/**
 * "Markera som utförd": a step per component (an action from OneCore with its
 * outcome, or an outcome, and a note), a "Nytt ytskikt" step after each surface marked Förnyad (colour and material), then a
 * summary whose Spara registers the outcomes and moves the ärende to Utförd.
 */
export class MarkDoneDialog extends Component {
    static template = "onecore_maintenance_extension.MarkDoneDialog";
    static components = { Dialog };
    static props = {
        close: Function,
        resId: Number,
        // [{id, name, subtype_name, space_name, note, outcomes: [[key, label]],
        //   actions: [[name, key, label]], action, outcome, outcome_note,
        //   renewal_ncs_code, renewal_subtype_id, renewal_subtype_name}]
        components: Array,
        contractor: Boolean,
        // False when OneCore's actions could not be read
        actionsOk: Boolean,
        onSaved: Function,
        // Called with the server's message; resolves to true when the ärende
        // can no longer be marked as utförd
        onRefused: Function,
    };

    setup() {
        // Not useService: a save must still settle after the dialog closes
        this.orm = this.env.services.orm;
        this.bodyRef = useRef("body");
        this.draftKey = `${DRAFT_PREFIX}${user.userId}:${this.props.resId}`;
        removeOldDrafts();
        this.state = useState({
            answers: { ...this.storedAnswers(), ...this.readDraft() },
            index: 0,
            saving: false,
            error: "",
            // {componentId: {status: "loading" | "ready" | "error", ncsCode,
            //   current: {id, name}, subtypes: [{id, name}]}}, not in the draft
            renewalOptions: {},
            // {componentId: true} where today's outcomes show instead of the actions
            otherOutcome: {},
        });
        for (const component of this.props.components) {
            const answer = this.answerFor(component);
            if (
                component.actions.length &&
                answer.outcome &&
                answer.outcome !== NO_ACTION &&
                !answer.action
            ) {
                this.state.otherOutcome[component.id] = true;
            }
        }
        this.state.index = this.firstOpenStepIndex();
        this.writeDraftSoon = useDebounced(this.writeDraft, 300, { execBeforeUnmount: true });

        // Each step starts at the top. Block body: scrollTo can return a promise
        useEffect(
            () => {
                this.bodyRef.el?.closest(".modal-body")?.scrollTo(0, 0);
            },
            () => [this.state.index]
        );
        useEffect(
            (kind, component) => {
                if (kind === "renewal") {
                    this.loadRenewalOptions(component);
                }
            },
            () => [this.step.kind, this.step.component]
        );
    }

    /**
     * A step per component, a renewal step after each one answered Förnyad,
     * then the summary, which has Spara.
     */
    get steps() {
        const steps = [];
        this.props.components.forEach((component, position) => {
            steps.push({ kind: "component", component, position });
            if (this.answerFor(component).outcome === RENEWED) {
                steps.push({ kind: "renewal", component, position });
            }
        });
        steps.push({ kind: "summary", final: true });
        return steps;
    }

    get step() {
        const steps = this.steps;
        return steps[Math.min(this.state.index, steps.length - 1)];
    }

    get isFirstStep() {
        return this.state.index === 0;
    }

    get progressPercent() {
        const { position } = this.step;
        return Math.round(((position + 1) / this.props.components.length) * 100);
    }

    get canGoNext() {
        const step = this.step;
        return step.kind !== "component" || Boolean(this.answerFor(step.component).outcome);
    }

    get canSave() {
        if (this.state.saving) {
            return false;
        }
        return this.props.components.every((component) => this.answerFor(component).outcome);
    }

    answerFor(component) {
        return (
            this.state.answers[component.id] || {
                outcome: false,
                action: "",
                note: "",
                ...NO_RENEWAL,
            }
        );
    }

    /** The actions show unless the component has none or Annat utfall was chosen. */
    showsActions(component) {
        return component.actions.length > 0 && !this.state.otherOutcome[component.id];
    }

    noActionOption(component) {
        return component.outcomes.find(([key]) => key === NO_ACTION);
    }

    stepIndexOf(component) {
        return this.steps.findIndex(
            (step) => step.kind === "component" && step.component.id === component.id
        );
    }

    /** "Ny färg S 1002-Y · Nytt material Parkett", with the parts that are set. */
    renewalText(component) {
        const answer = this.answerFor(component);
        if (answer.outcome !== RENEWED) {
            return "";
        }
        const parts = [];
        if (answer.ncsCode) {
            parts.push(`Ny färg ${answer.ncsCode}`);
        }
        if (answer.subtypeId) {
            parts.push(`Nytt material ${answer.subtypeName}`);
        }
        return parts.join(" · ");
    }

    /** The outcome's label with the action, e.g. "Utbytt (Byte)". */
    outcomeLabel(component) {
        const { outcome, action } = this.answerFor(component);
        const option = component.outcomes.find(([key]) => key === outcome);
        if (!option) {
            return "Inget utfall valt";
        }
        return action ? `${option[1]} (${action})` : option[1];
    }

    firstOpenStepIndex() {
        const index = this.steps.findIndex(
            (step) => step.kind === "component" && !this.answerFor(step.component).outcome
        );
        return index === -1 ? this.steps.length - 1 : index;
    }

    selectOutcome(component, outcome, action = "") {
        const answer = { ...this.answerFor(component), outcome, action };
        this.state.answers[component.id] =
            outcome === RENEWED ? answer : { ...answer, ...NO_RENEWAL };
        this.writeDraft();
    }

    selectAction(component, [name, outcome]) {
        this.selectOutcome(component, outcome, name);
    }

    showOtherOutcomes(component) {
        this.state.otherOutcome[component.id] = true;
        const answer = this.answerFor(component);
        if (answer.action) {
            this.selectOutcome(component, answer.outcome, "");
        }
    }

    showActions(component) {
        this.state.otherOutcome[component.id] = false;
        const answer = this.answerFor(component);
        if (answer.outcome && !answer.action) {
            this.state.answers[component.id] = {
                ...answer,
                outcome: false,
                action: "",
                ...NO_RENEWAL,
            };
            this.writeDraft();
        }
    }

    setNcs(component, ncsCode) {
        this.state.answers[component.id] = {
            ...this.answerFor(component),
            ncsCode: ncsCode.slice(0, NCS_MAX),
        };
        this.writeDraftSoon();
    }

    selectSubtype(component, subtypeId, subtypeName) {
        this.state.answers[component.id] = {
            ...this.answerFor(component),
            subtypeId,
            subtypeName: subtypeId ? subtypeName : "",
        };
        this.writeDraft();
    }

    /** Reads the surface's colour and materials once per dialog. */
    async loadRenewalOptions(component) {
        if (this.state.renewalOptions[component.id]) {
            return;
        }
        this.state.renewalOptions[component.id] = { status: "loading" };
        let result = null;
        try {
            result = await this.orm.call("maintenance.request", "get_renewal_options", [
                [this.props.resId],
                component.id,
            ]);
        } catch {
            result = null;
        }
        if (status(this) === "destroyed") {
            return;
        }
        if (!result?.ok) {
            this.state.renewalOptions[component.id] = { status: "error" };
            return;
        }
        this.state.renewalOptions[component.id] = {
            status: "ready",
            ncsCode: result.ncs_code,
            current: result.current_subtype,
            subtypes: result.subtypes,
        };
        const answer = this.answerFor(component);
        if (answer.subtypeId && !result.subtypes.some(({ id }) => id === answer.subtypeId)) {
            this.selectSubtype(component, false, "");
        }
    }

    setNote(component, note) {
        this.state.answers[component.id] = { ...this.answerFor(component), note };
        this.writeDraftSoon();
    }

    goTo(index) {
        if (this.state.saving) {
            return;
        }
        this.state.error = "";
        this.state.index = Math.max(0, Math.min(index, this.steps.length - 1));
    }

    previous() {
        this.goTo(this.state.index - 1);
    }

    next() {
        if (this.canGoNext) {
            this.goTo(this.state.index + 1);
        }
    }

    async save() {
        if (!this.canSave) {
            return;
        }
        const { components, resId } = this.props;
        const outcomes = components.map((component) => {
            const answer = this.answerFor(component);
            const outcome = {
                id: component.id,
                outcome: answer.outcome,
                action: answer.action || "",
                note: answer.note || "",
            };
            if (answer.outcome === RENEWED) {
                outcome.renewal = {
                    ncs_code: answer.ncsCode || "",
                    subtype_id: answer.subtypeId || false,
                    subtype_name: answer.subtypeName || "",
                };
            }
            return outcome;
        });
        this.state.saving = true;
        this.state.error = "";
        try {
            await this.orm.call("maintenance.request", "action_register_outcomes", [
                [resId],
                outcomes,
            ]);
        } catch (error) {
            if (error instanceof RPCError && error.exceptionName?.startsWith("odoo.exceptions.")) {
                await this.refused(error.data?.message || "Kunde inte spara.");
                return;
            }
            if (status(this) !== "destroyed") {
                this.state.saving = false;
            }
            throw error;
        }
        this.clearDraft();
        if (status(this) !== "destroyed") {
            this.props.close();
        }
        await this.props.onSaved();
    }

    /**
     * Spara was refused: drop the answers and close when the ärende can no
     * longer be marked as utförd, otherwise show the message.
     */
    async refused(message) {
        let closed = false;
        try {
            closed = await this.props.onRefused(message);
        } finally {
            if (closed) {
                this.clearDraft();
                if (status(this) !== "destroyed") {
                    this.props.close();
                }
            } else if (status(this) !== "destroyed") {
                this.state.saving = false;
                this.state.error = message;
            }
        }
    }

    // Answers: the stored outcomes, overridden by a draft in localStorage for
    // components whose stored outcome hasn't changed since the draft

    /** A component's stored outcome, as kept in the draft. */
    storedOf(component) {
        return JSON.stringify([
            component.outcome || false,
            component.action || "",
            component.outcome_note || "",
            component.renewal_ncs_code || "",
            component.renewal_subtype_id || "",
        ]);
    }

    /** The answer for a component if it is still on the ärende and offered. */
    validAnswer(component, saved, actionsOk) {
        if (!saved || typeof saved !== "object") {
            return null;
        }
        const offered = component.outcomes.some(([key]) => key === saved.outcome);
        const outcome = offered ? saved.outcome : false;
        // Kept while OneCore offers it with the same outcome, or cannot be read
        const action =
            outcome &&
            typeof saved.action === "string" &&
            (!actionsOk ||
                component.actions.some(([name, key]) => name === saved.action && key === outcome))
                ? saved.action
                : "";
        const renewal =
            outcome === RENEWED
                ? {
                      ncsCode:
                          typeof saved.ncsCode === "string" ? saved.ncsCode.slice(0, NCS_MAX) : "",
                      subtypeId: typeof saved.subtypeId === "string" ? saved.subtypeId : false,
                      subtypeName: typeof saved.subtypeName === "string" ? saved.subtypeName : "",
                  }
                : NO_RENEWAL;
        return {
            outcome,
            action,
            note: typeof saved.note === "string" ? saved.note : "",
            ...renewal,
            subtypeName: renewal.subtypeId ? renewal.subtypeName : "",
        };
    }

    storedAnswers() {
        const answers = {};
        for (const component of this.props.components) {
            if (component.outcome || component.outcome_note) {
                answers[component.id] = this.validAnswer(component, {
                    outcome: component.outcome,
                    action: component.action,
                    note: component.outcome_note,
                    ncsCode: component.renewal_ncs_code,
                    subtypeId: component.renewal_subtype_id || false,
                    subtypeName: component.renewal_subtype_name,
                }, this.props.actionsOk);
            }
        }
        return answers;
    }

    readDraft() {
        let draft = null;
        try {
            draft = JSON.parse(browser.localStorage.getItem(this.draftKey) || "null");
        } catch {
            draft = null;
        }
        const answers = {};
        if (!draft || typeof draft !== "object") {
            return answers;
        }
        for (const component of this.props.components) {
            // Someone saved an outcome for it since: that answer is stale
            if (draft.stored?.[component.id] !== this.storedOf(component)) {
                continue;
            }
            const answer = this.validAnswer(
                component,
                draft.answers?.[component.id],
                this.props.actionsOk
            );
            if (answer) {
                answers[component.id] = answer;
            }
        }
        return answers;
    }

    writeDraft() {
        try {
            browser.localStorage.setItem(
                this.draftKey,
                JSON.stringify({
                    answers: this.state.answers,
                    stored: Object.fromEntries(
                        this.props.components.map((component) => [
                            component.id,
                            this.storedOf(component),
                        ])
                    ),
                    savedAt: Date.now(),
                })
            );
        } catch {
            // Storage blocked or full
        }
    }

    clearDraft() {
        this.writeDraftSoon.cancel();
        try {
            browser.localStorage.removeItem(this.draftKey);
        } catch {
            // Storage blocked
        }
    }
}

/** The "Markera som utförd" button in the form header. */
export class MarkDoneButton extends Component {
    static template = "onecore_maintenance_extension.MarkDoneButton";
    static props = { ...standardWidgetProps };

    setup() {
        this.orm = useService("orm");
        this.dialog = useService("dialog");
        this.notification = useService("notification");
        this.state = useState({ busy: false });
    }

    async onClick() {
        if (this.state.busy) {
            return;
        }
        this.state.busy = true;
        try {
            await this.open();
        } finally {
            this.state.busy = false;
        }
    }

    async open() {
        const record = this.props.record;
        if (await record.isDirty()) {
            if (!(await this.confirmSave()) || !(await record.save())) {
                return;
            }
        }
        const resId = record.resId;
        const check = await this.orm.call("maintenance.request", "check_can_mark_done", [
            [resId],
        ]);
        // Paged to another ärende while the check ran
        if (this.props.record.resId !== resId) {
            return;
        }
        if (check.error) {
            // Shows the ärende as it is now, e.g. already Utförd from elsewhere
            if (await this.canReload(resId)) {
                await this.reload(resId);
            }
            this.dialog.add(AlertDialog, {
                title: "Kan inte markera som utförd",
                body: check.error,
            });
            return;
        }
        this.dialog.add(MarkDoneDialog, {
            resId,
            components: check.components,
            contractor: check.contractor,
            actionsOk: check.actions_ok !== false,
            onSaved: () => this.onSaved(resId),
            onRefused: (message) => this.onRefused(resId, message),
        });
    }

    confirmSave() {
        return new Promise((resolve) => {
            this.dialog.add(ConfirmationDialog, {
                title: "Osparade ändringar",
                body: "Ärendet har ändringar som inte är sparade. Spara dem och fortsätt?",
                confirmLabel: "Spara och fortsätt",
                cancelLabel: "Avbryt",
                confirm: () => resolve(true),
                cancel: () => resolve(false),
            });
        });
    }

    // Called by the dialog, also after the button is gone (left the form, or
    // hidden by a reload)

    /** Whether the form shows this ärende with no unsaved changes to lose. */
    async canReload(resId) {
        const record = this.props.record;
        return (
            status(this) !== "destroyed" && record.resId === resId && !(await record.isDirty())
        );
    }

    /**
     * Reloads the form and its chatter. Record.load() leaves the chatter as
     * it was; only a model load tells it to fetch new messages.
     */
    async reload(resId) {
        await this.props.record.load();
        this.env.bus.trigger("MAIL:RELOAD-THREAD", { model: "maintenance.request", id: resId });
    }

    async onSaved(resId) {
        this.notification.add("Ärendet är markerat som utfört.", { type: "success" });
        // Stage, read-only fields and this button follow from the new stage
        if (await this.canReload(resId)) {
            await this.reload(resId);
        }
    }

    async onRefused(resId, message) {
        const record = this.props.record;
        if (!(await this.canReload(resId))) {
            return false;
        }
        await this.reload(resId);
        if (record.data.can_mark_done) {
            return false;
        }
        this.notification.add(message, { type: "warning" });
        return true;
    }
}

registry.category("view_widgets").add("mark_done_button", {
    component: MarkDoneButton,
    fieldDependencies: [{ name: "can_mark_done", type: "boolean" }],
});
