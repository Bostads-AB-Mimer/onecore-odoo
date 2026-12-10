import pytest
from unittest.mock import Mock, MagicMock, patch, call
import requests
from core_api import DEFAULT_TIMEOUT, CoreApi, OneCoreException, TokenFetchError


@pytest.fixture
def mock_env():
    """Create a mock Odoo environment."""
    env = MagicMock()
    config_params = {
        "onecore_api_token": "existing_token",
        "onecore_username": "test_user",
        "onecore_password": "test_pass",
        "onecore_base_url": "https://api.example.com",
    }

    def get_param(key, default=None):
        return config_params.get(key, default)

    def set_param(key, value):
        config_params[key] = value

    env["ir.config_parameter"].sudo().get_param.side_effect = get_param
    env["ir.config_parameter"].sudo().set_param.side_effect = set_param

    return env


@pytest.fixture
def api(mock_env):
    """Create a CoreApi instance with mocked environment."""
    with patch('core_api.CoreApi._get_auth_token'):
        return CoreApi(mock_env)


def http_error(status_code):
    """The error requests raises for a response with this status."""
    response = requests.Response()
    response.status_code = status_code
    return requests.HTTPError(response=response)


class TestFilterLeaseOnLocationType:
    """Tests for filter_lease_on_location_type method."""

    def test_returns_non_list_data_unchanged(self, api):
        """Should return data unchanged if not a list."""
        data = {"type": "Bostadskontrakt"}
        result = api.filter_lease_on_location_type(data, "Bostad")
        assert result == data

    def test_filters_bilplats_correctly(self, api):
        """Should filter P-Platskontrakt for Bilplats location type."""
        data = [
            {"type": "P-Platskontrakt", "id": 1},
            {"type": "Bostadskontrakt", "id": 2},
            {"type": "P-Platskontrakt ", "id": 3},  # with trailing space
            {"type": "Lokalkontrakt", "id": 4},
        ]
        result = api.filter_lease_on_location_type(data, "Bilplats")
        assert len(result) == 2
        assert result[0]["id"] == 1
        assert result[1]["id"] == 3

    def test_filters_lokal_correctly(self, api):
        """Should filter Lokalkontrakt for Lokal location type."""
        data = [
            {"type": "Lokalkontrakt", "id": 1},
            {"type": "Bostadskontrakt", "id": 2},
            {"type": " Lokalkontrakt ", "id": 3},  # with spaces
            {"type": "P-Platskontrakt", "id": 4},
        ]
        result = api.filter_lease_on_location_type(data, "Lokal")
        assert len(result) == 2
        assert result[0]["id"] == 1
        assert result[1]["id"] == 3

    def test_filters_bostadskontrakt_by_default(self, api):
        """Should filter Bostadskontrakt for any other location type."""
        data = [
            {"type": "Bostadskontrakt", "id": 1},
            {"type": "P-Platskontrakt", "id": 2},
            {"type": " Bostadskontrakt", "id": 3},  # with leading space
            {"type": "Lokalkontrakt", "id": 4},
        ]
        result = api.filter_lease_on_location_type(data, "Bostad")
        assert len(result) == 2
        assert result[0]["id"] == 1
        assert result[1]["id"] == 3

    def test_falls_back_to_kooperativ_hyresrätt(self, api):
        """Should fall back to Kooperativ hyresrätt when no Bostadskontrakt found."""
        data = [
            {"type": "Kooperativ hyresrätt", "id": 1},
            {"type": "P-Platskontrakt", "id": 2},
            {"type": " Kooperativ hyresrätt", "id": 3},  # with leading space
            {"type": "Lokalkontrakt", "id": 4},
        ]
        result = api.filter_lease_on_location_type(data, "Bostad")
        assert len(result) == 2
        assert result[0]["id"] == 1
        assert result[1]["id"] == 3

    def test_prefers_bostadskontrakt_over_kooperativ(self, api):
        """Should prefer Bostadskontrakt over Kooperativ hyresrätt when both exist."""
        data = [
            {"type": "Bostadskontrakt", "id": 1},
            {"type": "Kooperativ hyresrätt", "id": 2},
            {"type": "P-Platskontrakt", "id": 3},
        ]
        result = api.filter_lease_on_location_type(data, "Bostad")
        assert len(result) == 1
        assert result[0]["id"] == 1
        assert result[0]["type"] == "Bostadskontrakt"

    def test_handles_empty_list(self, api):
        """Should return empty list for empty input."""
        result = api.filter_lease_on_location_type([], "Bilplats")
        assert result == []

    def test_filters_out_non_dict_items(self, api):
        """Should filter out non-dict items from list."""
        data = [
            {"type": "Bostadskontrakt", "id": 1},
            "not a dict",
            None,
            {"type": "Bostadskontrakt", "id": 2},
        ]
        result = api.filter_lease_on_location_type(data, "Bostad")
        assert len(result) == 2
        assert result[0]["id"] == 1
        assert result[1]["id"] == 2

    def test_handles_missing_type_field(self, api):
        """Should filter out items without type field."""
        data = [
            {"type": "Bostadskontrakt", "id": 1},
            {"id": 2},  # missing type
            {"type": "", "id": 3},  # empty type
            {"type": "Bostadskontrakt", "id": 4},
        ]
        result = api.filter_lease_on_location_type(data, "Bostad")
        assert len(result) == 2
        assert result[0]["id"] == 1
        assert result[1]["id"] == 4


class TestFilterMaintenanceUnitsByLocationType:
    """Tests for filter_maintenance_units_by_location_type method."""

    def test_filters_by_type_correctly(self, api):
        """Should filter maintenance units by exact type match."""
        units = [
            {"type": "Tvättstuga", "id": 1},
            {"type": "Miljöbod", "id": 2},
            {"type": "Lekplats", "id": 3},
            {"type": "Tvättstuga", "id": 4},
        ]
        result = list(api.filter_maintenance_units_by_location_type(units, "Tvättstuga"))
        assert len(result) == 2
        assert result[0]["id"] == 1
        assert result[1]["id"] == 4

    def test_returns_empty_for_no_match(self, api):
        """Should return empty iterator when no units match."""
        units = [
            {"type": "Tvättstuga", "id": 1},
            {"type": "Miljöbod", "id": 2},
        ]
        result = list(api.filter_maintenance_units_by_location_type(units, "Lekplats"))
        assert result == []

    def test_returns_list_and_tolerates_none(self, api):
        """Should return a real list (callers merge/iterate twice) and treat None as empty."""
        result = api.filter_maintenance_units_by_location_type(None, "Tvättstuga")
        assert result == []
        assert isinstance(
            api.filter_maintenance_units_by_location_type(
                [{"type": "Tvättstuga", "id": 1}], "Tvättstuga"
            ),
            list,
        )


class TestFetchMaintenanceUnitsForRentalId:
    """Tests for fetch_maintenance_units_for_rental_id (MIM-1921)."""

    @patch.object(CoreApi, '_get_json')
    def test_calls_by_rental_id_endpoint_url_encoded(self, mock_get_json, api):
        """Should call /maintenance-units/by-rental-id/{id} with the id URL-encoded."""
        mock_get_json.return_value = []

        api.fetch_maintenance_units_for_rental_id("705-010-04/0101", "Tvättstuga")

        mock_get_json.assert_called_once_with(
            "/maintenance-units/by-rental-id/705-010-04%2F0101"
        )

    @patch.object(CoreApi, '_get_json')
    def test_filters_on_location_type(self, mock_get_json, api):
        """Should keep only units of the requested type."""
        mock_get_json.return_value = [
            {"id": 1, "type": "Tvättstuga"},
            {"id": 2, "type": "Miljöbod"},
        ]

        result = api.fetch_maintenance_units_for_rental_id("R1", "Tvättstuga")

        assert result == [{"id": 1, "type": "Tvättstuga"}]

    @patch.object(CoreApi, '_get_json')
    def test_empty_when_object_has_no_relation(self, mock_get_json, api):
        """OneCore answers content: [] for an object without baxyk rows."""
        mock_get_json.return_value = []

        assert api.fetch_maintenance_units_for_rental_id("R1", "Tvättstuga") == []


class TestFetchMaintenanceUnitsForObject:
    """Tests for fetch_maintenance_units_for_object (MIM-1921)."""

    @patch.object(CoreApi, 'fetch_maintenance_units')
    @patch.object(CoreApi, 'fetch_maintenance_units_for_rental_id')
    def test_serving_units_first_flagged_then_rest_of_property(
        self, mock_for_rental, mock_for_property, api
    ):
        """Serving unit first with serves_rental_object=True, property's others after, deduped."""
        mock_for_rental.return_value = [{"id": 3, "code": "705T03", "type": "Tvättstuga"}]
        mock_for_property.return_value = [
            {"id": 1, "code": "705T01", "type": "Tvättstuga"},
            {"id": 3, "code": "705T03", "type": "Tvättstuga"},
            {"id": 8, "code": "705T08", "type": "Tvättstuga"},
        ]

        result = api.fetch_maintenance_units_for_object("R1", "P1", "Tvättstuga")

        mock_for_rental.assert_called_once_with("R1", "Tvättstuga")
        mock_for_property.assert_called_once_with("P1", "Tvättstuga")
        assert [u["id"] for u in result] == [3, 1, 8]
        assert [u["serves_rental_object"] for u in result] == [True, False, False]
        # Input dicts are not mutated
        assert "serves_rental_object" not in mock_for_property.return_value[0]

    @patch.object(CoreApi, 'fetch_maintenance_units')
    @patch.object(CoreApi, 'fetch_maintenance_units_for_rental_id')
    def test_no_serving_unit_returns_property_units_unflagged(
        self, mock_for_rental, mock_for_property, api
    ):
        """Without a baxyk relation every unit is offered, none flagged."""
        mock_for_rental.return_value = []
        mock_for_property.return_value = [
            {"id": 1, "type": "Tvättstuga"},
            {"id": 2, "type": "Tvättstuga"},
        ]

        result = api.fetch_maintenance_units_for_object("R1", "P1", "Tvättstuga")

        assert [u["id"] for u in result] == [1, 2]
        assert not any(u["serves_rental_object"] for u in result)

    @patch.object(CoreApi, 'fetch_maintenance_units')
    @patch.object(CoreApi, 'fetch_maintenance_units_for_rental_id')
    def test_serving_lookup_failure_degrades_to_property_units(
        self, mock_for_rental, mock_for_property, api
    ):
        """A failing by-rental-id call must not break the search: property units, nothing flagged."""
        mock_for_rental.side_effect = requests.HTTPError("500 Server Error")
        mock_for_property.return_value = [{"id": 1, "type": "Tvättstuga"}]

        result = api.fetch_maintenance_units_for_object("R1", "P1", "Tvättstuga")

        assert result == [{"id": 1, "type": "Tvättstuga", "serves_rental_object": False}]

    @patch.object(CoreApi, 'fetch_maintenance_units')
    @patch.object(CoreApi, 'fetch_maintenance_units_for_rental_id')
    def test_programming_errors_in_serving_lookup_are_not_swallowed(
        self, mock_for_rental, mock_for_property, api
    ):
        """Only transport errors degrade; a bug (e.g. payload without 'type') must surface."""
        mock_for_rental.side_effect = KeyError("type")
        mock_for_property.return_value = []

        with pytest.raises(KeyError):
            api.fetch_maintenance_units_for_object("R1", "P1", "Tvättstuga")

    @patch.object(CoreApi, 'fetch_maintenance_units')
    @patch.object(CoreApi, 'fetch_maintenance_units_for_rental_id')
    def test_serving_unit_on_neighbouring_property_is_still_offered(
        self, mock_for_rental, mock_for_property, api
    ):
        """Håkantorpsgatan case: the serving unit is not on the property at all."""
        mock_for_rental.return_value = [{"id": 9, "type": "Tvättstuga"}]
        mock_for_property.return_value = []

        result = api.fetch_maintenance_units_for_object("R1", "P1", "Tvättstuga")

        assert result == [{"id": 9, "type": "Tvättstuga", "serves_rental_object": True}]


class TestTokenManagement:
    """Tests for token management methods."""

    def test_get_persisted_token(self, api):
        """Should retrieve token from config parameters."""
        token = api._get_persisted_token()
        assert token == "existing_token"

    def test_persist_token(self, api):
        """Should save token to config parameters."""
        api._persist_token("new_token")
        assert api._get_persisted_token() == "new_token"

    @patch('core_api.requests.post')
    def test_get_auth_token_success(self, mock_post, api):
        """Should fetch and persist new token on successful auth."""
        mock_response = Mock()
        mock_response.status_code = 200
        mock_response.json.return_value = {"token": "fresh_token"}
        mock_post.return_value = mock_response

        token = api._get_auth_token()

        assert token == "fresh_token"
        assert api._get_persisted_token() == "fresh_token"
        mock_post.assert_called_once_with(
            "https://api.example.com/auth/generateToken",
            json={"username": "test_user", "password": "test_pass"},
            timeout=DEFAULT_TIMEOUT
        )

    @patch('core_api.requests.post')
    def test_get_auth_token_failure(self, mock_post, api):
        """Should raise error on auth failure."""
        mock_response = Mock()
        mock_response.status_code = 401
        mock_response.raise_for_status.side_effect = requests.HTTPError()
        mock_post.return_value = mock_response

        with pytest.raises(TokenFetchError) as raised:
            api._get_auth_token()
        assert raised.value.response is mock_response

    def test_init_fetches_token_if_none_exists(self):
        """Should fetch auth token during init if none persisted."""
        env = MagicMock()
        config_params = {
            "onecore_api_token": None,
            "onecore_username": "test_user",
            "onecore_password": "test_pass",
            "onecore_base_url": "https://api.example.com",
        }

        def get_param(key, default=None):
            return config_params.get(key, default)

        env["ir.config_parameter"].sudo().get_param.side_effect = get_param

        with patch('core_api.CoreApi._get_auth_token') as mock_get_auth:
            api = CoreApi(env)
            mock_get_auth.assert_called_once()

    def test_init_skips_token_fetch_if_exists(self):
        """Should not fetch auth token during init if already persisted."""
        env = MagicMock()
        config_params = {
            "onecore_api_token": "existing_token",
            "onecore_username": "test_user",
            "onecore_password": "test_pass",
            "onecore_base_url": "https://api.example.com",
        }

        def get_param(key, default=None):
            return config_params.get(key, default)

        env["ir.config_parameter"].sudo().get_param.side_effect = get_param

        with patch('core_api.CoreApi._get_auth_token') as mock_get_auth:
            api = CoreApi(env)
            mock_get_auth.assert_not_called()


class TestRequest:
    """Tests for request method with token refresh logic."""

    @patch('core_api.requests.request')
    def test_successful_request(self, mock_request, api):
        """Should make successful request with existing token."""
        mock_response = Mock()
        mock_response.status_code = 200
        mock_request.return_value = mock_response

        result = api.request("GET", "/test")

        assert result == mock_response
        mock_request.assert_called_once_with(
            "GET",
            "https://api.example.com/test",
            headers={"Authorization": "Bearer existing_token"},
            timeout=DEFAULT_TIMEOUT
        )

    @patch('core_api.requests.request')
    def test_refreshes_token_on_401(self, mock_request, api):
        """Should refresh token and retry on 401 response."""
        mock_401_response = Mock()
        mock_401_response.status_code = 401

        mock_200_response = Mock()
        mock_200_response.status_code = 200

        # First call returns 401, second call returns 200
        mock_request.side_effect = [mock_401_response, mock_200_response]

        with patch.object(api, '_get_auth_token', return_value='new_token') as mock_get_auth:
            result = api.request("GET", "/test")

        assert result == mock_200_response
        assert mock_request.call_count == 2

        # Verify _get_auth_token was called to refresh the token
        mock_get_auth.assert_called_once()

    @patch('core_api.requests.request')
    def test_raises_on_double_401(self, mock_request, api):
        """Should raise error if 401 persists after token refresh."""
        mock_response = Mock()
        mock_response.status_code = 401
        mock_response.text = "Unauthorized"
        mock_response.raise_for_status.side_effect = requests.HTTPError()
        mock_request.return_value = mock_response

        with patch.object(api, '_get_auth_token', return_value='new_token'):
            with pytest.raises(requests.HTTPError):
                api.request("GET", "/test")

    @patch('core_api.requests.request')
    def test_passes_kwargs_to_request(self, mock_request, api):
        """Should pass through additional kwargs to requests.request."""
        mock_response = Mock()
        mock_response.status_code = 200
        mock_request.return_value = mock_response

        api.request("POST", "/test", json={"key": "value"}, timeout=30)

        mock_request.assert_called_once_with(
            "POST",
            "https://api.example.com/test",
            headers={"Authorization": "Bearer existing_token"},
            json={"key": "value"},
            timeout=30
        )


class TestGetJson:
    """Tests for _get_json method."""

    def test_returns_content_from_response(self, api):
        """Should extract 'content' field from JSON response."""
        mock_response = Mock()
        mock_response.json.return_value = {"content": {"data": "value"}}

        with patch.object(api, 'request', return_value=mock_response):
            result = api._get_json("/test")

        assert result == {"data": "value"}
        mock_response.raise_for_status.assert_called_once()

    def test_raises_on_http_error(self, api):
        """Should raise HTTPError on non-2xx status."""
        mock_response = Mock()
        mock_response.raise_for_status.side_effect = requests.HTTPError()

        with patch.object(api, 'request', return_value=mock_response):
            with pytest.raises(requests.HTTPError):
                api._get_json("/test")


class TestFetchLeases:
    """Tests for fetch_leases method."""

    def test_raises_on_invalid_identifier(self, api):
        """Should raise OneCoreException for invalid identifier."""
        with pytest.raises(OneCoreException) as exc_info:
            api.fetch_leases("invalidIdentifier", "123", "Bostad")

        assert "Ogiltig söktyp" in str(exc_info.value)

    @patch.object(CoreApi, '_get_json')
    @patch.object(CoreApi, 'filter_lease_on_location_type')
    def test_fetches_by_lease_id(self, mock_filter, mock_get_json, api):
        """Should fetch leases by leaseId."""
        mock_get_json.return_value = [{"type": "Bostadskontrakt"}]
        mock_filter.return_value = [{"type": "Bostadskontrakt"}]

        result = api.fetch_leases("leaseId", "123", "Bostad")

        mock_get_json.assert_called_once_with(
            "/leases/123",
            params={"includeContacts": "true"}
        )
        assert isinstance(result, list)

    @patch.object(CoreApi, '_get_json')
    def test_rental_object_search_asks_for_open_leases(self, mock_get_json, api):
        """The rental object search uses /leases/by-rental-object-code and asks
        for every status but ended."""
        mock_get_json.return_value = []

        api.fetch_leases("rentalObjectId", "306-001-01-0201", "Lägenhet")

        mock_get_json.assert_called_once_with(
            "/leases/by-rental-object-code/306-001-01-0201",
            params={
                "includeContacts": "true",
                "status": "current,upcoming,about-to-end,"
                "preliminary-terminated,pending-signature,not-sent",
                "includeUpcomingLeases": "true",
            },
        )

    @patch.object(CoreApi, '_get_json')
    def test_rental_object_search_falls_back_on_a_core_without_the_route(
        self, mock_get_json, api
    ):
        """A core without /leases/by-rental-object-code answers 404; the
        search then uses /leases/by-rental-property-id."""
        response = requests.Response()
        response.status_code = 404
        lease = {"leaseId": "1/01", "type": "Bostadskontrakt", "status": 0}
        mock_get_json.side_effect = [requests.HTTPError(response=response), [lease]]

        result = api.fetch_leases("rentalObjectId", "306-001-01-0201", "Lägenhet")

        assert result == [lease]
        assert mock_get_json.call_args_list[1][0][0] == (
            "/leases/by-rental-property-id/306-001-01-0201"
        )

    @patch.object(CoreApi, '_get_json')
    def test_rental_object_search_does_not_fall_back_on_other_errors(
        self, mock_get_json, api
    ):
        """Only a missing route falls back; a failing core stays a failure."""
        response = requests.Response()
        response.status_code = 500
        mock_get_json.side_effect = requests.HTTPError(response=response)

        with pytest.raises(requests.HTTPError):
            api.fetch_leases("rentalObjectId", "306-001-01-0201", "Lägenhet")

        assert mock_get_json.call_count == 1

    @patch.object(CoreApi, '_get_json')
    def test_search_drops_ended_leases(self, mock_get_json, api):
        """A search list keeps open leases only, since the rental object route
        ignores the status filter."""
        ended = {"leaseId": "1/01", "type": "Bostadskontrakt", "status": "Ended"}
        current = {"leaseId": "1/02", "type": "Bostadskontrakt", "status": "Current"}
        preliminary = {
            "leaseId": "1/03",
            "type": "Bostadskontrakt",
            "status": "PreliminaryTerminated",
        }
        mock_get_json.return_value = [ended, current, preliminary]

        result = api.fetch_leases_unfiltered("rentalObjectId", "1")

        assert result == [current, preliminary]

    @patch.object(CoreApi, '_get_json')
    def test_single_lease_is_kept_whatever_its_status(self, mock_get_json, api):
        """An exact contract number finds the contract even when it has ended."""
        lease = {"leaseId": "1/01", "type": "Bostadskontrakt", "status": "Ended"}
        mock_get_json.return_value = lease

        result = api.fetch_leases("leaseId", "1/01", "Lägenhet")

        assert result == [lease]

    @patch.object(CoreApi, '_get_json')
    def test_unknown_lease_id_returns_empty(self, mock_get_json, api):
        """OneCore answers 404 for an unknown lease id: no result, not an error."""
        response = requests.Response()
        response.status_code = 404
        mock_get_json.side_effect = requests.HTTPError(response=response)

        result = api.fetch_leases("leaseId", "999-999-99-9999/01", "Lägenhet")

        assert result == []

    @patch.object(CoreApi, '_get_json')
    def test_404_on_a_search_is_a_failed_call(self, mock_get_json, api):
        """The search endpoints answer an empty list for a miss, so a 404 from
        one (a missing route, a wrong base url) must not read as no result."""
        response = requests.Response()
        response.status_code = 404
        mock_get_json.side_effect = requests.HTTPError(response=response)

        with pytest.raises(requests.HTTPError):
            api.fetch_leases("contactCode", "P123456", "Lägenhet")

    @patch.object(CoreApi, '_get_json')
    @patch.object(CoreApi, 'filter_lease_on_location_type')
    def test_url_encodes_value(self, mock_filter, mock_get_json, api):
        """Should URL encode special characters in value."""
        mock_get_json.return_value = [{"type": "Bostadskontrakt"}]
        mock_filter.return_value = [{"type": "Bostadskontrakt"}]

        api.fetch_leases("leaseId", "test/value with spaces", "Bostad")

        # Should be URL encoded
        call_args = mock_get_json.call_args[0][0]
        assert "test%2Fvalue%20with%20spaces" in call_args

    @patch.object(CoreApi, '_get_json')
    @patch.object(CoreApi, 'filter_lease_on_location_type')
    def test_applies_location_type_filter(self, mock_filter, mock_get_json, api):
        """Should apply location type filter to results."""
        raw_data = [
            {"type": "Bostadskontrakt"},
            {"type": "P-Platskontrakt"}
        ]
        mock_get_json.return_value = raw_data
        mock_filter.return_value = [{"type": "Bostadskontrakt"}]

        result = api.fetch_leases("leaseId", "123", "Bostad")

        mock_filter.assert_called_once_with(raw_data, "Bostad")

    @patch.object(CoreApi, '_get_json')
    @patch.object(CoreApi, 'filter_lease_on_location_type')
    def test_wraps_non_list_result_in_list(self, mock_filter, mock_get_json, api):
        """Should wrap non-list filtered result in list."""
        mock_get_json.return_value = {"type": "Bostadskontrakt"}
        mock_filter.return_value = {"type": "Bostadskontrakt"}

        result = api.fetch_leases("leaseId", "123", "Bostad")

        assert isinstance(result, list)
        assert len(result) == 1

    @patch.object(CoreApi, '_get_json')
    def test_keeps_single_object_lease_of_any_type(self, mock_get_json, api):
        """/leases/{leaseId} answers with one lease object, not a list.

        That single object must reach the caller untouched: the user searched an
        exact contract number, so filtering it by the request's location type would
        drop every non-residential contract.
        """
        lease = {"type": "P-Platskontrakt", "leaseId": "216-704-00-0034/01"}
        mock_get_json.return_value = lease

        result = api.fetch_leases("leaseId", "216-704-00-0034/01", "Byggnad")

        assert result == [lease]

    @patch.object(CoreApi, '_get_json')
    def test_http_error_propagates(self, mock_get_json, api):
        """A failing core reaches the caller as requests' own error."""
        mock_get_json.side_effect = http_error(500)

        with pytest.raises(requests.HTTPError):
            api.fetch_leases("leaseId", "123", "Bostad")


class TestFetchBuilding:
    """Tests for fetch_building method."""

    @patch.object(CoreApi, '_get_json')
    def test_fetches_building_by_code(self, mock_get_json, api):
        """Should fetch building by building code."""
        mock_get_json.return_value = {"code": "B123", "name": "Building"}

        with patch.object(api, 'fetch_staircases_for_building', return_value=[]):
            result = api.fetch_building("B123", "Övrigt")

        mock_get_json.assert_called_once()
        assert "buildings/by-building-code/B123" in mock_get_json.call_args[0][0]

    @patch.object(CoreApi, '_get_json')
    def test_returns_none_when_building_not_found(self, mock_get_json, api):
        """Should return None when building is not found."""
        mock_get_json.return_value = None

        result = api.fetch_building("B999", "Övrigt")

        assert result is None

    @patch.object(CoreApi, '_get_json')
    def test_only_a_404_is_a_missing_building(self, mock_get_json, api):
        """An unknown building code is no result; any other failure raises."""
        mock_get_json.side_effect = http_error(404)
        assert api.fetch_building("B999", "Byggnad") is None

        mock_get_json.side_effect = http_error(500)
        with pytest.raises(requests.HTTPError):
            api.fetch_building("B999", "Byggnad")

        mock_get_json.side_effect = requests.ConnectionError()
        with pytest.raises(requests.ConnectionError):
            api.fetch_building("B999", "Byggnad")

    @patch.object(CoreApi, '_get_json')
    @patch.object(CoreApi, 'fetch_maintenance_units_for_building')
    @patch.object(CoreApi, 'filter_maintenance_units_by_location_type')
    def test_fetches_maintenance_units_for_tvättstuga(
        self, mock_filter, mock_fetch_units, mock_get_json, api
    ):
        """Should fetch maintenance units when location_type is Tvättstuga."""
        mock_get_json.return_value = {"code": "B123"}
        mock_fetch_units.return_value = [{"type": "Tvättstuga"}]
        mock_filter.return_value = [{"type": "Tvättstuga"}]

        with patch.object(api, 'fetch_staircases_for_building', return_value=[]):
            result = api.fetch_building("B123", "Tvättstuga")

        mock_fetch_units.assert_called_once_with("B123")
        mock_filter.assert_called_once()
        assert "maintenance_units" in result

    @patch.object(CoreApi, '_get_json')
    @patch.object(CoreApi, 'fetch_staircases_for_building')
    def test_fetches_staircases_for_uppgång(
        self, mock_fetch_stairs, mock_get_json, api
    ):
        """Should fetch staircases when location_type is Uppgång."""
        mock_get_json.return_value = {"code": "B123"}
        mock_fetch_stairs.return_value = [{"code": "A"}, {"code": "B"}]

        result = api.fetch_building("B123", "Uppgång")

        mock_fetch_stairs.assert_called_once_with("B123")
        assert result["staircases"] == [{"code": "A"}, {"code": "B"}]

    @patch.object(CoreApi, '_get_json')
    def test_no_maintenance_units_for_other_types(self, mock_get_json, api):
        """Should not fetch maintenance units for other location types."""
        mock_get_json.return_value = {"code": "B123"}

        with patch.object(api, 'fetch_maintenance_units_for_building') as mock_fetch:
            with patch.object(api, 'fetch_staircases_for_building', return_value=[]):
                result = api.fetch_building("B123", "Övrigt")

        mock_fetch.assert_not_called()
        assert result["maintenance_units"] == []

    @patch.object(CoreApi, '_get_json')
    def test_no_staircases_for_other_types(self, mock_get_json, api):
        """Should not fetch staircases for other location types."""
        mock_get_json.return_value = {"code": "B123"}

        with patch.object(api, 'fetch_staircases_for_building') as mock_fetch, patch.object(
            api, 'fetch_maintenance_units_for_building', return_value=[]
        ):
            result = api.fetch_building("B123", "Tvättstuga")

        mock_fetch.assert_not_called()
        assert result["staircases"] == []


class TestFetchProperties:
    """Tests for fetch_properties method."""

    @patch.object(CoreApi, '_get_json')
    def test_searches_properties_by_name(self, mock_get_json, api):
        """Should search properties by name."""
        mock_get_json.return_value = [{"code": "P1", "name": "Property 1"}]

        with patch.object(api, 'fetch_buildings_for_property', return_value=[]):
            api.fetch_properties("Test Property", "Övrigt")

        mock_get_json.assert_called_once_with("/properties/search", params={"q": "Test Property"})

    @patch.object(CoreApi, '_get_json')
    @patch.object(CoreApi, 'fetch_buildings_for_property')
    def test_fetches_buildings_for_byggnad(
        self, mock_fetch_buildings, mock_get_json, api
    ):
        """Should fetch buildings when location_type is Byggnad."""
        mock_get_json.return_value = [{"code": "P1"}]
        mock_fetch_buildings.return_value = [{"code": "B1"}]

        result = api.fetch_properties("Test", "Byggnad")

        mock_fetch_buildings.assert_called_once_with("P1")
        assert result[0]["buildings"] == [{"code": "B1"}]

    @patch.object(CoreApi, '_get_json')
    @patch.object(CoreApi, 'fetch_maintenance_units')
    @patch.object(CoreApi, 'filter_maintenance_units_by_location_type')
    def test_fetches_maintenance_units_for_tvättstuga(
        self, mock_filter, mock_fetch_units, mock_get_json, api
    ):
        """Should fetch maintenance units when location_type is Tvättstuga."""
        mock_get_json.return_value = [{"code": "P1"}]
        mock_fetch_units.return_value = [{"type": "Tvättstuga"}]
        mock_filter.return_value = [{"type": "Tvättstuga"}]

        with patch.object(api, 'fetch_buildings_for_property', return_value=[]):
            result = api.fetch_properties("Test", "Tvättstuga")

        mock_fetch_units.assert_called_once_with("P1", "Tvättstuga")
        mock_filter.assert_called_once()

    @patch.object(CoreApi, '_get_json')
    def test_no_buildings_for_maintenance_unit_types(self, mock_get_json, api):
        """Should not fetch buildings for maintenance unit types."""
        mock_get_json.return_value = [{"code": "P1"}]

        with patch.object(api, 'fetch_buildings_for_property') as mock_fetch:
            with patch.object(api, 'fetch_maintenance_units', return_value=[]):
                api.fetch_properties("Test", "Tvättstuga")

        mock_fetch.assert_not_called()

    @patch.object(CoreApi, '_get_json')
    def test_handles_multiple_properties(self, mock_get_json, api):
        """Should process multiple properties."""
        mock_get_json.return_value = [
            {"code": "P1"},
            {"code": "P2"},
            {"code": "P3"}
        ]

        with patch.object(api, 'fetch_buildings_for_property', return_value=[]):
            result = api.fetch_properties("Test", "Byggnad")

        assert len(result) == 3
        assert result[0]["property"]["code"] == "P1"
        assert result[1]["property"]["code"] == "P2"
        assert result[2]["property"]["code"] == "P3"


class TestFetchFormData:
    """Tests for fetch_form_data method."""

    @patch.object(CoreApi, 'fetch_leases')
    @patch.object(CoreApi, 'fetch_residence')
    def test_fetches_residence_for_bostadskontrakt(
        self, mock_fetch_residence, mock_fetch_leases, api
    ):
        """Should fetch residence for Bostadskontrakt."""
        mock_fetch_leases.return_value = [{
            "type": "Bostadskontrakt",
            "rentalPropertyId": "R123"
        }]
        mock_fetch_residence.return_value = {
            "property": {"code": "P1"}
        }

        with patch.object(api, 'fetch_maintenance_units', return_value=[]):
            result = api.fetch_form_data("leaseId", "123", "Bostad")

        mock_fetch_residence.assert_called_once_with("R123")
        assert result[0]["rental_property"]["property"]["code"] == "P1"

    @patch.object(CoreApi, 'fetch_leases')
    @patch.object(CoreApi, 'fetch_residence')
    def test_fetches_residence_for_kooperativ_hyresrätt(
        self, mock_fetch_residence, mock_fetch_leases, api
    ):
        """Should fetch residence for Kooperativ hyresrätt."""
        mock_fetch_leases.return_value = [{
            "type": "Kooperativ hyresrätt",
            "rentalPropertyId": "R123"
        }]
        mock_fetch_residence.return_value = {
            "property": {"code": "P1"}
        }

        with patch.object(api, 'fetch_maintenance_units', return_value=[]):
            result = api.fetch_form_data("leaseId", "123", "Bostad")

        mock_fetch_residence.assert_called_once_with("R123")
        assert result[0]["rental_property"]["property"]["code"] == "P1"
        assert result[0]["parking_space"] is None
        assert result[0]["facility"] is None

    @patch.object(CoreApi, 'fetch_leases')
    @patch.object(CoreApi, 'fetch_parking_space')
    def test_fetches_parking_space_for_p_platskontrakt(
        self, mock_fetch_parking, mock_fetch_leases, api
    ):
        """Should fetch parking space for P-Platskontrakt."""
        mock_fetch_leases.return_value = [{
            "type": "P-Platskontrakt",
            "rentalPropertyId": "P123"
        }]
        mock_fetch_parking.return_value = {
            "parkingId": "P123"
        }

        result = api.fetch_form_data("leaseId", "123", "Bilplats")

        mock_fetch_parking.assert_called_with("P123")

    @patch.object(CoreApi, 'fetch_leases')
    @patch.object(CoreApi, 'fetch_facility')
    def test_fetches_facility_for_lokalkontrakt(
        self, mock_fetch_facility, mock_fetch_leases, api
    ):
        """Should fetch facility for Lokalkontrakt."""
        mock_fetch_leases.return_value = [{
            "type": "Lokalkontrakt",
            "rentalPropertyId": "L123"
        }]
        mock_fetch_facility.return_value = {
            "property": {"code": "P1"}
        }

        with patch.object(api, 'fetch_maintenance_units', return_value=[]):
            result = api.fetch_form_data("leaseId", "123", "Lokal")

        mock_fetch_facility.assert_called_with("L123")

    @patch.object(CoreApi, 'fetch_leases')
    @patch.object(CoreApi, 'fetch_residence')
    @patch.object(CoreApi, 'fetch_maintenance_units_for_object')
    def test_fetches_maintenance_units_for_bostadskontrakt_with_tvättstuga(
        self, mock_fetch_units, mock_fetch_residence, mock_fetch_leases, api
    ):
        """Should fetch maintenance units per rental object (not per property) for Bostadskontrakt."""
        mock_fetch_leases.return_value = [{
            "type": "Bostadskontrakt",
            "rentalPropertyId": "R123"
        }]
        mock_fetch_residence.return_value = {
            "property": {"code": "P1"}
        }
        mock_fetch_units.return_value = [{"type": "Tvättstuga", "serves_rental_object": True}]

        result = api.fetch_form_data("leaseId", "123", "Tvättstuga")

        mock_fetch_units.assert_called_once_with("R123", "P1", "Tvättstuga")
        assert result[0]["maintenance_units"] == [
            {"type": "Tvättstuga", "serves_rental_object": True}
        ]

    @patch.object(CoreApi, 'fetch_leases')
    @patch.object(CoreApi, 'fetch_residence')
    @patch.object(CoreApi, 'fetch_maintenance_units_for_object')
    def test_fetches_maintenance_units_for_kooperativ_hyresrätt_with_tvättstuga(
        self, mock_fetch_units, mock_fetch_residence, mock_fetch_leases, api
    ):
        """Should fetch maintenance units per rental object for Kooperativ hyresrätt."""
        mock_fetch_leases.return_value = [{
            "type": "Kooperativ hyresrätt",
            "rentalPropertyId": "R123"
        }]
        mock_fetch_residence.return_value = {
            "property": {"code": "P1"}
        }
        mock_fetch_units.return_value = [{"type": "Tvättstuga"}]

        result = api.fetch_form_data("leaseId", "123", "Tvättstuga")

        mock_fetch_units.assert_called_once_with("R123", "P1", "Tvättstuga")
        assert result[0]["maintenance_units"] == [{"type": "Tvättstuga"}]

    @patch.object(CoreApi, 'fetch_leases')
    @patch.object(CoreApi, 'fetch_residence')
    @patch.object(CoreApi, 'fetch_maintenance_units_for_object')
    def test_renewed_contract_fetches_units_once_per_object(
        self, mock_fetch_units, mock_fetch_residence, mock_fetch_leases, api
    ):
        """Two leases on one apartment: one unit lookup, both items carry it."""
        mock_fetch_leases.return_value = [
            {"type": "Bostadskontrakt", "rentalPropertyId": "R123", "leaseId": "OLD"},
            {"type": "Bostadskontrakt", "rentalPropertyId": "R123", "leaseId": "NEW"},
        ]
        mock_fetch_residence.return_value = {"property": {"code": "P1"}}
        mock_fetch_units.return_value = [{"type": "Tvättstuga"}]

        result = api.fetch_form_data("contactCode", "P060004", "Tvättstuga")

        mock_fetch_units.assert_called_once_with("R123", "P1", "Tvättstuga")
        assert len(result) == 2
        assert all(item["maintenance_units"] == [{"type": "Tvättstuga"}] for item in result)

    @patch.object(CoreApi, 'fetch_leases')
    @patch.object(CoreApi, 'fetch_residence')
    @patch.object(CoreApi, 'fetch_maintenance_units_for_object')
    def test_no_maintenance_units_for_lägenhet(
        self, mock_fetch_units, mock_fetch_residence, mock_fetch_leases, api
    ):
        """Should not fetch maintenance units when the space is the apartment itself."""
        mock_fetch_leases.return_value = [{
            "type": "Bostadskontrakt",
            "rentalPropertyId": "R123"
        }]
        mock_fetch_residence.return_value = {"property": {"code": "P1"}}

        result = api.fetch_form_data("leaseId", "123", "Lägenhet")

        mock_fetch_units.assert_not_called()
        assert result[0]["maintenance_units"] == []

    @patch.object(CoreApi, 'fetch_leases')
    @patch.object(CoreApi, 'fetch_residence')
    @patch.object(CoreApi, 'fetch_maintenance_units_for_object')
    def test_rental_object_search_without_lease_uses_search_value_as_rental_id(
        self, mock_fetch_units, mock_fetch_residence, mock_fetch_leases, api
    ):
        """Hyresobjekt search on a vacant apartment: the search value IS the rental id."""
        mock_fetch_leases.return_value = []
        mock_fetch_residence.return_value = {"property": {"code": "P1"}}
        mock_fetch_units.return_value = [{"type": "Tvättstuga"}]

        result = api.fetch_form_data("rentalObjectId", "705-010-04-0101", "Tvättstuga")

        mock_fetch_units.assert_called_once_with("705-010-04-0101", "P1", "Tvättstuga")
        assert result[0]["maintenance_units"] == [{"type": "Tvättstuga"}]

    @patch.object(CoreApi, 'fetch_leases')
    @patch.object(CoreApi, 'fetch_facility')
    @patch.object(CoreApi, 'fetch_maintenance_units')
    @patch.object(CoreApi, 'fetch_maintenance_units_for_object')
    def test_lokalkontrakt_gets_property_units_without_serving_lookup(
        self, mock_for_object, mock_for_property, mock_fetch_facility, mock_fetch_leases, api
    ):
        """baxyk only links apartments: a facility lease keeps the property-wide fetch."""
        mock_fetch_leases.return_value = [{
            "type": "Lokalkontrakt",
            "rentalPropertyId": "L123"
        }]
        mock_fetch_facility.return_value = {"property": {"code": "P1"}}
        mock_for_property.return_value = [{"type": "Tvättstuga"}]

        result = api.fetch_form_data("leaseId", "123", "Tvättstuga")

        mock_for_object.assert_not_called()
        mock_for_property.assert_called_once_with("P1", "Tvättstuga")
        assert result[0]["maintenance_units"] == [{"type": "Tvättstuga"}]

    @patch.object(CoreApi, 'fetch_leases')
    @patch.object(CoreApi, 'fetch_parking_space')
    def test_no_maintenance_units_for_p_platskontrakt(
        self, mock_fetch_parking, mock_fetch_leases, api
    ):
        """Should not fetch maintenance units for P-Platskontrakt."""
        mock_fetch_leases.return_value = [{
            "type": "P-Platskontrakt",
            "rentalPropertyId": "P123"
        }]
        mock_fetch_parking.return_value = {"parkingId": "P123"}

        with patch.object(api, 'fetch_maintenance_units_for_object') as mock_fetch_units:
            result = api.fetch_form_data("leaseId", "123", "Bilplats")

        mock_fetch_units.assert_not_called()
        assert result[0]["maintenance_units"] == []

    @patch.object(CoreApi, 'fetch_leases')
    def test_returns_none_when_no_leases(self, mock_fetch_leases, api):
        """Should return None when no leases found."""
        mock_fetch_leases.return_value = []

        result = api.fetch_form_data("leaseId", "999", "Bostad")

        assert result is None

    @patch.object(CoreApi, 'fetch_leases')
    @patch.object(CoreApi, 'fetch_residence')
    def test_handles_multiple_leases(
        self, mock_fetch_residence, mock_fetch_leases, api
    ):
        """Should process multiple leases."""
        mock_fetch_leases.return_value = [
            {"type": "Bostadskontrakt", "rentalPropertyId": "R1"},
            {"type": "Bostadskontrakt", "rentalPropertyId": "R2"}
        ]
        mock_fetch_residence.side_effect = [
            {"property": {"code": "P1"}},  # R1
            {"property": {"code": "P2"}},  # R2
        ]

        with patch.object(api, 'fetch_maintenance_units', return_value=[]):
            result = api.fetch_form_data("leaseId", "123", "Bostad")

        assert len(result) == 2
        assert result[0]["rental_property"]["property"]["code"] == "P1"
        assert result[1]["rental_property"]["property"]["code"] == "P2"

    @patch.object(CoreApi, 'fetch_leases')
    def test_skips_unknown_lease_types(self, mock_fetch_leases, api):
        """Should skip leases with unknown types."""
        mock_fetch_leases.return_value = [
            {"type": "UnknownType", "rentalPropertyId": "U1"}
        ]

        result = api.fetch_form_data("leaseId", "123", "Bostad")

        assert result == []

    @patch.object(CoreApi, 'fetch_leases')
    @patch.object(CoreApi, 'fetch_residence')
    def test_handles_whitespace_in_lease_type(
        self, mock_fetch_residence, mock_fetch_leases, api
    ):
        """Should handle whitespace in lease type."""
        mock_fetch_leases.return_value = [{
            "type": " Bostadskontrakt ",
            "rentalPropertyId": "R123"
        }]
        mock_fetch_residence.return_value = {
            "property": {"code": "P1"}
        }

        with patch.object(api, 'fetch_maintenance_units', return_value=[]):
            result = api.fetch_form_data("leaseId", "123", "Bostad")

        assert len(result) == 1

    @patch.object(CoreApi, 'fetch_leases')
    def test_raises_and_logs_on_exception(self, mock_fetch_leases, api):
        """Should log and re-raise exceptions."""
        mock_fetch_leases.side_effect = Exception("Test error")

        with pytest.raises(Exception) as exc_info:
            api.fetch_form_data("leaseId", "123", "Bostad")

        assert str(exc_info.value) == "Test error"

    @patch.object(CoreApi, 'fetch_leases', return_value=[])
    @patch.object(CoreApi, 'fetch_residence')
    def test_vacant_residence_lookup_tells_a_miss_from_a_failure(
        self, mock_fetch_residence, mock_fetch_leases, api
    ):
        """A 404 for the rental id is no result; an unreachable core raises."""
        mock_fetch_residence.side_effect = http_error(404)
        assert api.fetch_form_data(
            "rentalObjectId", "705-010-04-0101", "Lägenhet"
        ) is None

        mock_fetch_residence.side_effect = requests.ConnectionError()
        with pytest.raises(requests.ConnectionError):
            api.fetch_form_data("rentalObjectId", "705-010-04-0101", "Lägenhet")

    @patch.object(CoreApi, 'fetch_leases', return_value=[])
    @patch.object(CoreApi, 'fetch_residence')
    def test_unknown_residence_id_answered_with_500_is_a_miss(
        self, mock_fetch_residence, mock_fetch_leases, api
    ):
        """Core answers 500, not 404, for a residence id it doesn't know."""
        mock_fetch_residence.side_effect = http_error(500)
        assert api.fetch_form_data(
            "rentalObjectId", "705-010-04-9999", "Lägenhet"
        ) is None

        mock_fetch_residence.side_effect = http_error(503)
        with pytest.raises(requests.HTTPError):
            api.fetch_form_data("rentalObjectId", "705-010-04-9999", "Lägenhet")

    @patch.object(CoreApi, 'fetch_leases', return_value=[])
    @patch.object(CoreApi, 'fetch_residence', return_value={"property": {"code": "P1"}})
    @patch.object(CoreApi, 'fetch_maintenance_units_for_object')
    def test_failed_units_of_a_vacant_residence_raise(
        self, mock_fetch_units, mock_fetch_residence, mock_fetch_leases, api
    ):
        mock_fetch_units.side_effect = http_error(500)

        with pytest.raises(requests.HTTPError):
            api.fetch_form_data("rentalObjectId", "705-010-04-0101", "Tvättstuga")

    @patch.object(CoreApi, 'fetch_leases', return_value=[])
    @patch.object(CoreApi, 'fetch_parking_space')
    def test_failed_vacant_parking_space_lookup_raises(
        self, mock_fetch_parking, mock_fetch_leases, api
    ):
        mock_fetch_parking.side_effect = http_error(500)

        with pytest.raises(requests.HTTPError):
            api.fetch_form_data("rentalObjectId", "705-010-04-0101", "Bilplats")

    @patch.object(CoreApi, 'fetch_leases', return_value=[])
    @patch.object(CoreApi, 'fetch_facility')
    def test_failed_vacant_facility_lookup_raises(
        self, mock_fetch_facility, mock_fetch_leases, api
    ):
        mock_fetch_facility.side_effect = requests.Timeout()

        with pytest.raises(requests.Timeout):
            api.fetch_form_data("rentalObjectId", "705-010-04-0101", "Lokal")

    @patch.object(CoreApi, 'fetch_leases')
    @patch.object(CoreApi, 'fetch_residence')
    def test_object_of_a_lease_tells_a_miss_from_a_failure(
        self, mock_fetch_residence, mock_fetch_leases, api
    ):
        """A lease whose object is unknown is skipped; when the object can't be
        fetched and nothing else was built, the search fails."""
        mock_fetch_leases.return_value = [
            {"type": "Bostadskontrakt", "rentalPropertyId": "R1"}
        ]
        mock_fetch_residence.side_effect = http_error(404)
        assert api.fetch_form_data("leaseId", "123", "Lägenhet") == []

        mock_fetch_residence.side_effect = requests.ConnectionError()
        with pytest.raises(requests.ConnectionError):
            api.fetch_form_data("leaseId", "123", "Lägenhet")

    @patch.object(CoreApi, 'fetch_leases')
    @patch.object(CoreApi, 'fetch_residence')
    def test_failed_object_fetches_raise_only_when_nothing_was_built(
        self, mock_fetch_residence, mock_fetch_leases, api
    ):
        mock_fetch_leases.return_value = [
            {"type": "Bostadskontrakt", "rentalPropertyId": "R1"},
            {"type": "Bostadskontrakt", "rentalPropertyId": "R2"},
        ]
        mock_fetch_residence.side_effect = [
            requests.ConnectionError(),
            {"property": {"code": "P2"}},
        ]
        result = api.fetch_form_data("leaseId", "123", "Lägenhet")
        assert [item["rental_id"] for item in result] == ["R2"]

        mock_fetch_residence.side_effect = requests.ConnectionError()
        with pytest.raises(requests.ConnectionError):
            api.fetch_form_data("leaseId", "123", "Lägenhet")


class TestParallelGetJson:
    """Tests for parallel_get_json (concurrent OneCore fan-out)."""

    def _resp(self, content):
        r = Mock()
        r.json.return_value = {"content": content}
        r.raise_for_status.return_value = None
        return r

    def test_empty_urls_returns_empty(self, api):
        """No URLs -> no work, empty list."""
        assert api.parallel_get_json([]) == []

    def test_returns_results_in_input_order(self, api):
        """Results align with the input path order."""
        with patch('core_api.requests.get') as mock_get:
            mock_get.side_effect = lambda url, **kwargs: self._resp(url)
            result = api.parallel_get_json(["/a", "/b", "/c"])

        # base_url from mock_env fixture is https://api.example.com
        assert result == [
            "https://api.example.com/a",
            "https://api.example.com/b",
            "https://api.example.com/c",
        ]

    def test_per_path_error_becomes_none(self, api):
        """A failing path yields None without failing the batch."""
        def _side_effect(url, **kwargs):
            if url.endswith("/bad"):
                raise requests.HTTPError("500")
            return self._resp("ok")

        with patch('core_api.requests.get', side_effect=_side_effect):
            result = api.parallel_get_json(["/good", "/bad"])

        assert result == ["ok", None]

    def test_falls_back_to_serial_without_token(self, mock_env):
        """With no token, uses the serial _get_json path."""
        with patch('core_api.CoreApi._get_auth_token'):
            api = CoreApi(mock_env)
        # Drop the token so the threaded precondition fails
        mock_env["ir.config_parameter"].sudo().set_param("onecore_api_token", None)

        with patch.object(api, '_get_json', side_effect=lambda url: f"serial:{url}") as mock_serial:
            result = api.parallel_get_json(["/x", "/y"])

        assert result == ["serial:/x", "serial:/y"]
        assert mock_serial.call_count == 2


class TestManagementAreaEndpoints:
    """MIM-1967: property -> kvv area -> cost center (distrikt) lookups."""

    @staticmethod
    def _response(status_code, content=None):
        response = Mock()
        response.status_code = status_code
        response.json.return_value = {"content": content}
        return response

    @pytest.mark.parametrize(
        "kwargs, expected_params",
        [
            ({"rental_id": "705-022-04-0201"}, {"rentalId": "705-022-04-0201"}),
            ({"building_code": "22 01-01"}, {"buildingCode": "22 01-01"}),
            ({"property_code": "2201"}, {"propertyCode": "2201"}),
        ],
    )
    def test_fetch_kvv_area_for_location_sends_one_key(self, api, kwargs, expected_params):
        """MIM-1997: GET /kvv-areas/resolve takes exactly one location key and
        honours building-level exceptions on split properties."""
        payload = {"kvvArea": {"code": "61141"}, "costCenter": {"code": "61140"}}
        with patch.object(api, "request", return_value=self._response(200, payload)) as mock_request:
            result = api.fetch_kvv_area_for_location(timeout=5, **kwargs)

        mock_request.assert_called_once_with(
            "GET", "/kvv-areas/resolve", params=expected_params, timeout=5
        )
        assert result == payload

    def test_fetch_kvv_area_for_location_requires_exactly_one_key(self, api):
        with patch.object(api, "request") as mock_request:
            with pytest.raises(ValueError):
                api.fetch_kvv_area_for_location()
            with pytest.raises(ValueError):
                api.fetch_kvv_area_for_location(rental_id="705-1", property_code="2201")
        mock_request.assert_not_called()

    def test_fetch_kvv_area_for_location_404_is_none(self, api):
        """Unlinked location: OneCore answers 404 -> no district, no error."""
        response = self._response(404)
        response.raise_for_status.side_effect = AssertionError("must not be called")
        with patch.object(api, "request", return_value=response):
            assert api.fetch_kvv_area_for_location(property_code="2201") is None

    def test_fetch_kvv_area_for_location_404_without_json_raises(self, api):
        """A core that does not know the route answers Koa's text/plain 404.
        Treating that as "no district" would stamp the request as looked up and
        exclude it from the backfill forever, so it has to stay an error."""
        response = self._response(404)
        response.json.side_effect = ValueError("no json")
        response.raise_for_status.side_effect = requests.HTTPError("404")
        with patch.object(api, "request", return_value=response):
            with pytest.raises(requests.HTTPError):
                api.fetch_kvv_area_for_location(rental_id="705-1")

    def test_fetch_kvv_area_for_location_raises_on_other_errors(self, api):
        response = self._response(500)
        response.raise_for_status.side_effect = requests.HTTPError("500")
        with patch.object(api, "request", return_value=response):
            with pytest.raises(requests.HTTPError):
                api.fetch_kvv_area_for_location(rental_id="705-1")

    def test_fetch_cost_centers(self, api):
        with patch.object(api, "_get_json", return_value=[{"id": 4}]) as mock_get_json:
            assert api.fetch_cost_centers() == [{"id": 4}]
        mock_get_json.assert_called_once_with("/cost-centers")

    def test_fetch_property_tree_for_cost_center(self, api):
        """MIM-1997: the backfill walks the object-level tree, which is cached
        per cost center in the property service and split-property aware."""
        with patch.object(api, "_get_json", return_value={"groups": []}) as mock_get_json:
            assert api.fetch_property_tree_for_cost_center("a/b", timeout=30) == {
                "groups": []
            }
        mock_get_json.assert_called_once_with(
            "/property-tree",
            params={"groupBy": "costCenter", "rootId": "a/b", "includeObjects": "true"},
            timeout=30,
        )

    def test_fetch_cost_center_tree_quotes_id(self, api):
        with patch.object(api, "_get_json", return_value={"kvvAreas": []}) as mock_get_json:
            assert api.fetch_cost_center_tree("a/b") == {"kvvAreas": []}
        mock_get_json.assert_called_once_with("/cost-centers/a%2Fb/tree")


class TestFetchPestBlockedRentalIds:
    """GET /residences/rental-blocks/rental-ids — the bulk pest lookup."""

    def test_builds_url_with_reason_and_active(self, api):
        with patch.object(CoreApi, "_get_json") as get_json:
            get_json.return_value = ["705-022-04-0201"]
            result = api.fetch_pest_blocked_rental_ids(timeout=15)

        assert result == ["705-022-04-0201"]
        get_json.assert_called_once_with(
            "/residences/rental-blocks/rental-ids?blockReason=SKADEDJUR&active=true",
            timeout=15,
        )

    def test_reason_is_url_encoded(self, api):
        with patch.object(CoreApi, "_get_json") as get_json:
            get_json.return_value = []
            api.fetch_pest_blocked_rental_ids(block_reason="A B")

        assert "blockReason=A+B" in get_json.call_args[0][0]


class TestFetchBlockReasonCaptions:
    """GET /residences/block-reasons — guards against a caption rename."""

    def test_returns_captions(self, api):
        with patch.object(CoreApi, "_get_json") as get_json:
            get_json.return_value = [
                {"id": "1", "caption": "SKADEDJUR"},
                {"id": "2", "caption": "RENOVERING"},
            ]
            assert api.fetch_block_reason_captions() == [
                "SKADEDJUR",
                "RENOVERING",
            ]

    def test_skips_entries_without_caption(self, api):
        with patch.object(CoreApi, "_get_json") as get_json:
            get_json.return_value = [{"id": "1"}, {"id": "2", "caption": "X"}]
            assert api.fetch_block_reason_captions() == ["X"]

    def test_none_content_is_empty(self, api):
        with patch.object(CoreApi, "_get_json") as get_json:
            get_json.return_value = None
            assert api.fetch_block_reason_captions() == []


class TestFetchContactsBatch:
    """GET /v1/contacts/batch — repeated ?code= params."""

    def test_repeats_the_code_param(self, api):
        with patch.object(CoreApi, "_get_json") as get_json:
            get_json.return_value = [{"contactCode": "P1"}]
            result = api.fetch_contacts_batch(["P1", "P2"], timeout=15)

        assert result == [{"contactCode": "P1"}]
        get_json.assert_called_once_with(
            "/v1/contacts/batch?code=P1&code=P2", timeout=15
        )

    def test_empty_codes_does_not_call_onecore(self, api):
        with patch.object(CoreApi, "_get_json") as get_json:
            assert api.fetch_contacts_batch([]) == []
            get_json.assert_not_called()


class TestFetchLeasesBatch:
    """POST /leases/batch — bulk lease lookup by lease id, in a request body
    rather than query params: lease ids are unbounded in number and a URL
    can't safely carry hundreds of them."""

    def test_posts_the_lease_ids(self, api):
        with patch.object(CoreApi, "request") as request:
            request.return_value.json.return_value = {
                "content": [{"leaseId": "1"}]
            }
            result = api.fetch_leases_batch(["1", "2"], timeout=15)

        assert result == [{"leaseId": "1"}]
        request.assert_called_once_with(
            "POST", "/leases/batch", json={"leaseIds": ["1", "2"]}, timeout=15
        )

    def test_empty_lease_ids_does_not_call_onecore(self, api):
        with patch.object(CoreApi, "request") as request:
            assert api.fetch_leases_batch([]) == []
            request.assert_not_called()
