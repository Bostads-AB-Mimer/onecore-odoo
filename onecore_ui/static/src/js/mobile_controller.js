/** @odoo-module **/
import { Component, useState, onMounted, onWillStart, useRef } from "@odoo/owl";
import { Layout } from "@web/search/layout";
import { useModelWithSampleData } from "@web/model/model";
import { CogMenu } from "@web/search/cog_menu/cog_menu";
import { SearchBar } from "@web/search/search_bar/search_bar";
import { Dropdown } from "@web/core/dropdown/dropdown";
import { DropdownItem } from "@web/core/dropdown/dropdown_item";
import { extractFieldsFromArchInfo } from "@web/model/relational_model/utils";
import { session } from "@web/session";
import { useBus, useService } from "@web/core/utils/hooks";
import { useSearchBarToggler } from "@web/search/search_bar/search_bar_toggler";
import { scrollSymbol, useSetupAction } from "@web/search/action_hook";
import { rpc } from "@web/core/network/rpc";
import { MobileRenderer } from "./mobile_renderer";
import { standardViewProps } from "@web/views/standard_view_props";
import { readMobileState, writeMobileState } from "./mobile_view_state";

export class MobileController extends Component {
  static components = {
    Layout,
    MobileRenderer,
    Dropdown,
    DropdownItem,
    CogMenu,
    SearchBar,
  };
  setup() {
    this.viewService = useService("view");
    this.dataSearch = [];
    this.isExternalContractor;
    this.ui = useService("ui");
    useBus(this.ui.bus, "resize", this.render);
    this.archInfo = this.props.archInfo;
    const fields = this.props.fields;
    this.rootRef = useRef("root");
    this.model = useState(
      useModelWithSampleData(this.props.Model, this.modelParams)
    );
    this.searchBarToggler = useSearchBarToggler();

    useSetupAction({
      rootRef: this.rootRef,
      beforeLeave: async () => {
        return this.model.root.leaveEditMode();
      },
      beforeUnload: async (ev) => {
        const editedRecord = this.model.root.editedRecord;
        if (editedRecord) {
          const isValid = await editedRecord.urgentSave();
          if (!isValid) {
            ev.preventDefault();
            ev.returnValue = "Unsaved changes";
          }
        }
      },
      getOrderBy: () => {
        return this.model.root.orderBy;
      },
      getLocalState: () => {
        writeMobileState(this.env.config.actionId, {
          scrollTop: this.rootRef.el?.scrollTop || 0,
        });
        return {};
      },
    });
    onMounted(() => {
      const el = this.rootRef.el;
      if (el && this.env.isSmall && !this.props.state?.[scrollSymbol]) {
        el.scrollTop = readMobileState(this.env.config.actionId).scrollTop;
      }
    });
    onWillStart(async () => {
      const isExternalContractor = await rpc("/web/dataset/call_kw", {
        model: "maintenance.request",
        method: "is_user_external_contractor",
        args: [],
        kwargs: {},
      });
      this.isExternalContractor = isExternalContractor;
    });
  }

  get modelParams() {
    const { defaultGroupBy } = this.archInfo;
    const { activeFields, fields } = extractFieldsFromArchInfo(
      this.archInfo,
      this.props.fields
    );
    const groupByInfo = {};
    for (const fieldName in this.archInfo.groupBy.fields) {
      const fieldNodes = this.archInfo.groupBy.fields[fieldName].fieldNodes;
      const fields = this.archInfo.groupBy.fields[fieldName].fields;
      groupByInfo[fieldName] = extractFieldsFromArchInfo(
        { fieldNodes },
        fields
      );
    }
    const modelConfig = this.props.state?.modelState?.config || {
      resModel: this.props.resModel,
      fields,
      activeFields,
      openGroupsByDefault: true,
    };
    return {
      config: modelConfig,
      state: this.props.state?.modelState,
      groupByInfo,
      limit: null,
      countLimit: this.archInfo.countLimit,
      defaultOrderBy: this.archInfo.defaultOrder,
      defaultGroupBy: this.props.searchMenuTypes.includes("groupBy")
        ? defaultGroupBy
        : false,
      groupsLimit: this.archInfo.groupsLimit,
      multiEdit: this.archInfo.multiEdit,
      activeIdsLimit: session.active_ids_limit,
    };
  }
  async createRecord() {
    await this.props.createRecord();
  }

  get canCreate() {
    const { create, createGroup } = this.archInfo.activeActions;
    const list = this.model.root;
    if (this.isExternalContractor) return false;
    if (!create) {
      return false;
    }
    if (list.isGrouped) {
      if (list.groupByField.type !== "many2one") {
        return true;
      }
      return list.groups.length || !createGroup;
    }
    return true;
  }

  async openRecord(record, mode) {
    const activeIds = this.model.root.records.map(
      (datapoint) => datapoint.resId
    );
    this.props.selectRecord(record.resId, { activeIds, mode });
  }
}
MobileController.template = "onecore_ui.MobileView";
MobileController.props = {
  ...standardViewProps,
  defaultGroupBy: {
    validate: (dgb) => !dgb || typeof dgb === "string",
    optional: true,
  },
  showButtons: { type: Boolean, optional: true },
  Model: Function,
  Renderer: Function,
  archInfo: Object,
};

MobileController.defaultProps = {
  createRecord: () => {},
  showButtons: true,
};
