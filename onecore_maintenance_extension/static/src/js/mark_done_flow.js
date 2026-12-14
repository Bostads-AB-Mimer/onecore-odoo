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
const REPLACED = "REPLACED";
const NO_ACTION = "NO_ACTION";
const NCS_MAX = 15;
const NO_RENEWAL = { ncsCode: "", subtypeId: false, subtypeName: "" };
// installationDate is set to today when the dialog opens
const NO_REPLACEMENT = {
    modelId: false,
    modelName: "",
    serialNumber: "",
    installationDate: "",
    // "Fortsätt utan modell": Utbytt saved without the new model
    withoutModel: false,
    // "Skriv ny": a model OneCore creates, with this name and these values as
    // typed. They are kept while another choice is picked.
    newModel: false,
    newName: "",
    manufacturer: "",
    price: "",
    installPrice: "",
    warrantyMonths: "",
};
// The keys "Skriv ny" writes, as setNewModelField takes them
const NEW_MODEL_KEYS = ["newName", "manufacturer", "price", "installPrice", "warrantyMonths"];
const MODEL_TEXT_MAX = 255;
// The largest price or warranty the server takes
const MODEL_NUMBER_MAX = 2147483647;
const DATE_PATTERN = /^\d{4}-\d{2}-\d{2}$/;
const MODEL_SEARCH_MIN = 2;

/** Typed kronor as a number, with a comma or point before the öre, else NaN. */
function typedAmount(value) {
    const text = typeof value === "string" ? value.replace(/\s/g, "") : "";
    return /^\d+([.,]\d{1,2})?$/.test(text) ? Number(text.replace(",", ".")) : NaN;
}

/** Typed whole months as a number, else NaN. */
function typedMonths(value) {
    const text = typeof value === "string" ? value.trim() : "";
    return /^\d+$/.test(text) ? Number(text) : NaN;
}

/** "8 990" or "8 990,50": kronor, with öre only when there are any. */
function kronor(value) {
    const amount = Number(value) || 0;
    const ore = Math.round(amount * 100) % 100 !== 0;
    return amount.toLocaleString("sv-SE", {
        minimumFractionDigits: ore ? 2 : 0,
        maximumFractionDigits: 2,
    });
}

/** Today in the browser's time zone, as YYYY-MM-DD. */
function todayIso() {
    const now = new Date();
    const pad = (value) => String(value).padStart(2, "0");
    return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
}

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
 * outcome, or an outcome, and a note), a "Nytt ytskikt" step after each surface
 * marked Förnyad (colour and material), a "Ny komponent" step after each
 * component marked Utbytt (model, serial number and installation date), then a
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
        //   renewal_ncs_code, renewal_subtype_id, renewal_subtype_name,
        //   replacement_model_id, replacement_model_name,
        //   replacement_manufacturer, replacement_price,
        //   replacement_install_price, replacement_warranty_months,
        //   replacement_serial_number, replacement_installation_date,
        //   replacement_component_id}]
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
        this.today = todayIso();
        this.noReplacement = { ...NO_REPLACEMENT, installationDate: this.today };
        // {componentId: number} of the last model search, to drop stale answers
        this.modelSearches = {};
        removeOldDrafts();
        this.state = useState({
            answers: { ...this.storedAnswers(), ...this.readDraft() },
            index: 0,
            saving: false,
            error: "",
            // {componentId: {status: "loading" | "ready" | "error", ncsCode,
            //   current: {id, name}, subtypes: [{id, name}]}}, not in the draft
            renewalOptions: {},
            // {componentId: {status: "loading" | "ready" | "error", models:
            //   [{id, name, manufacturer}], text, searched, searching,
            //   searchedOnce}}, not in the draft
            replacementOptions: {},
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
        this.searchModelsSoon = useDebounced(this.searchModels, 300);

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
                } else if (kind === "replacement") {
                    this.loadReplacementOptions(component);
                }
            },
            () => [this.step.kind, this.step.component]
        );
    }

    /**
     * A step per component, a renewal step after each one answered Förnyad, a
     * replacement step after each one answered Utbytt, then the summary, which
     * has Spara.
     */
    get steps() {
        const steps = [];
        this.props.components.forEach((component, position) => {
            steps.push({ kind: "component", component, position });
            const { outcome } = this.answerFor(component);
            if (outcome === RENEWED) {
                steps.push({ kind: "renewal", component, position });
            } else if (outcome === REPLACED) {
                steps.push({ kind: "replacement", component, position });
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
        if (step.kind === "replacement") {
            return this.replacementReady(step.component);
        }
        return step.kind !== "component" || Boolean(this.answerFor(step.component).outcome);
    }

    get canSave() {
        if (this.state.saving) {
            return false;
        }
        return this.props.components.every(
            (component) =>
                this.answerFor(component).outcome && this.replacementReady(component)
        );
    }

    answerFor(component) {
        return (
            this.state.answers[component.id] || {
                outcome: false,
                action: "",
                note: "",
                ...NO_RENEWAL,
                ...this.noReplacement,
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

    /**
     * Whether OneCore already replaced the component: the row keeps Utbytt,
     * and the server refuses any other outcome.
     */
    outcomeFixed(component) {
        return Boolean(component.replacement_component_id && component.outcome === REPLACED);
    }

    /**
     * Whether OneCore already made the new component for this row: the stored
     * replacement then stays as it is.
     */
    replacementLocked(component) {
        return Boolean(
            component.replacement_component_id &&
                component.outcome === REPLACED &&
                this.answerFor(component).outcome === REPLACED
        );
    }

    validDate(value) {
        return (
            typeof value === "string" &&
            DATE_PATTERN.test(value) &&
            !Number.isNaN(Date.parse(value)) &&
            value <= this.today
        );
    }

    /**
     * Whether an Utbytt has what Spara needs: a valid installation date and a
     * model, a written new model or "Fortsätt utan modell". True for other
     * outcomes.
     */
    replacementReady(component) {
        const answer = this.answerFor(component);
        if (answer.outcome !== REPLACED || this.replacementLocked(component)) {
            return true;
        }
        return (
            this.validDate(answer.installationDate) &&
            Boolean(
                answer.modelId ||
                    answer.withoutModel ||
                    (answer.newModel && this.validNewModel(answer))
            )
        );
    }

    /**
     * Whether "Skriv ny" has every value: a name and manufacturer of at most
     * MODEL_TEXT_MAX characters, prices of 0 kr or more and a warranty of 0 or
     * more whole months, none above MODEL_NUMBER_MAX.
     */
    validNewModel(answer) {
        const text = (value) =>
            typeof value === "string" &&
            Boolean(value.trim()) &&
            value.trim().length <= MODEL_TEXT_MAX;
        return (
            text(answer.newName) &&
            text(answer.manufacturer) &&
            typedAmount(answer.price) <= MODEL_NUMBER_MAX &&
            typedAmount(answer.installPrice) <= MODEL_NUMBER_MAX &&
            typedMonths(answer.warrantyMonths) <= MODEL_NUMBER_MAX
        );
    }

    /** Whether the component's stored new component has a written model. */
    storedNewModel(component) {
        return Boolean(!component.replacement_model_id && component.replacement_model_name);
    }

    kronor(value) {
        return kronor(value);
    }

    /** "Ny modell X (ny) · Tillverkare Y · Pris …" for a written model. */
    newModelParts(name, manufacturer, price, installPrice, warrantyMonths) {
        // A summary can be reached before every value is filled in
        const amount = (value) => (Number.isFinite(value) ? `${kronor(value)} kr` : "saknas");
        return [
            `Ny modell ${name || "saknas"} (ny)`,
            `Tillverkare ${manufacturer || "saknas"}`,
            `Pris ${amount(price)}`,
            `Installationspris ${amount(installPrice)}`,
            Number.isFinite(warrantyMonths) ? `Garanti ${warrantyMonths} mån` : "Garanti saknas",
        ];
    }

    /**
     * "Ny modell Bosch SMS4 · Serienummer 123 · Installerad 2026-12-08", or
     * that the new component is missing.
     */
    replacementText(component) {
        const answer = this.answerFor(component);
        if (answer.outcome !== REPLACED) {
            return "";
        }
        if (this.replacementLocked(component)) {
            const model = this.storedNewModel(component)
                ? this.newModelParts(
                      component.replacement_model_name,
                      component.replacement_manufacturer,
                      component.replacement_price,
                      component.replacement_install_price,
                      component.replacement_warranty_months
                  )
                : [`Ny modell ${component.replacement_model_name}`];
            return [
                ...model,
                component.replacement_serial_number &&
                    `Serienummer ${component.replacement_serial_number}`,
                component.replacement_installation_date &&
                    `Installerad ${component.replacement_installation_date}`,
            ]
                .filter(Boolean)
                .join(" · ");
        }
        let parts;
        if (answer.modelId) {
            parts = [`Ny modell ${answer.modelName}`];
        } else if (answer.newModel) {
            parts = this.newModelParts(
                answer.newName.trim(),
                answer.manufacturer.trim(),
                typedAmount(answer.price),
                typedAmount(answer.installPrice),
                typedMonths(answer.warrantyMonths)
            );
        } else {
            return answer.withoutModel ? "Ny komponent saknas" : "Ny modell är inte vald";
        }
        if (answer.serialNumber.trim()) {
            parts.push(`Serienummer ${answer.serialNumber.trim()}`);
        }
        if (answer.installationDate) {
            parts.push(`Installerad ${answer.installationDate}`);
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
        if (this.outcomeFixed(component) && outcome !== REPLACED) {
            return;
        }
        let answer = { ...this.answerFor(component), outcome, action };
        if (outcome !== RENEWED) {
            answer = { ...answer, ...NO_RENEWAL };
        }
        if (outcome !== REPLACED) {
            answer = { ...answer, ...this.noReplacement };
        }
        this.state.answers[component.id] = answer;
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
                ...this.noReplacement,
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

    /**
     * Checks once per dialog that OneCore can give the models of the old
     * component's subtype; the models come with a search.
     */
    async loadReplacementOptions(component, force = false) {
        const current = this.state.replacementOptions[component.id];
        if (current && !force) {
            return;
        }
        const text = current?.text || "";
        const search = (this.modelSearches[component.id] || 0) + 1;
        this.modelSearches[component.id] = search;
        this.state.replacementOptions[component.id] = {
            status: "loading",
            models: [],
            text,
            searched: "",
            searching: false,
            // A search has answered: "Fortsätt utan modell" stays offered
            searchedOnce: Boolean(current?.searchedOnce),
        };
        const searchText = text.trim().length >= MODEL_SEARCH_MIN ? text.trim() : "";
        const result = await this.fetchModels(component, searchText);
        if (status(this) === "destroyed" || this.modelSearches[component.id] !== search) {
            return;
        }
        const options = this.state.replacementOptions[component.id];
        if (!result?.ok) {
            options.status = "error";
            return;
        }
        options.status = "ready";
        options.models = result.models;
        options.searched = searchText;
        if (searchText) {
            options.searchedOnce = true;
        }
        // Typed while it loaded
        if (options.text !== text) {
            this.setModelSearch(component, options.text);
        }
    }

    /** get_replacement_options, or null when it failed. */
    async fetchModels(component, searchText) {
        try {
            return await this.orm.call("maintenance.request", "get_replacement_options", [
                [this.props.resId],
                component.id,
                searchText,
            ]);
        } catch {
            return null;
        }
    }

    setModelSearch(component, text) {
        const options = this.state.replacementOptions[component.id];
        if (!options) {
            return;
        }
        options.text = text;
        // While loading, the load searches the text when it is done
        if (options.status !== "ready") {
            return;
        }
        if (text.trim().length < MODEL_SEARCH_MIN) {
            // An answer to an earlier search is no longer wanted
            this.searchModelsSoon.cancel();
            this.modelSearches[component.id] = (this.modelSearches[component.id] || 0) + 1;
            options.models = [];
            options.searched = "";
            options.searching = false;
            return;
        }
        options.searching = true;
        this.searchModelsSoon(component, text);
    }

    /** Searches the models of the old component's subtype by name. */
    async searchModels(component, text) {
        const pending = this.state.replacementOptions[component.id];
        // Typed on, failed or reloaded since this search was asked for
        if (!pending || pending.status !== "ready" || pending.text !== text) {
            return;
        }
        const searchText = text.trim();
        const search = (this.modelSearches[component.id] || 0) + 1;
        this.modelSearches[component.id] = search;
        const result = await this.fetchModels(component, searchText);
        if (status(this) === "destroyed" || this.modelSearches[component.id] !== search) {
            return;
        }
        const options = this.state.replacementOptions[component.id];
        if (!options || options.status !== "ready") {
            return;
        }
        options.searching = false;
        if (!result?.ok) {
            options.status = "error";
            return;
        }
        options.models = result.models;
        options.searched = searchText;
        options.searchedOnce = true;
    }

    retryReplacementOptions(component) {
        this.loadReplacementOptions(component, true);
    }

    /** "Bosch SMS4": the manufacturer, then the model's name (its id without either). */
    modelLabel(model) {
        return [model.manufacturer, model.name].filter(Boolean).join(" ") || model.id;
    }

    selectModel(component, model) {
        this.state.answers[component.id] = {
            ...this.answerFor(component),
            modelId: model.id,
            modelName: this.modelLabel(model),
            withoutModel: false,
            newModel: false,
        };
        this.writeDraft();
    }

    continueWithoutModel(component) {
        this.state.answers[component.id] = {
            ...this.answerFor(component),
            modelId: false,
            modelName: "",
            withoutModel: true,
            newModel: false,
        };
        this.writeDraft();
    }

    /** "Skriv ny": opens the fields for a new model, keeping what was typed. */
    writeNewModel(component) {
        this.state.answers[component.id] = {
            ...this.answerFor(component),
            modelName: "",
            modelId: false,
            withoutModel: false,
            newModel: true,
        };
        this.writeDraft();
    }

    setNewModelField(component, key, value) {
        if (!NEW_MODEL_KEYS.includes(key)) {
            return;
        }
        this.state.answers[component.id] = { ...this.answerFor(component), [key]: value };
        this.writeDraftSoon();
    }

    setSerial(component, serialNumber) {
        this.state.answers[component.id] = { ...this.answerFor(component), serialNumber };
        this.writeDraftSoon();
    }

    setInstallationDate(component, installationDate) {
        this.state.answers[component.id] = {
            ...this.answerFor(component),
            installationDate,
        };
        this.writeDraftSoon();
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
            if (answer.outcome === REPLACED) {
                outcome.replacement = {
                    model_id: answer.modelId || false,
                    model_name: answer.modelId ? answer.modelName || "" : "",
                    serial_number: answer.serialNumber || "",
                    installation_date: answer.installationDate || "",
                };
                if (!answer.modelId && answer.newModel) {
                    Object.assign(outcome.replacement, {
                        model_name: answer.newName.trim(),
                        manufacturer: answer.manufacturer.trim(),
                        price: typedAmount(answer.price),
                        install_price: typedAmount(answer.installPrice),
                        warranty_months: typedMonths(answer.warrantyMonths),
                    });
                }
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
            component.replacement_model_id || "",
            ...(this.storedNewModel(component)
                ? [
                      component.replacement_model_name,
                      component.replacement_manufacturer || "",
                      component.replacement_price || 0,
                      component.replacement_install_price || 0,
                      component.replacement_warranty_months || 0,
                  ]
                : []),
            component.replacement_serial_number || "",
            component.replacement_installation_date || "",
            component.replacement_component_id || "",
        ]);
    }

    /** The answer for a component if it is still on the ärende and offered. */
    validAnswer(component, saved, actionsOk) {
        if (!saved || typeof saved !== "object") {
            return null;
        }
        const offered = component.outcomes.some(([key]) => key === saved.outcome);
        // A row OneCore has replaced stays Utbytt
        const outcome = this.outcomeFixed(component) ? REPLACED : offered ? saved.outcome : false;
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
        const text = (value) => (typeof value === "string" ? value : "");
        const modelId = typeof saved.modelId === "string" && saved.modelId ? saved.modelId : false;
        const newModel = !modelId && saved.newModel === true;
        const replacement =
            outcome === REPLACED
                ? {
                      modelId,
                      modelName: modelId ? text(saved.modelName) : "",
                      serialNumber: text(saved.serialNumber),
                      installationDate: DATE_PATTERN.test(text(saved.installationDate))
                          ? saved.installationDate
                          : this.today,
                      withoutModel: !modelId && !newModel && saved.withoutModel === true,
                      newModel,
                      newName: text(saved.newName),
                      manufacturer: text(saved.manufacturer),
                      price: text(saved.price),
                      installPrice: text(saved.installPrice),
                      warrantyMonths: text(saved.warrantyMonths),
                  }
                : this.noReplacement;
        return {
            outcome,
            action,
            note: typeof saved.note === "string" ? saved.note : "",
            ...renewal,
            subtypeName: renewal.subtypeId ? renewal.subtypeName : "",
            ...replacement,
        };
    }

    storedAnswers() {
        const answers = {};
        for (const component of this.props.components) {
            if (component.outcome || component.outcome_note) {
                const replaced = component.outcome === REPLACED && !component.replacement_model_id;
                // Saved before as Utbytt with a written model
                const newModel = replaced && Boolean(component.replacement_model_name);
                const typed = (value) => (newModel ? String(value ?? 0) : "");
                answers[component.id] = this.validAnswer(component, {
                    outcome: component.outcome,
                    action: component.action,
                    note: component.outcome_note,
                    ncsCode: component.renewal_ncs_code,
                    subtypeId: component.renewal_subtype_id || false,
                    subtypeName: component.renewal_subtype_name,
                    modelId: component.replacement_model_id || false,
                    modelName: component.replacement_model_name,
                    newName: newModel ? component.replacement_model_name : "",
                    serialNumber: component.replacement_serial_number,
                    installationDate: component.replacement_installation_date,
                    newModel,
                    manufacturer: newModel ? component.replacement_manufacturer : "",
                    price: typed(component.replacement_price),
                    installPrice: typed(component.replacement_install_price),
                    warrantyMonths: typed(component.replacement_warranty_months),
                    // Saved before as Utbytt without the new model
                    withoutModel: replaced && !newModel,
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
