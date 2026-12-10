"""Record management service for maintenance requests."""

import base64
import logging

from markupsafe import Markup, escape
from odoo import _, fields
from odoo.exceptions import UserError
from odoo.fields import Domain
from ..constants import (
    INSPECTION_CATEGORY_NAME,
    LOCATION_LINK_FIELDS,
    PLACE_OPTIONAL_SPACES,
    SNAPSHOT_LINK_FIELDS,
)
from ..utils.helpers import (
    UNSIGNED_LEASE_STATUSES,
    get_tenant_name,
    get_main_phone_number,
    normalize_lease_status,
    select_active_lease_data,
)
from .direct_lookup_service import all_routes
from ....onecore_api import core_api

_logger = logging.getLogger(__name__)


class RecordManagementService:
    """Service for handling all record creation and management operations."""

    def __init__(self, env):
        self.env = env

    def create_related_records(self, maintenance_request, vals):
        """Create all related records for a maintenance request."""
        self._save_property(maintenance_request, vals)
        self._save_building(maintenance_request, vals)
        self._save_staircase(maintenance_request, vals)
        self._save_rental_property(maintenance_request, vals)
        self._save_maintenance_unit(maintenance_request, vals)
        self._save_lease(maintenance_request, vals)
        self._save_tenant(maintenance_request, vals)
        self._save_parking_space(maintenance_request, vals)
        self._save_facility(maintenance_request, vals)

    @staticmethod
    def requires_place(space_caption):
        """True when a new ärende on ``space_caption`` needs a location link."""
        return bool(space_caption) and space_caption not in PLACE_OPTIONAL_SPACES

    @staticmethod
    def has_place(request):
        """True when ``request`` links to any location snapshot."""
        return any(request[field] for field in LOCATION_LINK_FIELDS)

    @staticmethod
    def place_without_object(request):
        """"building" or "property": the place a saved Lägenhet, Bilplats or
        Lokal ärende shows when it lacks its object. False otherwise."""
        if not request._origin.id:
            return False
        object_fields = {
            route["space"]: route["record_field"] for route in all_routes()
        }
        object_field = object_fields.get(request.space_caption)
        if not object_field or request[object_field]:
            return False
        if request.staircase_id or request.building_id:
            return "building"
        return "property" if request.property_id else False

    def check_places(self, requests):
        """Refuse new ärenden on a Utrymme that needs a place and have none."""
        for request in requests:
            if self.requires_place(request.space_caption) and not self.has_place(
                request
            ):
                raise UserError(
                    _(
                        "Utrymme %(space)s kräver en plats. Sök fram och välj ett "
                        "objekt innan du sparar.",
                        space=request.space_caption,
                    )
                )

    def check_copy_source(self, requests, default=None):
        """Refuse to duplicate an ärende that needs a place and has none.
        ``default`` may override the Utrymme the copy gets."""
        space_override = (default or {}).get("space_caption")
        for request in requests:
            space = space_override or request.space_caption
            if self.requires_place(space) and not self.has_place(request):
                raise UserError(
                    _(
                        "Ärendet od-%(id)s saknar plats. Lägg till en plats på "
                        "od-%(id)s innan du duplicerar.",
                        id=request.id,
                    )
                )

    def copy_snapshots(self, sources, copies):
        """Give each duplicate in ``copies`` its own copy of the snapshots it
        shares with its source. ``sources`` and ``copies`` pair up in order.
        A link the duplicate got another value for is left alone."""
        for source, copy in zip(sources, copies):
            links = {
                field: source[field].copy({"maintenance_request_id": copy.id}).id
                for field in SNAPSHOT_LINK_FIELDS
                if copy[field] and copy[field] == source[field]
            }
            if links:
                copy.with_context(skip_change_tracking=True).write(links)

    def _find_option(self, model, option_id, maintenance_request):
        """The current user's option row ``option_id`` of ``model``, or an
        empty recordset and a warning when it is missing (a newer search
        replaced it) or belongs to another user."""
        option = self.env[model].search(
            [("id", "=", option_id), ("user_id", "=", self.env.user.id)]
        )
        if not option:
            _logger.warning(
                "Option %s %s no longer exists; ignored for od-%s",
                model,
                option_id,
                maintenance_request.id,
            )
        return option

    def _save_property(self, maintenance_request, vals):
        """Save property data if present."""
        if not vals.get("property_option_id"):
            return

        property_option_record = self._find_option(
            "maintenance.property.option",
            vals["property_option_id"],
            maintenance_request,
        )
        if not property_option_record:
            return
        new_property_record = self.env["maintenance.property"].create(
            {
                "designation": property_option_record.designation,
                "code": property_option_record.code,
                "maintenance_request_id": maintenance_request.id,
            }
        )
        maintenance_request.write({"property_id": new_property_record.id})

    def _save_building(self, maintenance_request, vals):
        """Save building data if present."""
        if not vals.get("building_option_id"):
            return

        building_option_record = self._find_option(
            "maintenance.building.option",
            vals["building_option_id"],
            maintenance_request,
        )
        if not building_option_record:
            return
        new_building_record = self.env["maintenance.building"].create(
            {
                "name": building_option_record.name,
                "code": building_option_record.code,
                "building_type_name": building_option_record.building_type_name,
                "construction_year": building_option_record.construction_year,
                "renovation_year": building_option_record.renovation_year,
                "property_code": building_option_record.property_code,
                "property_name": building_option_record.property_name,
                "maintenance_request_id": maintenance_request.id,
            }
        )
        maintenance_request.write({"building_id": new_building_record.id})

    def _save_staircase(self, maintenance_request, vals):
        """Save staircase data if present."""
        if not vals.get("staircase_option_id"):
            return

        staircase_option_record = self._find_option(
            "maintenance.staircase.option",
            vals["staircase_option_id"],
            maintenance_request,
        )
        if not staircase_option_record:
            return
        new_staircase_record = self.env["maintenance.staircase"].create(
            {
                "staircase_id": staircase_option_record.staircase_id,
                "name": staircase_option_record.name,
                "code": staircase_option_record.code,
                "floor_plan": staircase_option_record.floor_plan,
                "accessible_by_elevator": staircase_option_record.accessible_by_elevator,
                "maintenance_request_id": maintenance_request.id,
            }
        )
        maintenance_request.write({"staircase_id": new_staircase_record.id})

    def _save_rental_property(self, maintenance_request, vals):
        """Save rental property data if present."""
        if not vals.get("rental_property_option_id"):
            return

        rental_property_option_record = self._find_option(
            "maintenance.rental.property.option",
            vals["rental_property_option_id"],
            maintenance_request,
        )
        if not rental_property_option_record:
            return

        new_property_record = self.env["maintenance.rental.property"].create(
            {
                "name": rental_property_option_record.name,
                "rental_property_id": rental_property_option_record.name,
                "property_type": rental_property_option_record.property_type,
                "address": rental_property_option_record.address,
                "code": rental_property_option_record.code,
                "type": rental_property_option_record.type,
                "area": rental_property_option_record.area,
                "entrance": rental_property_option_record.entrance,
                "floor": rental_property_option_record.floor,
                "has_elevator": rental_property_option_record.has_elevator,
                "estate_code": rental_property_option_record.estate_code,
                "estate": rental_property_option_record.estate,
                "building_code": rental_property_option_record.building_code,
                "building": rental_property_option_record.building,
                "maintenance_request_id": maintenance_request.id,
            }
        )
        maintenance_request.write({"rental_property_id": new_property_record.id})

    def _save_maintenance_unit(self, maintenance_request, vals):
        """Save maintenance unit data if present."""
        if not vals.get("maintenance_unit_option_id"):
            return

        maintenance_unit_option_record = self._find_option(
            "maintenance.maintenance.unit.option",
            vals["maintenance_unit_option_id"],
            maintenance_request,
        )
        if not maintenance_unit_option_record:
            return

        new_maintenance_unit_record = self.env["maintenance.maintenance.unit"].create(
            {
                "name": maintenance_unit_option_record.name,
                "caption": maintenance_unit_option_record.caption,
                "type": maintenance_unit_option_record.type,
                "code": maintenance_unit_option_record.code,
                "maintenance_request_id": maintenance_request.id,
            }
        )
        maintenance_request.write(
            {"maintenance_unit_id": new_maintenance_unit_record.id}
        )

    def _save_lease(self, maintenance_request, vals):
        """Save lease data if present."""
        if not vals.get("lease_option_id"):
            return

        lease_option_record = self._find_option(
            "maintenance.lease.option",
            vals["lease_option_id"],
            maintenance_request,
        )
        if not lease_option_record:
            return

        new_lease_record = self.env["maintenance.lease"].create(
            {
                # OneCore's leaseId - the option's name is a display name, so the
                # identity has to come from lease_id or the flag syncs find nothing.
                # name is computed from lease_id/lease_status_label, not set here.
                "lease_id": lease_option_record.lease_id,
                "lease_number": lease_option_record.lease_number,
                "lease_type": lease_option_record.lease_type,
                "lease_start_date": lease_option_record.lease_start_date,
                "contract_date": lease_option_record.contract_date,
                "approval_date": lease_option_record.approval_date,
                "lease_status": lease_option_record.lease_status,
                "last_debit_date": lease_option_record.last_debit_date,
                "maintenance_request_id": maintenance_request.id,
            }
        )
        maintenance_request.write({"lease_id": new_lease_record.id})

    def _save_tenant(self, maintenance_request, vals):
        """Save tenant data if present."""
        if not vals.get("tenant_option_id"):
            return

        tenant_option_record = self._find_option(
            "maintenance.tenant.option",
            vals["tenant_option_id"],
            maintenance_request,
        )
        if not tenant_option_record:
            return

        # Use the phone number and email from vals if they exist (modified in form),
        # otherwise use the option record's phone number/email
        phone_number_to_save = vals.get(
            "phone_number", tenant_option_record.phone_number
        )
        email_to_save = vals.get("email_address", tenant_option_record.email_address)

        new_tenant_record = self.env["maintenance.tenant"].create(
            {
                "name": tenant_option_record.name,
                "contact_code": tenant_option_record.contact_code,
                "contact_key": tenant_option_record.contact_key,
                "national_registration_number": tenant_option_record.national_registration_number,
                "email_address": email_to_save,
                "phone_number": phone_number_to_save,
                "is_tenant": tenant_option_record.is_tenant,
                "special_attention": tenant_option_record.special_attention,
                "maintenance_request_id": maintenance_request.id,
            }
        )
        maintenance_request.write({"tenant_id": new_tenant_record.id})

    def _save_parking_space(self, maintenance_request, vals):
        """Save parking space data if present."""
        if not vals.get("parking_space_option_id"):
            return

        parking_space_option_record = self._find_option(
            "maintenance.parking.space.option",
            vals["parking_space_option_id"],
            maintenance_request,
        )
        if not parking_space_option_record:
            return

        new_parking_space_record = self.env["maintenance.parking.space"].create(
            {
                "name": parking_space_option_record.name,
                # OneCore's rentalId - the option's name is a display name, so the
                # identity has to come from rental_id or the flag syncs find nothing.
                "rental_property_id": parking_space_option_record.rental_id,
                "code": parking_space_option_record.code,
                "type_name": parking_space_option_record.type_name,
                "type_code": parking_space_option_record.type_code,
                "number": parking_space_option_record.number,
                "property_code": parking_space_option_record.property_code,
                "property_name": parking_space_option_record.property_name,
                "address": parking_space_option_record.address,
                "postal_code": parking_space_option_record.postal_code,
                "city": parking_space_option_record.city,
                "maintenance_request_id": maintenance_request.id,
            }
        )
        maintenance_request.write({"parking_space_id": new_parking_space_record.id})

    def _save_facility(self, maintenance_request, vals):
        """Save facility data if present."""
        if not vals.get("facility_option_id"):
            return

        facility_option_record = self._find_option(
            "maintenance.facility.option",
            vals["facility_option_id"],
            maintenance_request,
        )
        if not facility_option_record:
            return
        new_facility_record = self.env["maintenance.facility"].create(
            {
                "name": facility_option_record.name,
                # OneCore's rentalId - see _save_parking_space.
                "rental_property_id": facility_option_record.rental_id,
                "code": facility_option_record.code,
                "type_name": facility_option_record.type_name,
                "type_code": facility_option_record.type_code,
                "rental_type": facility_option_record.rental_type,
                "area": facility_option_record.area,
                "building_code": facility_option_record.building_code,
                "building_name": facility_option_record.building_name,
                "property_code": facility_option_record.property_code,
                "property_name": facility_option_record.property_name,
                "maintenance_request_id": maintenance_request.id,
            }
        )
        maintenance_request.write({"facility_id": new_facility_record.id})

    def handle_images(self, request, images):
        """Handle image attachments for maintenance request."""
        if not images:
            return

        for image in images:
            file_data = base64.b64decode(image["Base64String"])
            self.env["ir.attachment"].create(
                {
                    "name": image["Filename"],
                    "type": "binary",
                    "datas": base64.b64encode(file_data),
                    "res_model": "maintenance.request",
                    "res_id": request.id,
                    "mimetype": "application/octet-stream",
                }
            )

    def setup_team_assignment(self, request):
        """Auto-assign to team if equipment has a team."""
        if request.equipment_id and not request.maintenance_team_id:
            request.maintenance_team_id = request.equipment_id.maintenance_team_id

    def setup_close_date(self, request):
        """Handle close date logic based on stage."""
        if request.close_date and not request.stage_id.done:
            request.close_date = False
        elif not request.close_date and request.stage_id.done:
            request.close_date = self.env["fields"].Date.today()

    def missing_tenant_domain(self):
        """Requests whose lease and tenant may be fetched from OneCore.

        A manually vacated request is left alone for good: it was raised on a
        vacant object, so a tenant who moves in later must not be attached to
        it retroactively. Only the backfill wizard clears that flag, by
        attaching a contract. OneCore raises inspections without a lease on
        purpose: after a move-out, the current tenant is not theirs.
        """
        return [
            ("rental_property_id", "!=", False),
            ("lease_id", "=", False),
            ("tenant_id", "=", False),
            ("manually_vacated", "=", False),
            (
                "maintenance_request_category_id",
                "not any",
                [("name", "=", INSPECTION_CATEGORY_NAME)],
            ),
        ]

    def refetch_missing_tenant(self, record, api=None):
        """Attach the signed lease and tenant OneCore now has for the rental
        property of a request in ``missing_tenant_domain``, and log it on the
        request.

        Returns True when a lease was attached.
        """
        if not record.filtered_domain(self.missing_tenant_domain()):
            return False

        was_hidden = record.hidden_from_my_pages
        # The one note below replaces the per-field change notes.
        untracked = record.with_context(skip_change_tracking=True)
        self._create_missing_lease_and_tenant(untracked, api=api)
        if not record.lease_id:
            return False

        lines = [Markup("Kontrakt: – → %s") % escape(record.lease_id.display_name)]
        if record.tenant_id:
            lines.append(
                Markup("Hyresgäst: – → %s") % escape(record.tenant_id.display_name)
            )
        if record.hidden_from_my_pages and not was_hidden:
            lines.append(Markup("Dold från Mimer.nu: Nej → Ja"))
        record._message_log(
            body=Markup("<div>") + Markup("<br/>").join(lines) + Markup("</div>")
        )
        return True

    def flag_new_tenant_attached(self, record):
        """Mark a request whose FIRST tenant was just attached (MIM-1953).

        Called only on a genuine no-tenant -> tenant transition, from both
        the OneCore refetch (_create_tenant, below) and the
        "Lägg till/ändra hyresgäst" backfill wizard. A request raised with no
        tenant (e.g. a supplier work order on a vacant apartment) must not
        surface to whoever moves in afterwards — hidden_from_my_pages is a
        manual, reversible checkbox, so a Mimer handler can still un-hide it
        after reviewing the case.
        """
        record.recently_added_tenant = True
        record.hidden_from_my_pages = True

    def unlink_record(self, record):
        """Best-effort delete of a permanent record being removed or replaced.

        A record an ärende still links, archived ones included, is kept.

        If the delete is blocked (e.g. a reference elsewhere), log a warning and
        leave the record unreferenced rather than failing the caller.

        A blocked delete is a foreign-key violation, which aborts the transaction,
        so the savepoint is what keeps "best-effort" honest: without it the caught
        exception would still take down whatever the caller does next — the
        remaining unlinks and the chatter note — rolling back the change the user
        just confirmed.
        """
        if not record or not record.exists():
            return
        still_linked = (
            self.env["maintenance.request"]
            .sudo()
            .search_count(
                Domain.OR(
                    [(field, "in", record.ids)]
                    for field in self._linking_fields(record._name)
                ),
                limit=1,
            )
        )
        if still_linked:
            _logger.info(
                "Kept %s record %s: another ärende still links it",
                record._name,
                record.id,
            )
            return
        try:
            with self.env.cr.savepoint():
                record.unlink()
        except Exception as err:
            _logger.warning(
                "Could not delete %s record %s: %s", record._name, record.id, err
            )

    def _linking_fields(self, model_name):
        """The ärende's stored many2one fields that point at ``model_name``."""
        return [
            name
            for name, field in self.env["maintenance.request"]._fields.items()
            if field.type == "many2one"
            and field.store
            and field.comodel_name == model_name
        ]

    def remove_rental_object(self, request):
        """Remove the rental object from ``request`` (MIM-1840).

        Object-only: whichever of the rentalId-bearing object fields is set is
        cleared and its permanent record deleted. The contract and tenant are
        deliberately left alone — the Objektsinformation trashcan owns only its
        own section, even though that can leave a contract with no object.
        """
        self._check_keeps_a_place(request)
        for route in all_routes():
            field = route["record_field"]
            old_record = request[field]
            if not old_record:
                continue
            request.write({field: False})
            self.unlink_record(old_record)

    def can_remove_rental_object(self, request):
        """True when a rental object is attached to ``request`` and removing
        it would not take away the last place of a non-archived ärende whose
        Utrymme needs one. A maintenance unit counts as a place only on a
        Utrymme that is a maintenance unit (Tvättstuga, Miljöbod, Lekplats);
        elsewhere it just serves the rental object."""
        object_fields = {route["record_field"] for route in all_routes()}
        if not any(request[field] for field in object_fields):
            return False
        unit_is_a_place = request.space_caption in core_api.MAINTENANCE_UNIT_TYPES
        other_places = [
            field
            for field in LOCATION_LINK_FIELDS
            if field not in object_fields
            and (unit_is_a_place or field != "maintenance_unit_id")
        ]
        return (
            bool(request.archive)
            or not self.requires_place(request.space_caption)
            or any(request[field] for field in other_places)
        )

    def _check_keeps_a_place(self, request):
        """Refuse to remove the rental object when the helper says no."""
        object_fields = {route["record_field"] for route in all_routes()}
        if not any(request[field] for field in object_fields):
            return
        if self.can_remove_rental_object(request):
            return
        raise UserError(
            _(
                "Hyresobjektet är den enda platsen på od-%(id)s och kan inte tas "
                "bort när Utrymme är %(space)s. Byt objekt med "
                '"Lägg till / ändra hyresobjekt" (pennan) i stället.',
                id=request.id,
                space=request.space_caption,
            )
        )

    def remove_tenant(self, request):
        """Vacate ``request`` — remove both tenant and contract (MIM-1840).

        Tenant and contract are one unit: the Hyresgäst section header sits above
        both fields, so its trashcan empties the whole section. The rental object
        is left untouched.

        ``manually_vacated`` is what makes the removal stick: without it
        :meth:`refetch_missing_tenant` would re-populate the tenant we just
        deleted.
        """
        old_lease, old_tenant = request.lease_id, request.tenant_id
        request.write(
            {
                "lease_id": False,
                "tenant_id": False,
                "manually_vacated": True,
                "recently_added_tenant": False,
            }
        )
        self.unlink_record(old_lease)
        self.unlink_record(old_tenant)

    def _create_missing_lease_and_tenant(self, record, api=None):
        """Create missing lease and tenant data from API."""
        api = api or core_api.CoreApi(self.env)
        found = api.fetch_leases(
            "rentalObjectId",
            record.rental_property_id.rental_property_id,
            record.space_caption,
        )

        # Signed leases only: the person on an unsigned one isn't a tenant yet.
        leases = [
            lease
            for lease in found
            if lease
            and normalize_lease_status(lease.get("status"))
            not in UNSIGNED_LEASE_STATUSES
        ]
        # No signed lease for this rental property: skip lease/tenant creation
        if not leases:
            _logger.info(
                "No signed lease found for rental property %s. Skipping lease and tenant creation.",
                record.rental_property_id.rental_property_id,
            )
            return

        # One lease and one tenant, the ones the form would preselect.
        lease = select_active_lease_data(leases)
        new_lease_record = self._create_lease(lease, record)
        record.lease_id = new_lease_record.id

        if new_lease_record and lease.get("tenants"):
            self._create_tenant(lease["tenants"][0], record)

    def _create_lease(self, lease, record):
        """Create a lease record from API data."""
        return self.env["maintenance.lease"].create(
            {
                "lease_id": lease["leaseId"],
                "lease_number": lease["leaseNumber"],
                "lease_type": lease["type"],
                "lease_start_date": lease["leaseStartDate"],
                # Optional in core: Tenfast leases leave them out when unset.
                "last_debit_date": lease.get("lastDebitDate") or False,
                "contract_date": lease.get("contractDate") or False,
                "approval_date": lease.get("approvalDate") or False,
                "lease_status": normalize_lease_status(lease.get("status")),
            }
        )

    def _create_tenant(self, tenant, record):
        """Create the tenant record from API data and attach it."""
        recently_added_tenant_record = self.env["maintenance.tenant"].create(
            {
                "name": get_tenant_name(tenant),
                "contact_code": tenant["contactCode"],
                "contact_key": tenant["contactKey"],
                "national_registration_number": tenant.get(
                    "nationalRegistrationNumber"
                ),
                "email_address": tenant.get("emailAddress"),
                "phone_number": get_main_phone_number(tenant),
                "is_tenant": tenant["isTenant"],
            }
        )

        record.tenant_id = recently_added_tenant_record.id
        self.flag_new_tenant_attached(record)
