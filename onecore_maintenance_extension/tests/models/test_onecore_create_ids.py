"""Many2one ids that core sends as strings when it creates an ärende."""

from unittest.mock import patch

from psycopg2 import DataError

from odoo.tests import tagged
from odoo.tests.common import TransactionCase
from odoo.tools import mute_logger

from ..utils.test_utils import (
    create_facility,
    create_internal_user,
    create_lease,
    create_maintenance_unit,
    create_parking_space,
    create_rental_property,
    create_tenant,
)

PHONE_NUMBER = "0701234567"


@tagged("onecore")
class TestOneCoreCreateIds(TransactionCase):
    def setUp(self):
        super().setUp()
        # The integration user is an equipment manager; root is in the
        # contractor group
        self.manager = create_internal_user(self.env)
        self.lease = create_lease(self.env)
        # A tenant without a phone, so no creation SMS is sent
        self.tenant = create_tenant(self.env)

    def _vals(self, **kwargs):
        """Values the way core creates a Mina sidor ärende (odoo-adapter
        createWorkOrderRecord)."""
        vals = {
            # String ids, as core sends them
            "lease_id": str(self.lease.id),
            "tenant_id": str(self.tenant.id),
            "hearing_impaired": False,
            "call_between": "08:00 - 17:00",
            "pet": "Nej",
            "description": "Den läcker vatten",
            "images": [],
            "name": "Felanmäld Lägenhet - Diskmaskin",
            "master_key": True,
            "space_caption": "Lägenhet",
            "maintenance_team_id": self.env.ref("onecore_maintenance_extension.1").id,
            "maintenance_request_category_id": self.env.ref(
                "onecore_maintenance_extension.category_1"
            ).id,
            "creation_origin": "mimer-nu",
        }
        vals.update(kwargs)
        return vals

    def _residence_vals(self):
        rental_property = create_rental_property(self.env)
        unit = create_maintenance_unit(self.env)
        vals = self._vals(
            rental_property_id=str(rental_property.id),
            maintenance_unit_id=str(unit.id),
        )
        return vals, rental_property, unit

    def _create(self, vals):
        return self.env["maintenance.request"].with_user(self.manager).create(vals)

    def _stored(self, request):
        """The request as the database has it, not as create() cached it."""
        self.env.flush_all()
        self.env.invalidate_all()
        return self.env["maintenance.request"].with_user(self.manager).browse(request.id)

    def test_mina_sidor_create_saves_every_string_id(self):
        vals, rental_property, unit = self._residence_vals()

        request = self._stored(self._create(vals))

        self.assertEqual(
            (
                request.rental_property_id.id,
                request.lease_id.id,
                request.tenant_id.id,
                request.maintenance_unit_id.id,
            ),
            (rental_property.id, self.lease.id, self.tenant.id, unit.id),
        )

    def test_tenant_sent_as_a_string_id_is_readable_during_create(self):
        self.tenant.phone_number = PHONE_NUMBER
        vals, _rental_property, _unit = self._residence_vals()
        phone_numbers = []

        def capture_phone_number(request):
            phone_numbers.append(request.tenant_id.phone_number)

        with patch.object(
            type(self.env["maintenance.request"]),
            "_send_creation_sms",
            autospec=True,
            side_effect=capture_phone_number,
        ):
            self._create(vals)

        self.assertEqual(phone_numbers, [PHONE_NUMBER])

    def test_parking_space_report_saves_every_string_id(self):
        parking_space = create_parking_space(self.env)

        request = self._stored(
            self._create(
                self._vals(
                    space_caption="Bilplats",
                    parking_space_id=str(parking_space.id),
                )
            )
        )

        self.assertEqual(
            (request.parking_space_id.id, request.lease_id.id, request.tenant_id.id),
            (parking_space.id, self.lease.id, self.tenant.id),
        )

    def test_facility_report_saves_every_string_id(self):
        facility = create_facility(self.env)

        request = self._stored(
            self._create(
                self._vals(space_caption="Lokal", facility_id=str(facility.id))
            )
        )

        self.assertEqual(
            (request.facility_id.id, request.lease_id.id, request.tenant_id.id),
            (facility.id, self.lease.id, self.tenant.id),
        )

    def test_a_digit_that_is_not_a_decimal_is_not_converted(self):
        # "²" passes str.isdigit() but int() refuses it. The value goes on to
        # the ORM, which depending on the Odoo release leaves the field empty
        # or lets PostgreSQL refuse it. Neither is a ValueError from int().
        try:
            with mute_logger("odoo.sql_db"), self.env.cr.savepoint():
                request = self._stored(
                    self._create(
                        self._vals(space_caption="Övrigt", parking_space_id="²")
                    )
                )
                self.assertFalse(request.parking_space_id)
        except DataError as error:
            self.assertIn("integer", str(error))

    def test_batch_create_saves_each_reports_own_lease_and_tenant(self):
        other_lease = create_lease(self.env)
        other_tenant = create_tenant(self.env)
        first_vals, _rental_property, _unit = self._residence_vals()
        second_vals, _rental_property, _unit = self._residence_vals()
        second_vals.update(
            lease_id=str(other_lease.id), tenant_id=str(other_tenant.id)
        )

        requests = self._create([first_vals, second_vals])

        self.assertEqual(
            [
                (request.lease_id.id, request.tenant_id.id)
                for request in map(self._stored, requests)
            ],
            [(self.lease.id, self.tenant.id), (other_lease.id, other_tenant.id)],
        )
