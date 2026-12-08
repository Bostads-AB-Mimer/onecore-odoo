/** @odoo-module **/

import { registry } from "@web/core/registry";
import { standardFieldProps } from "@web/views/fields/standard_field_props";
import { Component } from "@odoo/owl";

import { linkFields } from "./component_link_fields";

/**
 * "Komponent (Rum): note" for every selected component, under the ärende's
 * description, so whoever opens the ärende sees them first, with its outcome
 * on a second line. Read-only: the
 * components and their notes are edited in the room grid ("Rum och
 * komponenter").
 */
export class ComponentNotes extends Component {
    static template = "onecore_maintenance_extension.ComponentNotes";
    static props = { ...standardFieldProps };

    get links() {
        // Same order as the grid: room, then component
        return [...this.props.record.data[this.props.name].records].sort(
            (a, b) =>
                a.data.space_sequence - b.data.space_sequence ||
                a.data.component_name.localeCompare(b.data.component_name, "sv")
        );
    }
}

registry.category("fields").add("component_notes", {
    component: ComponentNotes,
    supportedTypes: ["one2many"],
    relatedFields: () => [
        ...linkFields(),
        { name: "outcome_line", type: "char", readonly: true },
    ],
});
