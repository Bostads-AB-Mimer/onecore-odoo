/** @odoo-module **/

import { registry } from "@web/core/registry";
import { browser } from "@web/core/browser/browser";
import { kanbanView } from "@web/views/kanban/kanban_view";
import { RelationalModel } from "@web/model/relational_model/relational_model";
import { Group } from "@web/model/relational_model/group";
import { Domain } from "@web/core/domain";

/**
 * Maintenance request kanban whose folded/unfolded stage columns are
 * remembered per browser (localStorage), not per user and not in the
 * database — maintenance.stage.fold is shared by everyone.
 *
 * The stored map is sent to the server as the onecore_kanban_fold context
 * key; MaintenanceRequest._web_read_group_format applies it on top of the
 * default (everything unfolded except Återsänd).
 *
 * Actions whose context has onecore_cancelled_column also get the virtual
 * "Makulerade" column (group value -1, last, folded by default): the server
 * leaves cancelled ärenden out of the stage columns and puts every cancelled
 * ärende the search matches, whatever its archive filters, in that column
 * (MaintenanceRequest.web_read_group).
 */
const STORAGE_KEY = "onecore.maintenance.kanban.fold";
const STAGE_FIELD = "stage_id";
const CANCELLED_COLUMN_CONTEXT_KEY = "onecore_cancelled_column";
const CANCELLED_COLUMN_VALUE = -1;

function hasCancelledColumn(config) {
  return (
    Boolean(config.context?.[CANCELLED_COLUMN_CONTEXT_KEY]) &&
    config.groupBy?.[0] === STAGE_FIELD
  );
}

/** @returns {Object<string, boolean>} */
function readFoldState() {
  try {
    const parsed = JSON.parse(browser.localStorage.getItem(STORAGE_KEY));
    return parsed && typeof parsed === "object" && !Array.isArray(parsed)
      ? parsed
      : {};
  } catch {
    return {};
  }
}

function writeFoldState(stageId, isFolded) {
  try {
    const state = readFoldState();
    state[stageId] = isFolded;
    browser.localStorage.setItem(STORAGE_KEY, JSON.stringify(state));
  } catch {
    // Storage blocked (private mode etc.): the server default applies.
  }
}

class MaintenanceKanbanGroup extends Group {
  async toggle() {
    await super.toggle();
    if (this.groupByField?.name === STAGE_FIELD && this.value) {
      writeFoldState(this.value, this.isFolded);
    }
  }
}

class MaintenanceKanbanModel extends RelationalModel {
  static Group = MaintenanceKanbanGroup;

  async _webReadGroup(config, cache) {
    if (config.groupBy?.[0] !== STAGE_FIELD) {
      return super._webReadGroup(config, cache);
    }
    // Only for this call: the key must not leak into record/group contexts.
    // The action's onecore_cancelled_column is already in config.context;
    // the server adds the Makulerade column only when onecore_kanban_fold
    // says the call comes from this kanban.
    const context = config.context;
    config.context = { ...context, onecore_kanban_fold: readFoldState() };
    try {
      return await super._webReadGroup(config, cache);
    } finally {
      config.context = context;
    }
  }

  async _postprocessReadGroup(config, response) {
    const result = await super._postprocessReadGroup(config, response);
    const groupConfig = hasCancelledColumn(config)
      ? config.groups[CANCELLED_COLUMN_VALUE]
      : undefined;
    if (groupConfig) {
      // The column's records are every cancelled ärende the root domain
      // matches once its archive conditions are removed, as on the server;
      // the default parent & __extra_domain would keep a facet's
      // archive = False and match nothing.
      const domain = Domain.and([
        Domain.removeDomainLeaves(config.domain, ["archive"]),
        [["archive", "=", true]],
      ]).toList();
      groupConfig.initialDomain = domain;
      groupConfig.list.domain = groupConfig.extraDomain
        ? Domain.and([domain, groupConfig.extraDomain]).toList()
        : domain;
    }
    return result;
  }
}

registry.category("views").add("onecore_maintenance_request_kanban", {
  ...kanbanView,
  Model: MaintenanceKanbanModel,
});
