/** @odoo-module **/
import { Component, useState } from "@odoo/owl";
import { _t } from "@web/core/l10n/translation";
import { View } from "@web/views/view";
import { Field } from "@web/views/fields/field";
import { isNull } from "@web/views/utils";
import { Record } from "@web/model/record";
import { ActionHelper } from "@web/views/action_helper";
import { isRelational } from "@web/model/relational_model/utils";
import { ViewScaleSelector } from "@web/views/view_components/view_scale_selector";
import { MobileGroup } from "./mobile_group";
import { MobileRecord } from "./mobile_record";
import {
  clearMobileState,
  groupKey,
  readMobileState,
  writeMobileState,
} from "./mobile_view_state";
export class MobileRenderer extends Component {
  static props = ["archInfo", "list", "openRecord", "noContentHelp?"];
  setup() {
    this.actionId = this.env.config.actionId;
    this.state = useState({
      selectedGroupKey: readMobileState(this.actionId).groupKey || false,
    });
  }

  getGroupsOrRecords() {
    const { list } = this.props;
    if (list.isGrouped) {
      return [...list.groups]
        .sort((a, b) =>
          a.value && !b.value ? 1 : !a.value && b.value ? -1 : 0
        )
        .map((group, i) => ({
          group,
          key: isNull(group.value) ? `group_key_${i}` : String(group.value),
        }));
    } else {
      return list.records.map((record) => ({
        record,
        key: record.id,
      }));
    }
  }

  onGroupClick(group) {
    const key = groupKey(group);
    this.state.selectedGroupKey = key;
    writeMobileState(this.actionId, { groupKey: key, scrollTop: 0 });
  }

  onBackClick() {
    clearMobileState(this.actionId);
    this.state.selectedGroupKey = false;
  }

  // ------------------------------------------------------------------------
  // Getters, can be used as variables from xml-file, i.e get groupName() {...} will be available as groupName in xml
  // ------------------------------------------------------------------------

  _getEmptyGroupLabel(fieldName) {
    return _t("None");
  }

  get showNoContentHelper() {
    return !this.props.list.model.hasData();
  }

  get selectedGroup() {
    if (!this.state.selectedGroupKey || !this.props.list.isGrouped) {
      return false;
    }
    return (
      this.props.list.groups.find(
        (group) => groupKey(group) === this.state.selectedGroupKey
      ) || false
    );
  }

  get groupName() {
    const { groupByField, displayName } = this.selectedGroup;
    let name = displayName;
    if (groupByField.type === "boolean") {
      name = name ? _t("Yes") : _t("No");
    } else if (!name) {
      if (
        isRelational(groupByField) ||
        groupByField.type === "date" ||
        groupByField.type === "datetime" ||
        isNull(name)
      ) {
        name = this._getEmptyGroupLabel(groupByField.name);
      }
    }
    return name;
  }
}
MobileRenderer.template = "onecore_ui.MobileRenderer";
MobileRenderer.components = {
  View,
  Field,
  Record,
  ViewScaleSelector,
  MobileGroup,
  MobileRecord,
  ActionHelper,
};
