/** @odoo-module **/

// The chatter's log filters, each mapped to the message categories it shows.
// Mirrors LOG_FILTER_CATEGORIES in models/mail_message.py.
export const ONECORE_DEFAULT_LOG_FILTER = "notes_and_communication";

export const ONECORE_LOG_FILTER_CATEGORIES = {
  event: ["event"],
  internal_note: ["internal_note"],
  communication: ["communication"],
  [ONECORE_DEFAULT_LOG_FILTER]: ["internal_note", "communication"],
};
