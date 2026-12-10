"""Opening an ärende writes nothing: reading the form, list and mobile views
leaves "senast ändrad av" and its timestamp as they were.

Each view is read as the web client reads it: ``web_read`` of the fields the
view declares. OneCore is mocked and answers with a signed lease, so a read
that asked it would also attach a tenant.
"""

from datetime import datetime, timedelta
from unittest.mock import patch

from lxml import etree

from odoo import fields
from odoo.tests import Form, tagged
from odoo.tests.common import TransactionCase

from ..utils.test_utils import (
    create_internal_user,
    create_lease,
    create_maintenance_request,
    create_rental_property,
    create_tenant,
)
from .services.test_record_management_service import (
    CORE_API_PATH,
    _lease_payload,
    _tenant_payload,
)

OLD_WRITE_DATE = datetime(2020, 1, 1, 12, 0, 0)
MOBILE_VIEW = "onecore_maintenance_extension.hr_equipment_request_view_mobile"


@tagged("onecore")
class TestFormReadWritesNothing(TransactionCase):
    def setUp(self):
        super().setUp()
        self.reader = create_internal_user(self.env)
        self.last_editor = create_internal_user(self.env)

    def _apartment_request(self):
        rental_property = create_rental_property(
            self.env, rental_property_id="216-034-03-0101"
        )
        return create_maintenance_request(
            self.env,
            space_caption="Lägenhet",
            rental_property_id=rental_property.id,
        )

    def _pin_stamps(self, request):
        """Everything in a test runs at one transaction time: an old stamp
        makes a move of write_date visible."""
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE maintenance_request SET write_date = %s, write_uid = %s "
            "WHERE id = %s",
            (OLD_WRITE_DATE, self.last_editor.id, request.id),
        )
        self.env.invalidate_all()

    def _stamps(self, request):
        self.env.flush_all()
        self.env.cr.execute(
            "SELECT write_date, write_uid FROM maintenance_request WHERE id = %s",
            (request.id,),
        )
        return self.env.cr.fetchone()

    def _open(self, request, view_type, view_xmlid=None):
        """web_read the fields of one view as the reader; returns the spec."""
        model = self.env["maintenance.request"].with_user(self.reader)
        view_id = self.env.ref(view_xmlid).id if view_xmlid else False
        views = model.get_views([(view_id, view_type)])
        arch = etree.fromstring(views["views"][view_type]["arch"])
        field_infos = views["models"]["maintenance.request"]["fields"]
        spec = {}
        for node in arch.xpath(".//field[not(ancestor::field)]"):
            name = node.get("name")
            if field_infos[name]["type"] == "many2one":
                spec[name] = {"fields": {"display_name": {}}}
            else:
                spec[name] = {}
        self.env.invalidate_all()
        model.browse(request.id).web_read(spec)
        self.env.flush_all()
        return spec

    def _answer_with_a_signed_lease(self, MockApi):
        MockApi.return_value.fetch_leases.return_value = [
            _lease_payload([_tenant_payload()])
        ]

    def test_opening_the_form_without_a_lease_writes_nothing(self):
        request = self._apartment_request()
        self._pin_stamps(request)

        with patch(CORE_API_PATH) as MockApi:
            self._answer_with_a_signed_lease(MockApi)
            spec = self._open(request, "form")

        self.assertIn("empty_tenant", spec)
        self.assertEqual(
            self._stamps(request), (OLD_WRITE_DATE, self.last_editor.id)
        )
        MockApi.assert_not_called()

    def test_opening_the_form_keeps_an_old_new_tenant_flag(self):
        request = self._apartment_request()
        lease = create_lease(
            self.env,
            maintenance_request_id=request.id,
            lease_id="216-034-03-0101/01",
        )
        tenant = create_tenant(self.env, maintenance_request_id=request.id)
        request.sudo().write(
            {
                "lease_id": lease.id,
                "tenant_id": tenant.id,
                "recently_added_tenant": True,
            }
        )
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE maintenance_tenant SET create_date = %s WHERE id = %s",
            (fields.Datetime.now() - timedelta(days=20), tenant.id),
        )
        self._pin_stamps(request)

        self._open(request, "form")

        self.assertTrue(request.recently_added_tenant)
        self.assertEqual(
            self._stamps(request), (OLD_WRITE_DATE, self.last_editor.id)
        )

    def test_opening_from_the_list_and_the_mobile_view_writes_nothing(self):
        request = self._apartment_request()
        self._pin_stamps(request)
        unchanged = (OLD_WRITE_DATE, self.last_editor.id)

        with patch(CORE_API_PATH) as MockApi:
            self._answer_with_a_signed_lease(MockApi)
            self._open(request, "list")
            self.assertEqual(self._stamps(request), unchanged, "list")
            self._open(request, "mobile", MOBILE_VIEW)
            self.assertEqual(self._stamps(request), unchanged, "mobile")
            # The ärende the user taps in either of them opens in the form.
            self._open(request, "form")
            self.assertEqual(self._stamps(request), unchanged, "form")

        MockApi.assert_not_called()

    def test_empty_tenant_only_says_whether_a_saved_arende_has_a_lease(self):
        without_lease = self._apartment_request()
        with_lease = self._apartment_request()
        lease = create_lease(
            self.env,
            maintenance_request_id=with_lease.id,
            lease_id="216-034-03-0101/01",
        )
        with_lease.sudo().write({"lease_id": lease.id})
        self.env.invalidate_all()

        with patch(CORE_API_PATH) as MockApi:
            self._answer_with_a_signed_lease(MockApi)
            self.assertIs(without_lease.with_user(self.reader).empty_tenant, True)
            self.assertIs(with_lease.with_user(self.reader).empty_tenant, False)
            unsaved = Form(self.env["maintenance.request"].with_user(self.reader))
            self.assertIs(unsaved.empty_tenant, False)

        MockApi.assert_not_called()
