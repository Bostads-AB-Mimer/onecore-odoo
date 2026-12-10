"""Start page (res.users.action_id) for kvartersvärdar and distriktschefer.

A kvartersvärd, a distriktschef and a biträdande distriktschef land on
"Översikt". Kvartersvärdar are matched on
maintenance.kvv.area.responsible_keycloak_id, chefs and deputies on
maintenance.cost.center.lead_keycloak_id / deputy_keycloak_id, always against
the user's stored oauth_uid.

Only users without a start page get one, and a start page is never cleared
when the role ends: an admin changes it by hand. Applied at every Keycloak
login (res.users._after_keycloak_signin) and nightly after the area and
cost-center syncs (_cron_sync_kvv_areas).
"""

import logging

_logger = logging.getLogger(__name__)

OVERVIEW_ACTION = "onecore_maintenance_extension.action_area_overview"


class HomeActionService:
    def __init__(self, env):
        self.env = env

    # ------------------------------------------------------------------
    # Who leads what
    # ------------------------------------------------------------------
    def _kvv_keycloak_ids(self):
        areas = self.env["maintenance.kvv.area"].sudo().search(
            [("responsible_keycloak_id", "!=", False)]
        )
        return {area.responsible_keycloak_id for area in areas} - {False, ""}

    def _chef_keycloak_ids(self):
        cost_centers = self.env["maintenance.cost.center"].sudo().search(
            [
                "|",
                ("lead_keycloak_id", "!=", False),
                ("deputy_keycloak_id", "!=", False),
            ]
        )
        ids = set()
        for cost_center in cost_centers:
            ids.add(cost_center.lead_keycloak_id)
            ids.add(cost_center.deputy_keycloak_id)
        return ids - {False, ""}

    def area_lead_keycloak_ids(self):
        """Keycloak ids of every kvartersvärd, distriktschef and biträdande."""
        return self._kvv_keycloak_ids() | self._chef_keycloak_ids()

    def _actions(self):
        return self.env.ref(OVERVIEW_ACTION, raise_if_not_found=False)

    @staticmethod
    def _pick(keycloak_id, kvv_ids, chef_ids, overview):
        if keycloak_id and (keycloak_id in kvv_ids or keycloak_id in chef_ids):
            return overview or None
        return None

    # ------------------------------------------------------------------
    # Applying
    # ------------------------------------------------------------------
    def _qualifies(self, user, contractor_group):
        return (
            user.active
            and user.oauth_uid
            and not user.action_id
            and user._is_internal()
            and not (contractor_group and contractor_group in user.all_group_ids)
        )

    def apply(self, users):
        """Give each qualifying user in ``users`` their start page.

        Qualifying: active, internal, not an external contractor, with a
        Keycloak id and no start page yet. Returns the users changed.
        """
        users = users.sudo()
        if not users:
            return users
        contractor_group = self.env.ref(
            "onecore_maintenance_extension.group_external_contractor",
            raise_if_not_found=False,
        )
        candidates = users.filtered(lambda u: self._qualifies(u, contractor_group))
        if not candidates:
            return users.browse()
        overview = self._actions()
        kvv_ids = self._kvv_keycloak_ids()
        chef_ids = self._chef_keycloak_ids()
        changed = candidates.filtered(
            lambda u: self._pick(u.oauth_uid, kvv_ids, chef_ids, overview)
        )
        if changed:
            changed.write({"action_id": overview.id})
            _logger.info(
                "Start page set for %s users: %s",
                len(changed),
                ", ".join(changed.mapped("login")),
            )
        return changed

    def apply_all(self):
        """Give every kvartersvärd and distriktschef without a start page
        theirs. Returns the users changed."""
        keycloak_ids = self.area_lead_keycloak_ids()
        if not keycloak_ids:
            return self.env["res.users"].sudo().browse()
        users = self.env["res.users"].sudo().search(
            [("oauth_uid", "in", sorted(keycloak_ids)), ("action_id", "=", False)]
        )
        return self.apply(users)
