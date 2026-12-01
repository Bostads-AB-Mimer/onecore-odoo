/** @odoo-module **/
import { browser } from "@web/core/browser/browser";
import { user } from "@web/core/user";

const EMPTY_STATE = { groupKey: null, scrollTop: 0 };

export function mobileStateKey(actionId) {
  return `onecore_ui.mobile:${user.userId}:${actionId}`;
}

export function groupKey(group) {
  return `${group.groupByField.name}:${String(group.value)}`;
}

export function readMobileState(actionId) {
  try {
    const parsed = JSON.parse(
      browser.sessionStorage.getItem(mobileStateKey(actionId))
    );
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      return { ...EMPTY_STATE };
    }
    return {
      groupKey: typeof parsed.groupKey === "string" ? parsed.groupKey : null,
      scrollTop:
        typeof parsed.scrollTop === "number" && Number.isFinite(parsed.scrollTop)
          ? parsed.scrollTop
          : 0,
    };
  } catch {
    return { ...EMPTY_STATE };
  }
}

export function writeMobileState(actionId, patch) {
  try {
    const state = { ...readMobileState(actionId), ...patch };
    browser.sessionStorage.setItem(
      mobileStateKey(actionId),
      JSON.stringify(state)
    );
  } catch {
    // Storage blocked (private mode etc.): the list opens unselected.
  }
}

export function clearMobileState(actionId) {
  try {
    browser.sessionStorage.removeItem(mobileStateKey(actionId));
  } catch {
    // Storage blocked: nothing to clear.
  }
}
