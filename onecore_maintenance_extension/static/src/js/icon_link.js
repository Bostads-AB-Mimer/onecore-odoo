/** @odoo-module */
import { registry } from "@web/core/registry";
import { standardFieldProps } from "@web/views/fields/standard_field_props";
import { Component } from "@odoo/owl";

/**
 * A Char field holding a URL, shown as an icon link that opens in a new tab:
 *
 *      <field name="google_maps_url" widget="mimer_icon_link"
 *             options="{'icon': 'fa fa-map-marker', 'title': 'Öppna i Google Maps'}"/>
 *
 * Use 'img' with an image path instead of 'icon' for a picture. A real <a>
 * rather than an object button: it needs no server call, so the form isn't
 * saved or left, and the browser offers "open in new window" on it.
 */
export class IconLink extends Component {
  static template = "onecore_maintenance_extension.IconLink";
  static props = {
    ...standardFieldProps,
    icon: { type: String, optional: true },
    img: { type: String, optional: true },
    title: { type: String, optional: true },
  };

  get href() {
    return this.props.record.data[this.props.name] || "";
  }
}

registry.category("fields").add("mimer_icon_link", {
  component: IconLink,
  supportedTypes: ["char"],
  extractProps: ({ options }) => ({
    icon: options.icon,
    img: options.img,
    title: options.title,
  }),
});
