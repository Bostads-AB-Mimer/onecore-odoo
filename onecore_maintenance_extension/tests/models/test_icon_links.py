"""Kundkort and Google Maps links on maintenance.request.

The form renders ``customer_card_url`` and ``google_maps_url`` as plain links
that open in a new tab, so the URLs are built on the server.
"""
from odoo.tests import Form, tagged
from odoo.tests.common import TransactionCase

from ..utils.test_utils import (
    create_external_contractor_user,
    create_internal_user,
    create_maintenance_request,
    create_maintenance_team,
    create_rental_property_option,
    create_tenant,
    create_tenant_option,
)


@tagged("onecore")
class TestIconLinks(TransactionCase):
    def setUp(self):
        super().setUp()
        self.env["ir.config_parameter"].sudo().set_param(
            "onecore_frontend_url", "https://onecore.example.test/"
        )
        self.user = create_internal_user(self.env)
        self.user_env = self.env(user=self.user)

    def _request_with_tenant(self, env, contact_code, **kwargs):
        request = create_maintenance_request(env, **kwargs)
        tenant = create_tenant(
            self.env, maintenance_request_id=request.id, contact_code=contact_code
        )
        request.sudo().tenant_id = tenant
        return request

    # Kundkort -------------------------------------------------------------

    def test_customer_card_url_points_at_the_tenant_in_onecore(self):
        request = self._request_with_tenant(self.user_env, "P123456")
        self.assertEqual(
            request.customer_card_url,
            "https://onecore.example.test/hyresgaster/P123456",
        )

    def test_customer_card_url_falls_back_to_the_default_base_url(self):
        self.env["ir.config_parameter"].sudo().search(
            [("key", "=", "onecore_frontend_url")]
        ).unlink()
        request = self._request_with_tenant(self.user_env, "P123456")
        self.assertEqual(
            request.customer_card_url,
            "https://onecore.mimer.nu/hyresgaster/P123456",
        )

    def test_customer_card_url_is_empty_without_a_tenant(self):
        request = create_maintenance_request(self.user_env)
        self.assertFalse(request.customer_card_url)

    def test_customer_card_url_is_empty_for_an_external_contractor(self):
        contractor = create_external_contractor_user(self.env)
        team = create_maintenance_team(self.env, member_ids=[(4, contractor.id)])
        request = self._request_with_tenant(
            self.env, "P123456", maintenance_team_id=team.id
        )
        self.assertTrue(request.with_user(self.user).customer_card_url)
        self.assertFalse(request.with_user(contractor).customer_card_url)

    def test_customer_card_url_is_filled_on_the_create_form(self):
        option = create_tenant_option(self.user_env, contact_code="P654321")
        form = Form(self.user_env["maintenance.request"])
        form.tenant_option_id = option
        self.assertEqual(
            form.customer_card_url,
            "https://onecore.example.test/hyresgaster/P654321",
        )

    def test_customer_card_url_quotes_the_contact_code(self):
        request = self._request_with_tenant(self.user_env, "A/1?x")
        self.assertEqual(
            request.customer_card_url,
            "https://onecore.example.test/hyresgaster/A%2F1%3Fx",
        )

    # Google Maps ----------------------------------------------------------

    def test_google_maps_url_is_filled_on_the_create_form(self):
        option = create_rental_property_option(
            self.user_env, address="Gärdesvägen 12 B"
        )
        form = Form(self.user_env["maintenance.request"])
        form.space_caption = "Lägenhet"
        form.rental_property_option_id = option
        self.assertEqual(
            form.google_maps_url,
            "https://maps.google.com/?q=G%C3%A4rdesv%C3%A4gen%2012%20B",
        )

    def test_google_maps_url_quotes_the_address(self):
        option = create_rental_property_option(
            self.user_env, address="Gärdesvägen 12 B"
        )
        request = create_maintenance_request(
            self.user_env,
            space_caption="Lägenhet",
            rental_property_option_id=option.id,
        )
        self.assertEqual(
            request.google_maps_url,
            "https://maps.google.com/?q=G%C3%A4rdesv%C3%A4gen%2012%20B",
        )

    def test_google_maps_url_is_empty_without_an_address(self):
        request = create_maintenance_request(self.user_env)
        self.assertFalse(request.google_maps_url)
