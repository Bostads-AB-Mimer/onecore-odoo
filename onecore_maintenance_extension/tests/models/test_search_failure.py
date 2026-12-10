"""A search in the ärende form that OneCore doesn't answer says that it
failed, not that there are no results."""
from unittest.mock import Mock, patch

import requests

from odoo.tests import Form, tagged
from odoo.tests.common import TransactionCase

from ..utils.test_utils import create_internal_user, create_rental_property_option

ONCHANGE_LOGGER = "odoo.tests.form.onchange"
MODEL_LOGGER = "odoo.addons.onecore_maintenance_extension.models.maintenance"

PNR = "199001011234"
FAILED = (
    "Sökningen misslyckades Sökningen mot OneCore misslyckades. "
    "Försök igen om en stund, eller kontakta support om felet kvarstår."
)
FAILED_NEEDS_A_PLACE = FAILED + " Ärendet kan inte sparas utan en plats."


def http_error(status_code):
    response = requests.Response()
    response.status_code = status_code
    return requests.HTTPError(response=response)


def failing_api(method, error):
    api = Mock()
    getattr(api, method).side_effect = error
    return api


@tagged("onecore")
class TestSearchFailureWarning(TransactionCase):
    def setUp(self):
        super().setUp()
        self.user_env = self.env(user=create_internal_user(self.env))

    def _search(self, space_caption, search_type, search_value):
        """Search in a new ärende form; return the warnings it showed."""
        with self.assertLogs(ONCHANGE_LOGGER, "WARNING") as logs:
            form = Form(self.user_env["maintenance.request"])
            form.name = "Test"
            form.space_caption = space_caption
            form.search_type = search_type
            form.search_value = search_value
        return [record.getMessage() for record in logs.records]

    def _search_with_api(self, api, space_caption, search_type, search_value):
        Request = self.user_env["maintenance.request"]
        with patch.object(type(Request), "get_core_api", return_value=api):
            return self._search(space_caption, search_type, search_value)

    def test_lagenhet_pnr_search_with_core_unreachable(self):
        """The failure is shown, and the server log leaves the personnummer
        out even when the error's text carries it."""
        error = requests.ConnectionError(f"Max retries with url: /leases/by-pnr/{PNR}")

        with self.assertLogs(MODEL_LOGGER, "WARNING") as server_logs:
            messages = self._search_with_api(
                failing_api("fetch_form_data", error), "Lägenhet", "pnr", PNR
            )

        self.assertEqual(messages, [FAILED_NEEDS_A_PLACE])
        for line in server_logs.output:
            self.assertNotIn(PNR, line)

    def test_empty_answer_and_unreachable_core_read_differently(self):
        api = Mock()
        api.fetch_form_data.return_value = []
        no_hit = self._search_with_api(api, "Lägenhet", "pnr", PNR)

        api.fetch_form_data.side_effect = requests.ConnectionError()
        failure = self._search_with_api(api, "Lägenhet", "pnr", PNR)

        self.assertEqual(
            no_hit,
            [
                f"Inga resultat Kunde inte hitta något resultat för {PNR}. "
                "Kontrollera att sökvärdet är korrekt. "
                "Ärendet kan inte sparas utan en plats."
            ],
        )
        self.assertEqual(failure, [FAILED_NEEDS_A_PLACE])

    def test_bilplats_contract_search_with_core_error(self):
        messages = self._search_with_api(
            failing_api("fetch_form_data", http_error(500)),
            "Bilplats",
            "leaseId",
            "216-704-00-0034/01",
        )

        self.assertEqual(messages, [FAILED_NEEDS_A_PLACE])

    def test_lokal_contact_search_with_timeout(self):
        messages = self._search_with_api(
            failing_api("fetch_form_data", requests.Timeout()),
            "Lokal",
            "contactCode",
            "P123456",
        )

        self.assertEqual(messages, [FAILED_NEEDS_A_PLACE])

    def test_byggnad_code_search_with_core_unreachable(self):
        messages = self._search_with_api(
            failing_api("fetch_building", requests.ConnectionError()),
            "Byggnad",
            "buildingCode",
            "123-456",
        )

        self.assertEqual(messages, [FAILED_NEEDS_A_PLACE])

    def test_fastighet_name_search_with_404_is_a_failure(self):
        messages = self._search_with_api(
            failing_api("fetch_properties", http_error(404)),
            "Fastighet",
            "propertyName",
            "Kvarteret",
        )

        self.assertEqual(messages, [FAILED_NEEDS_A_PLACE])

    def test_ovrigt_failure_has_no_place_sentence(self):
        messages = self._search_with_api(
            failing_api("fetch_building", requests.ConnectionError()),
            "Övrigt",
            "buildingCode",
            "123-456",
        )

        self.assertEqual(messages, [FAILED])

    def test_failed_login_keeps_the_earlier_options(self):
        option = create_rental_property_option(self.user_env)
        Request = self.user_env["maintenance.request"]

        with patch.object(
            type(Request), "get_core_api", side_effect=requests.ConnectionError()
        ):
            messages = self._search("Lägenhet", "pnr", PNR)

        self.assertEqual(messages, [FAILED_NEEDS_A_PLACE])
        self.assertTrue(option.exists())

    def test_unconfigured_core_is_a_failed_search(self):
        parameters = self.env["ir.config_parameter"].sudo()
        parameters.set_param("onecore_base_url", "")
        parameters.set_param("onecore_api_token", "")

        messages = self._search("Lägenhet", "rentalObjectId", "216-034-03-0101")

        self.assertEqual(messages, [FAILED_NEEDS_A_PLACE])
