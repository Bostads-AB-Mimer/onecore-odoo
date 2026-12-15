/** @odoo-module **/

import { patch } from "@web/core/utils/patch";
import { Record } from "@web/model/relational_model/record";
import { isMissingRequiredAnswer } from "./required_answers";

/**
 * Block saving while a required question is unanswered, through the same
 * path Odoo uses for required fields ("Missing required fields" notice and
 * the field marked invalid). Odoo's own check skips property sub-fields.
 *
 * Mirrors the server: answers are checked on a new record and when the
 * answers or the form (the definition record) changed, never on an untouched
 * old ticket, so a stage move on a ticket that arrived without answers
 * still saves.
 *
 * A block whose questions were changed with the gear (a question added,
 * changed or deleted, flagged `definition_changed` or `definition_deleted`)
 * is not checked on a saved ticket with a form for the block, unless the form
 * of any block changes in the same save. That is configuration, not
 * answering, and matches the server's exemption per block.
 *
 * Odoo also runs this check after every field edit with `removeInvalidOnly`,
 * to clear marks on fields that became valid. In that mode a block only
 * stays marked if it already was; new marks appear on a save attempt, like
 * for other required fields.
 */
patch(Record.prototype, {
    _checkValidity(options = {}) {
        const missing = this._propertiesFieldsWithMissingAnswers();
        const markedBefore = missing.filter((fieldName) => this._invalidFields.has(fieldName));
        // the notification is shown once, with the questions included
        const valid = super._checkValidity({ ...options, displayNotification: false });
        if (options.silent) {
            return valid && !missing.length;
        }
        const toMark = options.removeInvalidOnly ? markedBefore : missing;
        for (const fieldName of toMark) {
            this._unsetRequiredFields.add(fieldName);
            this._invalidFields.add(fieldName);
        }
        const isValid = !this._invalidFields.size;
        if (!isValid && options.displayNotification) {
            this._closeInvalidFieldsNotification = this._displayInvalidFieldNotification();
        }
        return isValid;
    },

    _propertiesFieldsWithMissingAnswers() {
        const missing = [];
        for (const fieldName in this.activeFields) {
            const field = this.fields[fieldName];
            if (field?.type !== "properties" || this._isInvisible(fieldName)) {
                continue;
            }
            const touched =
                this.isNew ||
                fieldName in this._changes ||
                field.definition_record in this._changes;
            if (!touched || this._isQuestionEdit(fieldName)) {
                continue;
            }
            const properties = this.data[fieldName] || [];
            if (properties.some(isMissingRequiredAnswer)) {
                missing.push(fieldName);
            }
        }
        return missing;
    },

    /**
     * Whether saving the properties field `fieldName` changes the questions
     * of its block (the gear editor) rather than only answers: the record is
     * saved, the block has a form, no properties field's form is among the
     * changes, and a question carries `definition_changed` or
     * `definition_deleted`.
     *
     * @param {string} fieldName a properties field
     * @returns {boolean}
     */
    _isQuestionEdit(fieldName) {
        const definitionRecord = this.fields[fieldName].definition_record;
        if (this.isNew || !this.data[definitionRecord]) {
            return false;
        }
        for (const name in this.activeFields) {
            const field = this.fields[name];
            if (field?.type === "properties" && field.definition_record in this._changes) {
                return false;
            }
        }
        const properties = this.data[fieldName] || [];
        return properties.some(
            (property) => property?.definition_changed || property?.definition_deleted
        );
    },
});
