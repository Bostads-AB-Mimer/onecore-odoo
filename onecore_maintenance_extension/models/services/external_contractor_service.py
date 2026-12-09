"""External contractor specific business logic."""

from collections import defaultdict

from markupsafe import Markup
from odoo import _, exceptions

EXTERNAL_CONTRACTOR_GROUP = "onecore_maintenance_extension.group_external_contractor"
UNFOLLOW_OUTSIDE_TEAM_KEY = "onecore.unfollow_outside_team"
UNFOLLOW_NOTE_PREFIX = (
    "Slutade följa ärendet när det flyttades till en annan resursgrupp: "
)


class ExternalContractorService:
    """Service handling all external contractor-specific business logic."""

    def __init__(self, env):
        self.env = env
        self.user = env.user

    def is_external_contractor(self):
        """Check if current user is an external contractor."""
        return self.user.has_group(EXTERNAL_CONTRACTOR_GROUP)

    def schedule_unfollow_outside_team(self, requests):
        """Run unfollow_outside_team on ``requests`` at commit (precommit),
        once per transaction for every request scheduled in it."""
        if not requests:
            return
        precommit = self.env.cr.precommit
        if UNFOLLOW_OUTSIDE_TEAM_KEY not in precommit.data:
            env = self.env

            def unfollow():
                ids = precommit.data.pop(UNFOLLOW_OUTSIDE_TEAM_KEY, set())
                pending = env["maintenance.request"].sudo().browse(ids).exists()
                ExternalContractorService(env).unfollow_outside_team(pending)

            precommit.add(unfollow)
        precommit.data.setdefault(UNFOLLOW_OUTSIDE_TEAM_KEY, set()).update(
            requests.ids
        )

    def contractor_teams(self, teams):
        """The part of ``teams`` with at least one active member in the
        external contractor group, the superuser left out. sudo: members
        and their groups are not readable to everyone; the member relation
        hides archived users."""
        teams = teams.sudo()
        members = teams.member_ids
        if not members:
            return self.env["maintenance.team"]
        contractors = (
            self.env["res.users"]
            .sudo()
            .search(
                [
                    ("id", "in", members.ids),
                    ("all_group_ids", "in", self.env.ref(EXTERNAL_CONTRACTOR_GROUP).id),
                ]
            )
            .filtered(lambda user: not user._is_superuser())
        )
        if not contractors:
            return self.env["maintenance.team"]
        return teams.filtered(
            lambda team: team.member_ids & contractors
        ).with_env(self.env)

    def unfollow_outside_team(self, requests):
        """Unsubscribe the external contractors following ``requests`` who are
        not members of the request's resource group, nor its Resurs
        (user_id) or Beställare (owner_user_id), and log a silent note on
        each request naming them. Other followers stay."""
        requests = requests.sudo()
        if not requests:
            return
        # Through the follower rows: message_partner_ids hides archived
        # partners.
        partners = requests.message_follower_ids.partner_id
        if not partners:
            return
        contractors = (
            self.env["res.users"]
            .sudo()
            .with_context(active_test=False)
            .search(
                [
                    ("partner_id", "in", partners.ids),
                    ("all_group_ids", "in", self.env.ref(EXTERNAL_CONTRACTOR_GROUP).id),
                ]
            )
            .filtered(lambda user: not user._is_superuser())
        )
        if not contractors:
            return

        request_ids_by_partners = defaultdict(list)
        bodies = {}
        for request in requests:
            keep = (
                request.maintenance_team_id.member_ids
                | request.user_id
                | request.owner_user_id
            )
            following = request.message_follower_ids.partner_id
            leaving = contractors.filtered(
                lambda user: user.partner_id in following
                and user not in keep
            )
            if not leaving:
                continue
            partner_ids = frozenset(leaving.partner_id.ids)
            request_ids_by_partners[partner_ids].append(request.id)
            names = ", ".join(sorted(leaving.partner_id.mapped("name")))
            bodies[request.id] = Markup("<p>%s</p>") % (UNFOLLOW_NOTE_PREFIX + names)

        for partner_ids, request_ids in request_ids_by_partners.items():
            requests.browse(request_ids).message_unsubscribe(
                partner_ids=list(partner_ids)
            )
        if bodies:
            requests.browse(list(bodies))._message_log_batch(bodies=bodies)

    def validate_stage_transition(self, record, new_stage_id):
        """Validate if external contractor can transition to new stage."""
        if not self.is_external_contractor():
            return  # Not applicable
        
        # Cannot move FROM these stages
        if record.stage_id.name in ("Utförd", "Avslutad", "Återsänd"):
            raise exceptions.UserError(
                f"Du har inte behörighet att flytta detta ärende från {record.stage_id.name}"
            )

        # Cannot move TO restricted stages
        restricted_stages = self.env["maintenance.stage"].search(
            [("name", "=", "Avslutad")]
        )
        if new_stage_id in restricted_stages.ids:
            raise exceptions.UserError(
                "Du har inte behörighet att flytta detta ärende till Avslutad"
            )
    
    def get_restricted_status(self, record):
        """Check if record is in a restricted state for external contractors."""
        if not self.is_external_contractor():
            return False
            
        restricted_stage_ids = self.env["maintenance.stage"].search(
            [("name", "in", ["Utförd", "Avslutad", "Återsänd"])]
        )
        return record.stage_id in restricted_stage_ids
    
    def can_access_record(self, record):
        """Check if external contractor can access this record."""
        if not self.is_external_contractor():
            return True  # Not applicable
            
        # Add any external contractor specific access rules here
        return True
    
    def get_allowed_actions(self, record):
        """Get list of actions allowed for external contractors on this record."""
        if not self.is_external_contractor():
            return None  # Not applicable
        
        actions = []
        if not self.get_restricted_status(record):
            actions.extend(['edit', 'comment', 'attach_files'])
        else:
            actions.extend(['view', 'comment'])  # Limited actions for restricted records
            
        return actions