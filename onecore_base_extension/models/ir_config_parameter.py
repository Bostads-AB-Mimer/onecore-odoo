import re

from odoo import api, fields, models
from odoo.exceptions import UserError

MASK = "\u2022" * 8
VISIBLE_CHARS = 3
# Shorter values are masked completely: three characters would be too much of them
MIN_LENGTH_FOR_HINT = 12

SECRET_KEY_PATTERN = re.compile(
    r"passw|secret|token|credential|private_key|api_key|access_key|server_key|local_key",
    re.IGNORECASE,
)
# Keys the pattern catches although their value is no secret
NOT_SECRET_KEYS = {
    "auth_signup.reset_password",
    "auth_signup.reset_password.validity.hours",
    "auth_password_policy.minlength",
    "portal.allow_api_keys",
    "base.enable_programmatic_api_keys",
    "base.programmatic_api_keys_limit",
    "mail.chat_from_token",
    "microsoft_account.token_endpoint",
}


def is_secret_key(key):
    return (
        bool(key)
        and key not in NOT_SECRET_KEYS
        and bool(SECRET_KEY_PATTERN.search(key))
    )


def mask_value(value):
    if not value:
        return value
    if len(value) < MIN_LENGTH_FOR_HINT:
        return MASK
    return MASK + value[-VISIBLE_CHARS:]


class IrConfigParameter(models.Model):
    _inherit = "ir.config_parameter"

    is_secret = fields.Boolean(string="Hemlig", compute="_compute_is_secret")
    display_value = fields.Text(
        string="Värde",
        compute="_compute_display_value",
        inverse="_inverse_display_value",
    )

    @api.depends("key")
    def _compute_is_secret(self):
        for param in self:
            # _origin: an unsaved rename in the form must not unmask the value
            param.is_secret = is_secret_key(param.key) or is_secret_key(
                param._origin.key
            )

    @api.depends("value", "is_secret")
    def _compute_display_value(self):
        for param in self:
            value = param.sudo().value
            param.display_value = mask_value(value) if param.is_secret else value

    def _inverse_display_value(self):
        for param in self:
            param.write(param._unmask_vals({"display_value": param.display_value}))

    def _unmask_vals(self, vals):
        """Turn an edited display_value into value; an unchanged mask is no edit."""
        vals = dict(vals)
        if "display_value" not in vals:
            return vals
        new = vals.pop("display_value")
        if any(p.is_secret and new == mask_value(p.sudo().value) for p in self):
            return vals
        vals["value"] = new
        return vals

    @api.model
    def _has_field_access(self, field, operation):
        # Only secret records are closed, so other modules' hooks that read
        # .value of their own parameters keep working. Without records (search,
        # group by) there is no key to look at, so that is closed too.
        if field.name == "value" and operation == "read" and not self.env.su:
            if not self or any(p.is_secret for p in self):
                return False
        return super()._has_field_access(field, operation)

    @api.model
    @api.private
    def get_param(self, key, default=False):
        return super().get_param(key, default)

    @api.model
    def set_param(self, key, value):
        # Compares with (and returns) the stored value, which needs sudo now
        self.browse().check_access("write")
        old = super(IrConfigParameter, self.sudo()).set_param(key, value)
        return old if self.env.su or not is_secret_key(key) else mask_value(old)

    def web_save(self, vals, specification, next_id=None):
        # Hand value, not display_value, to write(): other modules look for it
        return super().web_save(self._unmask_vals(vals), specification, next_id=next_id)

    @api.model_create_multi
    def create(self, vals_list):
        return super().create([self.browse()._unmask_vals(vals) for vals in vals_list])

    def write(self, vals):
        if not self.env.su and any(p.is_secret for p in self):
            if "key" in vals and any(p.key != vals["key"] for p in self):
                raise UserError("Nyckeln på en hemlig systemparameter kan inte ändras.")
            if "\u2022" in (vals.get("value") or ""):
                raise UserError(
                    "Skriv in hela det nya värdet, inte en del av det maskerade."
                )
        return super().write(vals)
