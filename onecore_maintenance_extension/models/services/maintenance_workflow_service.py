"""Service for managing maintenance request workflow, stages and field changes."""

import logging

from datetime import datetime

from odoo import _, exceptions, fields
from markupsafe import Markup

from ..constants import MIMER_NU_ORIGIN
from .external_contractor_service import ExternalContractorService

_logger = logging.getLogger(__name__)

# MIM-1916: resolve teams by xml-id, never by their (translatable) name.
KUNDCENTER_TEAM_XML_ID = "onecore_maintenance_extension.7"


class MaintenanceStageManager:
    """Service for managing maintenance request workflow and stage transitions."""

    PRIORITY_EXEMPT_STAGES = ("Väntar på handläggning", "Avslutad", "Återsänd")

    ATERSAND_STAGE_XML_ID = "onecore_maintenance_extension.stage_atersand"
    CLOSED_STAGE_XML_ID = "maintenance.stage_6"
    PERFORMED_STAGE_XML_ID = "maintenance.stage_5"
    WAITING_STAGE_XML_ID = "maintenance.stage_0"
    RESOURCE_ASSIGNED_STAGE_XML_ID = "maintenance.stage_1"

    def __init__(self, env):
        self.env = env

    def handle_stage_change(self, record, new_stage_id, vals=None):
        """Handle all logic when stage changes. Returns dict of field updates."""
        self._validate_priority_set(record, new_stage_id)

        # Handle resource assignment workflow
        # Check the user_id being set in this write, else that every record has one
        without_user = (
            record.browse()
            if vals and vals.get("user_id")
            else record.filtered(lambda r: not r.user_id)
        )
        if without_user:
            self._validate_unassigned_resource(new_stage_id, without_user)

        # Set/clear performed_date/closed_date based on stage transitions
        updates = {}
        new_stage = self.env["maintenance.stage"].browse(new_stage_id)
        if new_stage.name == "Utförd":
            updates["performed_date"] = fields.Datetime.now()
        elif new_stage.name not in ("Utförd", "Avslutad"):
            updates["performed_date"] = False

        if new_stage.name == "Avslutad":
            updates["closed_date"] = fields.Datetime.now()
            # Closed without passing Utförd: the work counts as performed when
            # the request is closed (decided with the business 2026-10-07), so
            # "Utfört datum" covers it. These updates apply to the whole
            # recordset, so only when none of it has a date; write() dates the
            # undated part of a mixed recordset.
            if not any(r.performed_date for r in record):
                updates["performed_date"] = updates["closed_date"]
            # MIM-2036: a tenant's close request cannot outlive the case being
            # closed, whether through "Avsluta ärendet" or a drag to Avslutad.
            # Same write as the stage, so a transition that fails validation
            # leaves the request pending. Applied to the whole recordset: on a
            # record without a pending request the extra stamp is inert.
            if any(r.close_request_pending for r in record):
                updates["close_request_resolved_at"] = updates["closed_date"]
        else:
            updates["closed_date"] = False

        if self.is_atersand_stage(new_stage_id):
            # Keep the original timestamp on a redundant same-stage write
            updates["returned_date"] = record[:1].returned_date or fields.Datetime.now()
        else:
            updates["returned_date"] = False

        return updates

    def handle_resource_assignment(self, record, new_user_id, validate=True):
        """Handle workflow when user is assigned/unassigned.

        Pass validate=False from an onchange: a record that is still being
        built in the form must never raise, because the user cannot act on
        the error — the form has not rendered yet, so the Prioritet field
        they are told to fill in is not on screen. There the auto-transition
        is skipped instead, leaving the request in "Väntar på handläggning".
        write() keeps validating, so MIM-1873 still blocks the save.
        """
        if new_user_id and record.stage_id.name == "Väntar på handläggning":
            # Auto-transition to "Resurs tilldelad" when user is assigned
            resource_allocated_stage = self._get_stage_by_name("Resurs tilldelad")
            if resource_allocated_stage:
                if validate:
                    self._validate_priority_set(record, resource_allocated_stage.id)
                elif self._priority_missing(record, resource_allocated_stage.id):
                    return {}
                return {"stage_id": resource_allocated_stage.id}

        elif new_user_id is False and record.stage_id.name not in (
            "Avslutad",
            "Återsänd",
        ):
            # Auto-transition back to "Väntar på handläggning" when user is unassigned
            initial_stage = self._get_stage_by_name("Väntar på handläggning")
            if initial_stage:
                return {"stage_id": initial_stage.id}

        return {}

    @staticmethod
    def _request_codes(records):
        """The work-order codes of records, as "od-1, od-2"."""
        return ", ".join(f"od-{record.id}" for record in records)

    def _validate_unassigned_resource(self, new_stage_id, requests):
        """Validate stage change of requests that have no resource assigned."""
        allowed_stages = self.env["maintenance.stage"].search(
            [("name", "in", ["Väntar på handläggning", "Avslutad", "Återsänd"])]
        )
        if new_stage_id not in allowed_stages.ids:
            raise exceptions.UserError(
                _("Ingen resurs är tilldelad på %s. Vänligen välj en resurs.")
                % self._request_codes(requests)
            )

    def _priority_missing(self, record, new_stage_id):
        """Whether the target stage needs a priority the record does not have."""
        new_stage = self.env["maintenance.stage"].browse(new_stage_id)
        if new_stage.name in self.PRIORITY_EXEMPT_STAGES:
            return False
        return not record or not all(record.mapped("priority_expanded"))

    def _validate_priority_set(self, record, new_stage_id):
        """Validate priority_expanded is set before moving to a handling stage."""
        if self._priority_missing(record, new_stage_id):
            new_stage = self.env["maintenance.stage"].browse(new_stage_id)
            missing = record.filtered(
                lambda r: self._priority_missing(r, new_stage_id)
            )
            raise exceptions.UserError(
                _("Prioritet måste anges på %(requests)s innan ärendet flyttas till '%(stage)s'.")
                % {
                    "requests": self._request_codes(missing or record),
                    "stage": new_stage.name,
                }
            )

    def handle_priority_removed(self, record):
        """Send an unsaved ärende whose stage needs the priority it just lost
        back to "Väntar på handläggning". Returns dict of field updates."""
        if record.stage_id and self._priority_missing(record, record.stage_id.id):
            initial_stage = self._get_stage_by_name("Väntar på handläggning")
            if initial_stage:
                return {"stage_id": initial_stage.id}
        return {}

    def handle_initial_user_assignment(self, request):
        """Handle stage transition when user is assigned during request creation."""
        if request.user_id and request.stage_id.name == "Väntar på handläggning":
            resource_allocated_stage = self._get_stage_by_name("Resurs tilldelad")
            if resource_allocated_stage:
                request.stage_id = resource_allocated_stage.id

    def _get_stage_by_name(self, stage_name):
        """Get stage record by name."""
        return self.env["maintenance.stage"].search(
            [("name", "=", stage_name)], limit=1
        )

    def _get_atersand_stage(self):
        """Resolve the "Återsänd" stage by xml-id (name is translatable).

        Memoized per manager instance: an xml-id miss is not ormcached by
        env.ref, so without this every call would re-query ir.model.data
        plus the name fallback."""
        if not hasattr(self, "_atersand_stage"):
            stage = self.env.ref(self.ATERSAND_STAGE_XML_ID, raise_if_not_found=False)
            self._atersand_stage = stage or self._get_stage_by_name("Återsänd")
        return self._atersand_stage

    def _stage_by_xml_id(self, xml_id):
        """The stage behind xml_id, or an empty recordset when it is missing.
        Memoized per manager instance."""
        if not hasattr(self, "_stages_by_xml_id"):
            self._stages_by_xml_id = {}
        if xml_id not in self._stages_by_xml_id:
            self._stages_by_xml_id[xml_id] = (
                self.env.ref(xml_id, raise_if_not_found=False)
                or self.env["maintenance.stage"]
            )
        return self._stages_by_xml_id[xml_id]

    def get_closed_stage(self):
        """The "Avslutad" stage by xml-id, or an empty recordset when the
        xml-id is missing."""
        return self._stage_by_xml_id(self.CLOSED_STAGE_XML_ID)

    def get_performed_stage(self):
        """The "Utförd" stage by xml-id, or an empty recordset when the
        xml-id is missing."""
        return self._stage_by_xml_id(self.PERFORMED_STAGE_XML_ID)

    def validate_loan_product_returned(self, records, vals):
        """Refuse a write that moves an ärende with a loan product still out
        into Avslutad."""
        message = self.loan_product_close_error(records, vals)
        if message:
            raise exceptions.UserError(message)

    def loan_product_close_error(self, records, vals):
        """The message ``validate_loan_product_returned`` would refuse the
        write of ``vals`` on ``records`` with, or None when it is allowed."""
        if self.env.su or "stage_id" not in vals:
            return None
        closed_stage = self.get_closed_stage()
        if not closed_stage or vals["stage_id"] != closed_stage.id:
            return None
        refused = sorted(
            record.id
            for record in records
            if record.stage_id != closed_stage
            and (
                vals["has_loan_product"]
                if "has_loan_product" in vals
                else record.has_loan_product
            )
        )
        if not refused:
            return None
        codes = ", ".join(f"od-{record_id}" for record_id in refused)
        if len(refused) == 1:
            return _(
                "%(codes)s har en låneprodukt som inte är återlämnad. Markera "
                "låneprodukten som återlämnad i ärendet innan det avslutas.",
                codes=codes,
            )
        return _(
            "%(codes)s har låneprodukter som inte är återlämnade. Markera "
            "låneprodukten som återlämnad i varje ärende innan de avslutas.",
            codes=codes,
        )

    def is_atersand_stage(self, stage_id):
        """Check whether stage_id is the "Återsänd" stage."""
        atersand = self._get_atersand_stage()
        return bool(atersand) and stage_id == atersand.id

    def forward_returned(self, requests):
        """Move on the requests in "Återsänd" among those a user has just moved
        to another resource group: to "Resurs tilldelad" with a resource and
        the priority that stage needs, otherwise to "Väntar på handläggning".
        Makulerade requests and moves by the superuser or a contractor are
        left alone. A returned request with a resource but no priority is
        refused, like any other write that gives a waiting request a resource
        without one."""
        if (
            self.env.is_superuser()
            or ExternalContractorService(self.env).is_external_contractor()
        ):
            return
        returned = requests.filtered(
            lambda r: self.is_atersand_stage(r.stage_id.id)
            and not r.archive
            and r.maintenance_team_id
        )
        if not returned:
            return

        waiting = self._stage_by_xml_id(self.WAITING_STAGE_XML_ID)
        assigned = self._stage_by_xml_id(self.RESOURCE_ASSIGNED_STAGE_XML_ID)
        to_assigned = returned.filtered("user_id")
        without_priority = (
            to_assigned.filtered(lambda r: self._priority_missing(r, assigned.id))
            if assigned
            else to_assigned.browse()
        )
        if without_priority:
            raise exceptions.UserError(
                _("Sätt prioritet på %s innan det skickas vidare med en resurs.")
                % self._request_codes(without_priority)
            )
        for xml_id, stage, records in (
            (self.RESOURCE_ASSIGNED_STAGE_XML_ID, assigned, to_assigned),
            (self.WAITING_STAGE_XML_ID, waiting, returned - to_assigned),
        ):
            if not records:
                continue
            if not stage:
                _logger.warning(
                    "Stage %s is missing; returned requests %s stay in Återsänd",
                    xml_id,
                    records.ids,
                )
                continue
            records.write({"stage_id": stage.id})

    def kundcenter_team(self):
        """The Kundcenter team, or an empty recordset when missing or archived.

        env.ref is a plain browse and ignores ``active``; the search() is what
        keeps an archived Kundcenter from being a hand-back target, same as
        every other team lookup here (test_team_fallback_skips_archived_kundcenter).
        """
        team = self.env.ref(KUNDCENTER_TEAM_XML_ID, raise_if_not_found=False)
        if not team:
            return self.env["maintenance.team"]
        return self.env["maintenance.team"].sudo().search([("id", "=", team.id)], limit=1)

    def needs_team_priority(
        self, record, team, old_team, had_priority, stage, contractor_teams
    ):
        """Whether ``record`` on ``team`` must have a priority: the team is a
        contractor's resursgrupp (``contractor_teams``, never Kundcenter),
        the ärende is neither makulerat nor in a done ``stage``, and it is
        moving onto the team or had a priority there before."""
        if not team or team not in contractor_teams:
            return False
        if team.id == self._kundcenter_team_id():
            return False
        if record.archive or stage.done:
            return False
        return team != old_team or bool(had_priority)

    def _kundcenter_team_id(self):
        """Id of the Kundcenter team by xml-id, archived or not, or False.
        Memoized per manager instance."""
        if not hasattr(self, "_kundcenter_id"):
            team = self.env.ref(KUNDCENTER_TEAM_XML_ID, raise_if_not_found=False)
            self._kundcenter_id = team.id if team else False
        return self._kundcenter_id

    def validate_team_priority(self, records, vals):
        """Refuse a write that sends an ärende without a priority to a
        contractor's resursgrupp, or clears the priority of one there."""
        message = self.team_priority_error(records, vals)
        if message:
            raise exceptions.UserError(message)

    def team_priority_error(self, records, vals):
        """The message ``validate_team_priority`` would refuse the write of
        ``vals`` on ``records`` with, or None when it is allowed."""
        if self.env.is_superuser():
            return None
        moving = "maintenance_team_id" in vals
        if not moving and "priority_expanded" not in vals:
            return None
        Team = self.env["maintenance.team"]
        new_team = None
        if moving:
            team_value = vals["maintenance_team_id"]
            is_id = isinstance(team_value, int) and not isinstance(team_value, bool)
            new_team = Team.browse(team_value) if is_id and team_value else Team
        new_stage = None
        if "stage_id" in vals:
            stage_value = vals["stage_id"]
            is_id = isinstance(stage_value, int) and not isinstance(stage_value, bool)
            new_stage = self.env["maintenance.stage"].browse(
                stage_value if is_id and stage_value else []
            )
        teams = new_team if new_team is not None else records.maintenance_team_id
        contractor_teams = ExternalContractorService(self.env).contractor_teams(teams)
        if not contractor_teams:
            return None

        refused = []
        for record in records:
            team = new_team if new_team is not None else record.maintenance_team_id
            priority = (
                vals["priority_expanded"]
                if "priority_expanded" in vals
                else record.priority_expanded
            )
            stage = new_stage if new_stage is not None else record.stage_id
            if not priority and self.needs_team_priority(
                record,
                team,
                record.maintenance_team_id,
                bool(record.priority_expanded),
                stage,
                contractor_teams,
            ):
                refused.append(
                    (record.id, team, team != record.maintenance_team_id)
                )
        if not refused:
            return None

        refused.sort(key=lambda item: item[0])
        codes = ", ".join(f"od-{record_id}" for record_id, _team, _moved in refused)
        team_names = ", ".join(
            sorted({team.sudo().name for _id, team, _moved in refused})
        )
        if any(moved for _id, _team, moved in refused):
            if len(refused) == 1:
                message = _(
                    "Sätt prioritet på %(codes)s innan det skickas till %(team)s.",
                    codes=codes,
                    team=team_names,
                )
            else:
                message = _(
                    "Sätt prioritet på %(codes)s innan de skickas till %(team)s.",
                    codes=codes,
                    team=team_names,
                )
        elif len(refused) == 1:
            message = _(
                "Prioriteten på %(codes)s kan inte tas bort medan ärendet "
                "ligger hos %(teams)s.",
                codes=codes,
                teams=team_names,
            )
        else:
            message = _(
                "Prioriteten på %(codes)s kan inte tas bort medan ärendena "
                "ligger hos %(teams)s.",
                codes=codes,
                teams=team_names,
            )
        return message

    def validate_team_priority_on_copy(self, requests, default=None):
        """Refuse to duplicate an ärende onto a contractor's resursgrupp when
        the copy would get no priority, naming the source. The copy is judged
        as create() will see it: not makulerad, in no stage yet, with the
        source's priority or ``default``'s, else its category's default."""
        if self.env.is_superuser():
            return
        default = default or {}
        Team = self.env["maintenance.team"]
        Category = self.env["maintenance.request.category"]

        def override(field, model):
            value = default.get(field)
            if isinstance(value, int) and not isinstance(value, bool):
                return model.browse(value)
            return None

        team_override = override("maintenance_team_id", Team)
        category_override = override("maintenance_request_category_id", Category)
        teams = {
            request.id: team_override
            if team_override is not None
            else request.maintenance_team_id
            for request in requests
        }
        contractor_teams = ExternalContractorService(self.env).contractor_teams(
            Team.union(*teams.values())
        )
        if not contractor_teams:
            return
        new_request = self.env["maintenance.request"]
        no_stage = self.env["maintenance.stage"]
        for request in requests:
            priority = default.get("priority_expanded", request.priority_expanded)
            if not priority and "priority_expanded" not in default:
                category = (
                    category_override
                    if category_override is not None
                    else request.maintenance_request_category_id
                )
                if category:
                    priority = category._default_priority_vals().get(
                        "priority_expanded"
                    )
            team = teams[request.id]
            if not priority and self.needs_team_priority(
                new_request, team, Team, False, no_stage, contractor_teams
            ):
                raise exceptions.UserError(
                    _(
                        "Ärendet od-%(id)s saknar prioritet. Sätt prioritet på "
                        "od-%(id)s innan du duplicerar det till %(team)s.",
                        id=request.id,
                        team=team.sudo().name,
                    )
                )

    def validate_team_priority_on_create(self, records):
        """Refuse creating an ärende without a priority on a contractor's
        resursgrupp."""
        if self.env.is_superuser():
            return
        contractor_teams = ExternalContractorService(self.env).contractor_teams(
            records.maintenance_team_id
        )
        if not contractor_teams:
            return
        no_team = self.env["maintenance.team"]
        refused_teams = {
            record.maintenance_team_id.sudo().name
            for record in records
            if not record.priority_expanded
            and self.needs_team_priority(
                record,
                record.maintenance_team_id,
                no_team,
                False,
                record.stage_id,
                contractor_teams,
            )
        }
        if refused_teams:
            raise exceptions.UserError(
                _(
                    "Sätt prioritet innan ärendet skapas på %(teams)s.",
                    teams=", ".join(sorted(refused_teams)),
                )
            )

    def resolve_orderer_teams(self, users):
        """{user id: team} for the (active) resource group each of ``users``
        counts on: their Huvudgrupp when they are a member of it, else the
        lowest-id group they are a member of. Users in no group are left out.

        sudo and active_test=False on the users: a contractor cannot read
        other users, and an archived user still in a group keeps their
        orders on it. One search whatever the number of users.
        """
        users = users.sudo().with_context(active_test=False)
        if not users:
            return {}
        teams = (
            self.env["maintenance.team"]
            .sudo()
            .with_context(active_test=True)
            .search([("member_ids", "in", users.ids)], order="id")
            .with_context(active_test=False)
        )
        # {user id: [team ids]}, lowest id first.
        own_team_ids = {}
        wanted = set(users.ids)
        for team in teams:
            for user_id in wanted.intersection(team.member_ids.ids):
                own_team_ids.setdefault(user_id, []).append(team.id)
        result = {}
        for user in users:
            own = own_team_ids.get(user.id)
            if not own:
                continue
            primary_id = user.primary_maintenance_team_id.id
            result[user.id] = teams.browse(primary_id if primary_id in own else own[0])
        return result

    def resolve_orderer_team(self, orderer):
        """The resource group ``orderer`` counts on (see resolve_orderer_teams),
        or an empty recordset."""
        if not orderer:
            return self.env["maintenance.team"]
        return self.resolve_orderer_teams(orderer).get(
            orderer.id, self.env["maintenance.team"]
        )

    def resolve_return_team(self, record):
        """Team to hand a returned (Återsänd) request back to (MIM-486).

        The orderer's Huvudgrupp, else their lowest-id resource group by
        membership, falling back to Kundcenter. Deliberately *not* the
        stamped "Beställande avdelning"
        (MIM-1970/2011): a department is an attribute of a person, not a
        queue a request can sit in, so it cannot be a target. An orderer who
        is in no resource group does not work the Odoo queues at all, so a
        hand-back "to their group" would reach nobody — Kundcenter, who
        distribute every request in the organisation, is the right target
        for those.

        Runs after super().write(), so a write that changes owner_user_id and
        the stage together hands the request to the new owner's team.

        Mina sidor requests without an owner go to Kundcenter regardless of
        the integration user's membership: a tenant ordered them, and the
        technical account's team says nothing about that.

        kundcenter_team() resolves by xml-id (MIM-1916) and skips an archived
        team, so the fallback can never hand a request back to a team nobody
        works in. Returns an empty recordset if nothing resolves; the caller
        then leaves the team unchanged."""
        orderer = record.owner_user_id
        if not orderer and record.creation_origin != MIMER_NU_ORIGIN:
            orderer = record.create_uid
        team = self.resolve_orderer_team(orderer) or self.kundcenter_team()
        if not team:
            _logger.warning(
                "MIM-486: Kundcenter team missing or archived; leaving "
                "maintenance_team_id unchanged for request %s",
                record.id,
            )
        return team


class FieldChangeTracker:
    """Service for tracking and formatting field changes in maintenance requests."""

    SKIP_FIELDS = {
        "message_main_attachment_id",
        "message_ids",
        "activity_ids",
        "website_message_ids",
        "__last_update",
        "display_name",
        "has_loan_product",  # Custom logging in write()
        "loan_product_details",  # Custom logging in write()
        "master_key_changed_at",
        # Written on every inbound Mina-sidor message (MIM-1960) — the tenant's
        # own message is already in the chatter; a field-change note on top of
        # it is noise.
        "last_customer_message_at",
        # MIM-2036 close-request stamps. The request and the decline are
        # already in the chatter as messages of their own, and an accept as
        # the stage change.
        "close_requested_at",
        "close_request_resolved_at",
        "close_request_pending",
        "recently_added_tenant",  # technical flag, English label — never log
        # Ny kundinfo mark (CustomerInfoService): the note is logged instead
        "customer_info_marked",
        "priority_from_category_default",  # form-only flag, not stored
        "prefilled_team_id",  # form-only, not stored
        # OneCore management-area snapshot (ManagementAreaService) — written
        # lazily from the button/backfill; not a user change worth a note
        "kvv_area_code",
        "kvv_area_name",
        "cost_center_code",
        "cost_center_name",
        "management_area_lookup_at",
        # Beställande avdelning (OrderingDepartmentService) — stamped by create
        # and the backfill cron. The backfill writes without the
        # creating_records context, so without this every backfilled request
        # gets a chatter note
        "ordering_department",
        "ordering_backfilled_at",
        # MIM-1965: logged in the body of Odoo's own "Status förändrad"
        # tracking message instead (maintenance.request._message_track), so a
        # stage change gives one message showing "Status: gammal → ny"
        "stage_id",
        # Stage ids the browser's loan product question compares with
        "performed_stage_id",
        "closed_stage_id",
        # Cleared when an ärende leaves Återsänd; the status line shows the move
        "returned_date",
        # Location address/estate: stored computes and their form-side
        # related copies, never a user change of their own
        "address",
        "estate",
        "rental_property_address",
        "rental_property_estate",
        # Stamped by message_post from a contractor's flagged note, which is
        # already in the chatter
        "last_supplier_message_at",
        "supplier_message_unread",
        # Computes the form renders, never a change of their own
        "customer_card_url",
        "google_maps_url",
        "place_address",
        # Makulerad and its Mina sidor flag (CancellationService), which logs
        # its own note on cancel and reopen
        "archive",
        "cancel_hid_from_my_pages",
        "can_cancel",
        "priority_required_by_team",
        # Stock's kanban_state ball, not shown anywhere
        "kanban_state",
    }

    def __init__(self, env):
        self.env = env

    def track_field_changes(self, records, vals):
        """Track changes to fields and return formatted change descriptions."""
        filtered_vals = {k: v for k, v in vals.items() if k not in self.SKIP_FIELDS}

        if not filtered_vals:
            return {}

        changes_by_record = {}
        for record in records:
            changes = []
            for field, new_value in filtered_vals.items():
                old_value = record[field]
                field_obj = record._fields[field]

                if self._should_skip_field_change(field_obj, old_value, new_value):
                    continue

                field_label = field_obj.get_description(self.env)["string"]
                change_text = self._format_field_change(
                    field_obj, old_value, new_value, field_label
                )
                if change_text:
                    changes.append(change_text)

            changes_by_record[record.id] = changes

        return changes_by_record

    def post_change_notifications(self, records, changes_by_record):
        """Post change notifications to the records."""
        for record in records:
            if record.id in changes_by_record and changes_by_record[record.id]:
                html_content = (
                    "<div>" + "<br/>".join(changes_by_record[record.id]) + "</div>"
                )
                record.message_post(
                    body=Markup(html_content),
                    message_type="notification",
                    subtype_xmlid="mail.mt_note",
                )

    def format_stage_change(self, record, old_stage):
        """Format a stage change on record as "Status: old → new" (MIM-1965).

        Returns None when the displayed stage name did not change. The label
        is hardcoded: ONECore closes ärenden over RPC without a lang, which
        would otherwise store the untranslated "Stage" in the body."""
        field_obj = record._fields["stage_id"]
        return self._format_many2one_change(
            field_obj, old_stage, record.stage_id.id, "Status"
        )

    def format_orderer_change(self, old_owner, old_department, new_owner, new_department):
        """Format a change of orderer as "Beställare: old → new", each side as
        "Name (Department)", in the layout of the other change lines. Names
        are escaped. Returns None when nothing shown changed."""
        old_display = self._orderer_display(old_owner, old_department)
        new_display = self._orderer_display(new_owner, new_department)
        if old_display == new_display:
            return None
        return Markup(
            "<strong>Beställare:</strong> <span style='color: #999; "
            "text-decoration: line-through;'>%s</span> → %s"
        ) % (old_display, new_display)

    @staticmethod
    def _orderer_display(owner, department):
        name = owner.sudo().name if owner else False
        if name and department:
            return f"{name} ({department})"
        return name or department or "Inte valt"

    def _should_skip_field_change(self, field_obj, old_value, new_value):
        """Check if field change should be skipped."""
        if isinstance(field_obj, fields.Many2one):
            old_id = old_value.id if old_value else False
            new_id = (
                new_value
                if isinstance(new_value, (int, bool))
                else (new_value.id if new_value else False)
            )
            return old_id == new_id
        else:
            return old_value == new_value

    def _format_field_change(self, field_obj, old_value, new_value, field_label):
        """Format a field change for display."""
        if field_obj.name == "description":
            return f"<strong>{field_label}:</strong> Uppdaterad"

        if isinstance(field_obj, fields.Many2one):
            return self._format_many2one_change(
                field_obj, old_value, new_value, field_label
            )
        elif isinstance(field_obj, fields.Selection):
            return self._format_selection_change(
                field_obj, old_value, new_value, field_label
            )
        elif isinstance(field_obj, fields.Boolean):
            return self._format_boolean_change(old_value, new_value, field_label)
        elif isinstance(field_obj, (fields.Date, fields.Datetime)):
            return self._format_date_change(field_obj, old_value, new_value, field_label)
        else:
            return self._format_generic_change(old_value, new_value, field_label)

    def _format_many2one_change(self, field_obj, old_value, new_value, field_label):
        """Format Many2one field change."""
        old_display = old_value.display_name if old_value else "Inte valt"
        if new_value:
            new_record = self.env[field_obj.comodel_name].browse(new_value)
            new_display = (
                new_record.display_name if new_record.exists() else "Inte valt"
            )
        else:
            new_display = "Inte valt"

        return (
            f"<strong>{field_label}:</strong> <span style='color: #999; text-decoration: line-through;'>{old_display}</span> → {new_display}"
            if old_display != new_display
            else None
        )

    def _format_selection_change(self, field_obj, old_value, new_value, field_label):
        """Format Selection field change."""
        selection = field_obj.selection
        if callable(selection):
            selection = selection(self.env)

        old_display = next(
            (label for value, label in selection if value == old_value),
            "Inte satt" if old_value in [False, None, ""] else str(old_value),
        )
        new_display = next(
            (label for value, label in selection if value == new_value),
            "Inte satt" if new_value in [False, None, ""] else str(new_value),
        )

        return f"<strong>{field_label}:</strong> <span style='color: #999; text-decoration: line-through;'>{old_display}</span> → {new_display}"

    def _format_boolean_change(self, old_value, new_value, field_label):
        """Format Boolean field change."""
        old_display = "Ja" if old_value else "Nej"
        new_display = "Ja" if new_value else "Nej"
        return f"<strong>{field_label}:</strong> <span style='color: #999; text-decoration: line-through;'>{old_display}</span> → {new_display}"

    def _format_date_change(self, field_obj, old_value, new_value, field_label):
        """Format Date/Datetime field change as YYYY-MM-DD in the user's timezone."""
        is_datetime = isinstance(field_obj, fields.Datetime)
        old_display = self._format_date_value(old_value, is_datetime)
        new_display = self._format_date_value(new_value, is_datetime)
        return (
            f"<strong>{field_label}:</strong> "
            f"<span style='color: #999; text-decoration: line-through;'>{old_display}</span> "
            f"→ {new_display}"
        )

    def _format_date_value(self, value, is_datetime):
        if not value or value == "False":
            return "Inte satt"
        if isinstance(value, str):
            try:
                value = (
                    fields.Datetime.from_string(value)
                    if is_datetime
                    else fields.Date.from_string(value)
                )
            except (ValueError, TypeError):
                return str(value)
        if is_datetime and isinstance(value, datetime):
            # UTC -> user's timezone, so the logged date matches the form field
            value = fields.Datetime.context_timestamp(self.env.user, value)
        return value.strftime("%Y-%m-%d")

    def _format_generic_change(self, old_value, new_value, field_label):
        """Format generic field change."""
        old_display = str(old_value) if old_value else "Inte satt"
        new_display = str(new_value) if new_value else "Inte satt"
        return f"<strong>{field_label}:</strong> <span style='color: #999; text-decoration: line-through;'>{old_display}</span> → {new_display}"
