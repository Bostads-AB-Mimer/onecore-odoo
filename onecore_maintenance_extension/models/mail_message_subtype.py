from odoo import api, models, tools

from .constants import INTERNAL_SUBTYPE_DEFAULT_MODELS


class OneCoreMailMessageSubtype(models.Model):
    """Followers of the models in INTERNAL_SUBTYPE_DEFAULT_MODELS follow the
    internal subtypes (notes, activities) whatever `default` says on them.

    The results of super() are cached, so they are copied, never changed.
    """

    _inherit = "mail.message.subtype"

    @api.model
    @tools.ormcache("model_name")
    def _onecore_internal_subtype_ids(self, model_name):
        subtypes = self.sudo().search(
            [("internal", "=", True), ("res_model", "in", (False, model_name))]
        )
        return tuple(subtypes.ids)

    def _default_subtypes(self, model_name):
        subtype_ids, internal_ids, external_ids = super()._default_subtypes(model_name)
        if model_name in INTERNAL_SUBTYPE_DEFAULT_MODELS:
            added = [
                subtype_id
                for subtype_id in self._onecore_internal_subtype_ids(model_name)
                if subtype_id not in subtype_ids
            ]
            subtype_ids = subtype_ids + added
            internal_ids = internal_ids + added
        return subtype_ids, internal_ids, external_ids

    def _get_auto_subscription_subtypes(self, model_name):
        child_ids, def_ids, all_int_ids, parent, relation = (
            super()._get_auto_subscription_subtypes(model_name)
        )
        if model_name in INTERNAL_SUBTYPE_DEFAULT_MODELS:
            def_ids = def_ids + [
                subtype_id
                for subtype_id in self._onecore_internal_subtype_ids(model_name)
                if subtype_id not in def_ids
            ]
        return child_ids, def_ids, all_int_ids, parent, relation
