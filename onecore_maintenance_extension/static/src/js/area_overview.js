/** @odoo-module **/

import { Component, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { user } from "@web/core/user";
import { useService } from "@web/core/utils/hooks";
import { Layout } from "@web/search/layout";
import { standardActionServiceProps } from "@web/webclient/actions/action_service";

const LABELS = {
    waiting: "Väntar på handläggning",
    active: "Aktiva",
    performed: "Utförda",
    new_info: "Ny kundinfo",
    overdue: "Förfallna",
};

const LABEL_CLASSES = {
    new_info: "mimer-badge mimer-badge-green mb-0 py-0",
    overdue: "text-danger",
};

// The numbers of each kind of box, in display order, with the method that
// opens the list behind the number.
const DISTRICT_NUMBERS = [
    { bucket: "waiting", method: "action_open_queue_requests" },
    { bucket: "active", method: "action_open_district_requests" },
    { bucket: "new_info", method: "action_open_district_requests" },
    { bucket: "overdue", method: "action_open_district_requests" },
];
const AREA_NUMBERS = [
    { bucket: "active", method: "action_open_steward_requests" },
    { bucket: "performed", method: "action_open_steward_requests" },
    { bucket: "new_info", method: "action_open_steward_requests" },
    { bucket: "overdue", method: "action_open_steward_requests" },
];

/**
 * The overview page: a box per district of the user and one per
 * kvartersvärdsområde in it (maintenance.kvv.area.get_overview). Every number
 * above zero opens the list of the requests it counts.
 */
export class AreaOverview extends Component {
    static template = "onecore_maintenance_extension.AreaOverview";
    static props = { ...standardActionServiceProps };
    static components = { Layout };
    static path = "oversikt";
    static displayName = "Översikt";

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.display = { controlPanel: {} };
        this.labels = LABELS;
        this.labelClasses = LABEL_CLASSES;
        this.state = useState({ status: "loading", districts: [] });
        // Not awaited, so the first render shows the loading placeholders.
        this.load();
    }

    async load() {
        this.state.status = "loading";
        try {
            this.state.districts = await this.orm.call(
                "maintenance.kvv.area",
                "get_overview",
                []
            );
            this.state.status = "ready";
        } catch {
            this.state.status = "error";
        }
    }

    districtNumbers(district) {
        return DISTRICT_NUMBERS.map((number) => ({
            ...number,
            count: district.counts[number.bucket],
        })).filter((number) => number.count);
    }

    areaNumbers(area) {
        return AREA_NUMBERS.map((number) => ({
            ...number,
            count: area.counts[number.bucket],
        })).filter((number) => number.count);
    }

    areaHeading(area) {
        return [area.code, area.name].filter(Boolean).join(" ");
    }

    openNumber(resModel, resId, method, bucket) {
        return this.action.doActionButton({
            type: "object",
            resModel,
            resId,
            name: method,
            // A button call replaces the request context, so the user's
            // language and companies go along.
            context: { ...user.context, request_bucket: bucket },
        });
    }
}

registry.category("actions").add("onecore_maintenance_extension.area_overview", AreaOverview);
