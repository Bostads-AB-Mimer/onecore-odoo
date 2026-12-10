import logging
from odoo import _, exceptions
from ..utils.helpers import (
    get_tenant_name,
    get_main_phone_number,
    normalize_lease_status,
    select_active_lease,
)
from ..constants import LEASE_STATUS_LABELS, OBJECT_KIND_SPACE_CAPTIONS
from ....onecore_api.core_api import FORM_ITEM_OBJECT_KEYS

_logger = logging.getLogger(__name__)


class BaseMaintenanceHandler:
    """Base class for handling different types of maintenance requests."""

    # The object kind (a FORM_ITEM_OBJECT_KEYS key) this handler reads from
    # lease-based form items.
    _object_kind = None

    def __init__(self, maintenance_request, core_api):
        self.record = maintenance_request
        self.env = maintenance_request.env
        self.core_api = core_api

    def handle_search(self, search_type, search_value, space_caption):
        """Handle search logic for this type of maintenance request."""
        raise NotImplementedError("Subclasses must implement handle_search method")

    def update_form_options(self, data):
        """Update form options with search results."""
        raise NotImplementedError(
            "Subclasses must implement update_form_options method"
        )

    def _delete_options(self):
        """Delete existing user options."""
        self.env["maintenance.property.option"].search(
            [("user_id", "=", self.env.user.id)]
        ).unlink()
        self.env["maintenance.building.option"].search(
            [("user_id", "=", self.env.user.id)]
        ).unlink()
        self.env["maintenance.staircase.option"].search(
            [("user_id", "=", self.env.user.id)]
        ).unlink()
        self.env["maintenance.rental.property.option"].search(
            [("user_id", "=", self.env.user.id)]
        ).unlink()
        self.env["maintenance.maintenance.unit.option"].search(
            [("user_id", "=", self.env.user.id)]
        ).unlink()
        self.env["maintenance.parking.space.option"].search(
            [("user_id", "=", self.env.user.id)]
        ).unlink()
        self.env["maintenance.facility.option"].search(
            [("user_id", "=", self.env.user.id)]
        ).unlink()
        self.env["maintenance.lease.option"].search(
            [("user_id", "=", self.env.user.id)]
        ).unlink()
        self.env["maintenance.tenant.option"].search(
            [("user_id", "=", self.env.user.id)]
        ).unlink()

    def _normalize_lease_status(self, raw_status):
        return normalize_lease_status(raw_status)

    def _create_lease_option(
        self,
        lease,
        parking_space_option_id=None,
        rental_property_option_id=None,
        facility_option_id=None,
    ):
        """Create a lease option record with common lease data."""
        status = self._normalize_lease_status(lease.get("status"))
        status_label = LEASE_STATUS_LABELS.get(status, "")
        lease_name = (
            f"{lease['leaseId']} ({status_label})" if status_label else lease["leaseId"]
        )
        lease_data = {
            "user_id": self.env.user.id,
            "name": lease_name,
            "lease_id": lease["leaseId"],
            "lease_number": lease["leaseNumber"],
            "lease_type": lease["type"],
            "lease_status": status,
            "lease_start_date": lease["leaseStartDate"],
            # Optional in core: Tenfast leases leave them out when unset.
            "last_debit_date": lease.get("lastDebitDate") or False,
            "contract_date": lease.get("contractDate") or False,
            "approval_date": lease.get("approvalDate") or False,
        }

        if parking_space_option_id:
            lease_data["parking_space_option_id"] = parking_space_option_id
        if rental_property_option_id:
            lease_data["rental_property_option_id"] = rental_property_option_id
        if facility_option_id:
            lease_data["facility_option_id"] = facility_option_id

        return self.env["maintenance.lease.option"].create(lease_data)

    def _create_tenant_options(self, tenants, lease_option_id=None):
        """Create tenant option records for a list of tenants.

        `name` holds the bare person name; the lease status is shown only in the
        dropdown via the option's computed display_name (see maintenance_tenant).
        """
        for tenant in tenants:
            name = get_tenant_name(tenant)
            phone_number = get_main_phone_number(tenant)

            tenant_data = {
                "user_id": self.env.user.id,
                "name": name,
                "contact_code": tenant["contactCode"],
                "contact_key": tenant["contactKey"],
                "national_registration_number": tenant.get(
                    "nationalRegistrationNumber"
                ),
                "email_address": tenant.get("emailAddress"),
                "phone_number": phone_number,
                "is_tenant": tenant["isTenant"],
                "special_attention": tenant.get("specialAttention"),
            }
            if lease_option_id:
                tenant_data["lease_option_id"] = lease_option_id

            self.env["maintenance.tenant.option"].create(tenant_data)

    def _select_active_lease_option(self, lease_records):
        return select_active_lease(lease_records)

    def _select_tenant_for_search(self, tenant_records, search_type, search_value):
        """Select the tenant matching the searched person, fallback to first record."""
        if search_type == "pnr" and search_value:
            for record in tenant_records:
                if record.national_registration_number == search_value:
                    return record
        elif search_type == "contactCode" and search_value:
            for record in tenant_records:
                if record.contact_code == search_value:
                    return record
        return tenant_records[0]

    def _raise_no_results_error(self, search_value):
        """Raise a user error when no results are found."""
        raise exceptions.UserError(
            _(
                "Kunde inte hitta något resultat för %s",
                search_value,
            )
        )

    def _items_for_space(self, work_order_data):
        """The form items this handler can read, and a warning when there are none.

        A contract number search returns the contract whatever its type, so
        its object can be of another kind than the chosen Utrymme holds. Those
        items are dropped; when nothing is left, the warning names the Utrymme
        the contract belongs to.
        """
        other_keys = {
            kind: key
            for kind, key in FORM_ITEM_OBJECT_KEYS.items()
            if kind != self._object_kind
        }
        matching, other = [], []
        for item in work_order_data:
            other_kind = next(
                (kind for kind, key in other_keys.items() if item.get(key)), None
            )
            if other_kind:
                other.append((other_kind, item))
            else:
                matching.append(item)

        if matching or not other:
            return matching, None
        other_kind, item = other[0]
        return [], self._return_wrong_space_warning(other_kind, item.get("lease"))

    def _return_wrong_space_warning(self, kind, lease):
        """Return a warning naming the Utrymme that holds the found object."""
        space = OBJECT_KIND_SPACE_CAPTIONS[kind]
        lease = lease or {}
        if lease.get("leaseId") and lease.get("type"):
            message = (
                f"Kontrakt {lease['leaseId']} ({lease['type'].strip()}) hör till "
                f"Utrymme {space}. Välj {space} och sök igen."
            )
        else:
            message = f"Sökträffen hör till Utrymme {space}. Välj {space} och sök igen."
        return {"warning": {"title": "Fel utrymme", "message": message}}

    def _return_search_failed_warning(self):
        """Return a warning dict when OneCore didn't answer the search."""
        # Imported here: record_management_service imports the handlers.
        from ..services.record_management_service import RecordManagementService

        message = (
            "Sökningen mot OneCore misslyckades. Försök igen om en stund, "
            "eller kontakta support om felet kvarstår."
        )
        if RecordManagementService.requires_place(self.record.space_caption):
            message += " Ärendet kan inte sparas utan en plats."
        return {"warning": {"title": "Sökningen misslyckades", "message": message}}

    def _return_no_results_warning(self, search_value):
        """Return a warning dict when no results are found (non-disruptive)."""
        # Imported here: record_management_service imports the handlers.
        from ..services.record_management_service import RecordManagementService

        message = (
            f"Kunde inte hitta något resultat för {search_value}. "
            "Kontrollera att sökvärdet är korrekt."
        )
        if RecordManagementService.requires_place(self.record.space_caption):
            message += " Ärendet kan inte sparas utan en plats."
        return {"warning": {"title": "Inga resultat", "message": message}}
