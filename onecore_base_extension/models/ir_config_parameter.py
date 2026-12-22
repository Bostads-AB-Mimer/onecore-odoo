import re

from odoo import api, fields, models
from odoo.exceptions import UserError

MASK = "\u2022" * 8
VISIBLE_CHARS = 3
# Shorter values are masked completely: three characters would be too much of them
MIN_LENGTH_FOR_HINT = 12

SECRET_KEY_PATTERN = re.compile(
    r"passw|pwd|secret|token|credential|(private|api|access|server|local)[_.-]?key",
    re.IGNORECASE,
)
# Keys the pattern catches although their value is no secret
NOT_SECRET_KEYS = {
    "auth_signup.reset_password",
    "auth_signup.reset_password.validity.hours",
    "auth_password_policy.minlength",
    "password.hashing.rounds",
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


def check_not_masked(value):
    """Refuse to store (part of) the mask as if it were the secret itself."""
    if "\u2022" in str(value or ""):
        raise UserError("Skriv in hela det nya värdet, inte en del av det maskerade.")


class IrConfigParameter(models.Model):
    _inherit = "ir.config_parameter"

    display_value = fields.Text(
        string="Värde",
        compute="_compute_display_value",
        inverse="_inverse_display_value",
    )

    def _is_secret(self):
        # Not a field: a caller can put any value in a computed field's cache.
        # _origin: an unsaved rename in the form must not unmask the value.
        # sudo: reading key prefetches value, whose access check calls this again.
        self.ensure_one()
        param = self.sudo()
        return is_secret_key(param.key) or is_secret_key(param._origin.key)

    # Does not depend on key: that would reset a typed value in the form when the
    # key is edited after it. write() handles a saved change of key.
    @api.depends("value")
    def _compute_display_value(self):
        for param in self:
            value = param.sudo().value
            param.display_value = mask_value(value) if param._is_secret() else value

    def _inverse_display_value(self):
        for param in self:
            param.write(param._unmask_vals({"display_value": param.display_value}))

    def _unmask_vals(self, vals):
        """Turn an edited display_value into value; an unchanged mask is no edit."""
        vals = dict(vals)
        if "display_value" not in vals:
            return vals
        new = vals.pop("display_value")
        if any(p._is_secret() and new == mask_value(p.sudo().value) for p in self):
            return vals
        vals["value"] = new
        return vals

    @api.model
    def _has_field_access(self, field, operation):
        # Only secret records are closed, so other modules' hooks that read
        # .value of their own parameters keep working. Without records (search,
        # group by) there is no key to look at, so that is closed too.
        if field.name == "value" and operation == "read" and not self.env.su:
            if not self or any(p._is_secret() for p in self):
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
        if is_secret_key(key):
            check_not_masked(value)
        old = super(IrConfigParameter, self.sudo()).set_param(key, value)
        return old if self.env.su or not is_secret_key(key) else mask_value(old)

    def web_save(self, vals, specification, next_id=None):
        # Hand value, not display_value, to write(): other modules look for it
        return super().web_save(self._unmask_vals(vals), specification, next_id=next_id)

    @api.model_create_multi
    def create(self, vals_list):
        vals_list = [self.browse()._unmask_vals(vals) for vals in vals_list]
        for vals in vals_list:
            if is_secret_key(vals.get("key")):
                check_not_masked(vals.get("value"))
        return super().create(vals_list)

    def write(self, vals):
        has_secret = any(p._is_secret() for p in self)
        if has_secret and not self.env.su and "key" in vals:
            if any(p.key != vals["key"] for p in self):
                raise UserError("Nyckeln på en hemlig systemparameter kan inte ändras.")
        if has_secret or is_secret_key(vals.get("key")):
            check_not_masked(vals.get("value"))
        result = super().write(vals)
        if "key" in vals:
            self.invalidate_recordset(["display_value"])
        return result
