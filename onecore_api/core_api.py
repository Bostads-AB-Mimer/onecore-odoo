import requests
import logging
import urllib.parse
import json

from concurrent.futures import ThreadPoolExecutor

_logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT = 15  # seconds; callers can override per request
# Cap on concurrent outbound HTTP calls to OneCore when fanning out (e.g.
# fetching components for every room of an apartment).
_PARALLEL_GET_MAX_WORKERS = 8
# (connect, read) timeout for each parallel call — without it a single hung
# OneCore call would block its worker thread and stall the whole wave.
_PARALLEL_GET_TIMEOUT = (5, 30)

# Endpoints that answer "which leases match this identifier".
LEASE_PATHS = {
    "leaseId": "/leases",
    "rentalObjectId": "/leases/by-rental-object-code",
    "contactCode": "/leases/by-contact-code",
    "pnr": "/leases/by-pnr",
}

# The rental object endpoint of a core without /leases/by-rental-object-code.
LEGACY_RENTAL_OBJECT_LEASE_PATH = "/leases/by-rental-property-id"

# OneCore's LeaseStatus enum names, in the order of their numeric values.
ONECORE_LEASE_STATUSES = (
    "Current",
    "Upcoming",
    "AboutToEnd",
    "Ended",
    "PreliminaryTerminated",
    "PendingSignature",
    "NotSent",
)

# An ended lease: by name, or by the number a core without
# /leases/by-rental-object-code passes through from Xpand on some routes.
ENDED_LEASE_STATUSES = ("Ended", 3)

# The statuses the search endpoints are asked for: every one but "ended", as
# spelled in core's GetLeasesStatusSchema. The rental object endpoint ignores
# the filter, so ended leases are also dropped from the answer.
OPEN_LEASE_STATUS_FILTER = (
    "current,upcoming,about-to-end,preliminary-terminated,pending-signature,not-sent"
)

class TokenFetchError(requests.HTTPError):
    """OneCore refused to issue a token, so no call can be made."""


def is_not_found(err):
    """True when OneCore answered "no such record" (404) rather than failing.

    Only a lookup of one record answers 404 for a miss; a search answers an
    empty list, so a 404 from a search means the call itself failed.
    """
    response = getattr(err, "response", None)
    return getattr(response, "status_code", None) == 404


# Which kind of rental object a contract points at. Single source of truth, also
# used by the direct lookups in onecore_maintenance_extension.
LEASE_TYPE_TO_OBJECT_KIND = {
    "Bostadskontrakt": "residence",
    "Kooperativ hyresrätt": "residence",
    "P-Platskontrakt": "parking",
    "Garagekontrakt": "parking",
    "Lokalkontrakt": "facility",
}

# The CoreApi method that fetches each object kind by rental id.
OBJECT_KIND_FETCHERS = {
    "residence": "fetch_residence",
    "parking": "fetch_parking_space",
    "facility": "fetch_facility",
}

# The form item key that holds each object kind's payload.
FORM_ITEM_OBJECT_KEYS = {
    "residence": "rental_property",
    "parking": "parking_space",
    "facility": "facility",
}

# Object kinds whose objects can HAVE maintenance units attached.
KINDS_WITH_MAINTENANCE_UNITS = ("residence", "facility")

# Space captions that ARE maintenance units (what the user picked as utrymme).
MAINTENANCE_UNIT_TYPES = ["Tvättstuga", "Miljöbod", "Lekplats"]


def build_form_item(lease, kind, obj, maintenance_units=None, rental_id=None):
    """The per-contract payload shape the space-type handlers consume.

    ``kind`` is one of :data:`OBJECT_KIND_FETCHERS`; ``lease`` may be None for an
    object with no contract, in which case ``rental_id`` has to be passed: it is
    the id the object was fetched by, and the only identifier available for every
    object kind (the parking and facility payloads do not carry one).
    """
    item = {
        "lease": lease,
        "rental_id": rental_id or (lease or {}).get("rentalPropertyId"),
        "maintenance_units": maintenance_units or [],
    }
    for object_kind, key in FORM_ITEM_OBJECT_KEYS.items():
        item[key] = obj if kind == object_kind else None
    return item


class CoreApi:
    def __init__(self, env):
        self.env = env
        if self._get_persisted_token() is None:
            self._get_auth_token()

    def _get_env_value(self, key):
        return self.env["ir.config_parameter"].sudo().get_param(key, default=None)

    def _get_persisted_token(self):
        return self._get_env_value("onecore_api_token")

    def _persist_token(self, token):
        self.env["ir.config_parameter"].sudo().set_param("onecore_api_token", token)

    def _get_auth_token(self):
        body = {
            "username": self._get_env_value("onecore_username"),
            "password": self._get_env_value("onecore_password"),
        }
        base_url = self._get_env_value("onecore_base_url")
        response = requests.post(
            f"{base_url}/auth/generateToken", json=body, timeout=DEFAULT_TIMEOUT
        )

        if response.status_code == 200:
            new_token = response.json().get("token")
            self._persist_token(new_token)
            return new_token
        else:
            try:
                response.raise_for_status()
            except requests.HTTPError as err:
                raise TokenFetchError(str(err), response=response) from err

    def request(self, method, url, **kwargs):
        kwargs.setdefault("timeout", DEFAULT_TIMEOUT)
        token = self._get_persisted_token()
        base_url = self._get_env_value("onecore_base_url")
        full_url = f"{base_url}{url}"
        headers = {"Authorization": f"Bearer {token}"}

        response = requests.request(method, full_url, headers=headers, **kwargs)
        if response.status_code == 401:
            new_token = self._get_auth_token()
            headers["Authorization"] = f"Bearer {new_token}"
            response = requests.request(method, full_url, headers=headers, **kwargs)

            if response.status_code == 401:
                _logger.error(
                    "Unauthorized request after token refresh: %s", response.text
                )
                response.raise_for_status()

        return response

    def _get_json(self, url, **kwargs):
        response = self.request("GET", url, **kwargs)
        response.raise_for_status()
        return response.json().get("content")

    def parallel_get_json(self, urls):
        """Fetch several GET endpoints concurrently and return their ``content``.

        Pure outbound HTTP: the auth token and base URL are read ONCE here on
        the calling (main) thread, then each request runs in a worker thread
        that only touches the captured strings + ``requests`` — never
        ``self.env``/the ORM (not thread-safe).

        Args:
            urls: list of path strings (same form as ``_get_json``).

        Returns:
            list aligned with ``urls``; each item is the parsed ``content`` on
            success or ``None`` on any error (logged). Falls back to serial
            ``_get_json`` if the prerequisites for threading aren't met.
        """
        if not urls:
            return []

        token = self._get_persisted_token()
        base_url = self._get_env_value("onecore_base_url")

        # Without a token/base_url we can't do the pure-HTTP threaded path;
        # fall back to the serial (ORM-aware, token-refreshing) client.
        if not token or not base_url:
            return self._serial_get_json_safe(urls)

        headers = {"Authorization": f"Bearer {token}"}

        def _fetch(path):
            # Runs in a worker thread — no self.env access here.
            try:
                response = requests.get(
                    f"{base_url}{path}",
                    headers=headers,
                    timeout=_PARALLEL_GET_TIMEOUT,
                )
                response.raise_for_status()
                return response.json().get("content")
            except Exception as err:
                _logger.warning("parallel_get_json failed for %s: %s", path, err)
                return None

        try:
            max_workers = min(_PARALLEL_GET_MAX_WORKERS, len(urls))
            with ThreadPoolExecutor(max_workers=max_workers) as executor:
                # executor.map preserves input order.
                return list(executor.map(_fetch, urls))
        except Exception as err:
            _logger.warning("parallel_get_json pool failed, falling back to serial: %s", err)
            return self._serial_get_json_safe(urls)

    def _serial_get_json_safe(self, urls):
        """Serial fallback for parallel_get_json: same shape (None on error)."""
        results = []
        for url in urls:
            try:
                results.append(self._get_json(url))
            except Exception as err:
                _logger.warning("parallel_get_json (serial) failed for %s: %s", url, err)
                results.append(None)
        return results

    def _fetch_leases_raw(self, identifier, value):
        """The lease payload in the shape OneCore returns it.

        The search endpoints answer with a list, but ``/leases/{leaseId}`` answers
        with a single lease object. Callers that care about that distinction — see
        ``fetch_leases`` — need the raw shape. A search list holds open leases
        only; the single lease is returned whatever its status.
        """
        if identifier not in LEASE_PATHS:
            raise OneCoreException(f"Ogiltig söktyp: {identifier}")

        is_search = identifier != "leaseId"
        params = {"includeContacts": "true"}
        if is_search:
            # status for core with /leases/by-rental-object-code,
            # includeUpcomingLeases for core without it.
            params["status"] = OPEN_LEASE_STATUS_FILTER
            params["includeUpcomingLeases"] = "true"

        quoted_value = urllib.parse.quote(str(value), safe="")
        try:
            content = self._get_json(
                f"{LEASE_PATHS[identifier]}/{quoted_value}", params=params
            )
        except requests.HTTPError as err:
            # A search answers an empty list for a miss, so a 404 from the
            # rental object endpoint means this core doesn't have it yet.
            if identifier != "rentalObjectId" or not is_not_found(err):
                raise
            content = self._get_json(
                f"{LEGACY_RENTAL_OBJECT_LEASE_PATH}/{quoted_value}", params=params
            )
        if is_search and isinstance(content, list):
            content = [
                lease
                for lease in content
                if not (
                    isinstance(lease, dict)
                    and lease.get("status") in ENDED_LEASE_STATUSES
                )
            ]
        return content

    def fetch_leases_unfiltered(self, identifier, value):
        """Leases for an identifier WITHOUT location-type filtering.

        Used by the direct lookups (MIM-1841): there the object/contact must
        resolve regardless of contract type, so this deliberately skips
        ``filter_lease_on_location_type``. Ended leases are still dropped from a
        search, as in every lookup (see ``_fetch_leases_raw``). Each lease dict
        may carry a ``tenants`` list; returns an empty list when there is no
        content.
        """
        content = self._fetch_leases_raw(identifier, value)
        if content is None:
            return []
        return content if isinstance(content, list) else [content]

    def fetch_leases(self, identifier, value, location_type):
        try:
            # Deliberately the raw payload, not fetch_leases_unfiltered: a single
            # lease object (from /leases/{leaseId}) must reach the filter unwrapped
            # so it passes through untouched. Wrapping it in a list first would let
            # the filter drop every contract type but Bostadskontrakt.
            content = self._fetch_leases_raw(identifier, value)

            # If no content returned, return empty list.
            if not content:
                return []

            # Filter response on space caption if needed
            filtered_content = self.filter_lease_on_location_type(
                content, location_type
            )

            # If filter returned None or empty, return empty list.
            if filtered_content is None:
                return []

            return (
                filtered_content
                if isinstance(filtered_content, list)
                else [filtered_content]
            )

        except requests.HTTPError as http_err:
            # OneCore answers 404 for an unknown lease id: no result, not a
            # failed call. The search endpoints answer an empty list instead,
            # so a 404 from them means the call itself failed.
            if identifier == "leaseId" and is_not_found(http_err):
                return []
            raise

    def filter_lease_on_location_type(self, data, location_type):
        """
        Filter leases based on location type.
        """

        # Handle case where data might not be a list or contain non-dict items
        if not isinstance(data, list):
            return data

        if location_type == "Bilplats":
            filtered_content = [
                item
                for item in data
                if isinstance(item, dict)
                and item.get("type", "").strip()
                in ("P-Platskontrakt", "Garagekontrakt")
            ]
            return filtered_content

        if location_type == "Lokal":
            filtered_content = [
                item
                for item in data
                if isinstance(item, dict)
                and item.get("type", "").strip() == "Lokalkontrakt"
            ]
            return filtered_content

        # Default to "Bostadskontrakt", fallback to "Kooperativ hyresrätt"
        filtered_content = [
            item
            for item in data
            if isinstance(item, dict)
            and item.get("type", "").strip() == "Bostadskontrakt"
        ]

        if not filtered_content:
            filtered_content = [
                item
                for item in data
                if isinstance(item, dict)
                and item.get("type", "").strip() == "Kooperativ hyresrätt"
            ]

        return filtered_content

    def fetch_residence(self, id, **kwargs):
        return self._get_json(
            f"/residences/by-rental-id/{urllib.parse.quote(str(id), safe='')}", **kwargs
        )

    def fetch_pest_blocked_rental_ids(self, block_reason="SKADEDJUR", **kwargs):
        """Every rental id carrying an active ``block_reason`` block.

        One call for the whole estate. The kanban badge must never cost an API
        call per card (MIM-1869), so the caller snapshots this set instead of
        asking per request.
        """
        query = urllib.parse.urlencode({"blockReason": block_reason, "active": "true"})
        return self._get_json(f"/residences/rental-blocks/rental-ids?{query}", **kwargs)

    def fetch_block_reason_captions(self, **kwargs):
        """Known block-reason captions.

        The pest lookup filters on a caption, so a rename in Xpand would return
        an empty set that is indistinguishable from "nothing is blocked".
        Callers check this list before believing an empty result.
        """
        content = self._get_json("/residences/block-reasons", **kwargs) or []
        return [item.get("caption") for item in content if item.get("caption")]

    def fetch_leases_batch(self, lease_ids, **kwargs):
        """Batch lease lookup by lease id via POST /leases/batch.

        A POST body, not query params: unlike a contact code batch, the
        number of leases in play (every open ärende's contract) is unbounded
        and a URL can't safely carry hundreds of ids.
        """
        if not lease_ids:
            return []
        response = self.request(
            "POST", "/leases/batch", json={"leaseIds": lease_ids}, **kwargs
        )
        response.raise_for_status()
        return response.json().get("content")

    def fetch_contacts_batch(self, contact_codes, **kwargs):
        """Lean batch contact lookup by contact code.

        Returns the ``content`` list; codes OneCore does not know are simply
        absent from it. Base contact columns only - no phone/email/address
        joins are requested.
        """
        if not contact_codes:
            return []
        query = urllib.parse.urlencode([("code", code) for code in contact_codes])
        return self._get_json(f"/v1/contacts/batch?{query}", **kwargs)

    # Fetch staircases for specified building code
    # Note: Fix the endpoint in OneCore so it follows the same naming structure?
    def fetch_staircases_for_building(self, code):
        return self._get_json(
            f"/staircases?buildingCode={urllib.parse.quote(str(code), safe='')}"
        )

    def fetch_building(self, id, location_type):
        try:
            building = self._get_json(
                f"/buildings/by-building-code/{urllib.parse.quote(str(id), safe='')}"
            )
        except requests.HTTPError as err:
            if not is_not_found(err):
                raise
            return None
        maintenance_unit_types = ["Tvättstuga", "Miljöbod", "Lekplats"]
        if building:
            maintenance_units = (
                self.fetch_maintenance_units_for_building(building["code"])
                if location_type in maintenance_unit_types
                else []
            )
            # Fetch staircases if location_type is 'Uppgång'
            staircases = (
                self.fetch_staircases_for_building(building["code"])
                if location_type == "Uppgång"
                else []
            )

            return {
                **building,
                "staircases": staircases,
                "maintenance_units": (
                    self.filter_maintenance_units_by_location_type(
                        maintenance_units, location_type
                    )
                    if maintenance_units
                    else []
                ),
            }
        return None

    def fetch_buildings_for_property(self, property_code):
        return self._get_json(
            f"/buildings/by-property-code/{urllib.parse.quote(str(property_code), safe='')}"
        )

    def fetch_properties(self, name, location_type):
        properties = self._get_json(f"/properties/search", params={"q": name})
        data = []

        maintenance_unit_types = ["Tvättstuga", "Miljöbod", "Lekplats"]
        building_types = ["Byggnad", "Övrigt"]

        for property in properties:
            buildings = (
                self.fetch_buildings_for_property(property["code"])
                if location_type in building_types
                else []
            )
            maintenance_units = (
                self.fetch_maintenance_units(property["code"], location_type)
                if location_type in maintenance_unit_types
                else []
            )

            data.append(
                {
                    "property": property,
                    "buildings": buildings,
                    "maintenance_units": (
                        self.filter_maintenance_units_by_location_type(
                            maintenance_units, location_type
                        )
                        if maintenance_units
                        else []
                    ),
                }
            )

        return data

    def fetch_maintenance_units_for_property(self, code):
        return self._get_json(
            f"/maintenance-units/by-property-code/{urllib.parse.quote(str(code), safe='')}"
        )

    def fetch_maintenance_units_for_building(self, code):
        return self._get_json(
            f"/maintenance-units/by-building-code/{urllib.parse.quote(str(code), safe='')}"
        )

    def fetch_maintenance_units(self, id, location_type):
        """Every maintenance unit of type ``location_type`` on property ``id``."""
        content = self._get_json(
            f"/maintenance-units/by-property-code/{urllib.parse.quote(str(id), safe='')}"
        )
        return self.filter_maintenance_units_by_location_type(content, location_type)

    def fetch_maintenance_units_for_rental_id(self, rental_id, location_type):
        """The maintenance units that SERVE rental object ``rental_id``.

        Backed by Xpand's residence -> unit relation (baxyk), so for a laundry
        room this is the one the tenant is actually assigned to, not every
        laundry room on the property. Empty when the object has no relation.
        """
        content = self._get_json(
            f"/maintenance-units/by-rental-id/{urllib.parse.quote(str(rental_id), safe='')}"
        )
        return self.filter_maintenance_units_by_location_type(content, location_type)

    def filter_maintenance_units_by_location_type(
        self, maintenance_units, location_type
    ):
        # A list, not a lazy filter: callers merge and deduplicate the result.
        return [
            maintenance_unit
            for maintenance_unit in maintenance_units or []
            if maintenance_unit["type"] == location_type
        ]

    def fetch_maintenance_units_for_object(
        self, rental_id, property_code, location_type
    ):
        """Units to offer for a rental object: the serving ones first, flagged
        ``serves_rental_object``, then the rest of the property's units so the
        handler can still let the user pick another one. Deduplicated on id.
        """
        # The serving lookup is an enhancement: if OneCore cannot answer, the
        # user still gets the property's units to pick from, nothing
        # preselected. Only transport/HTTP errors — a bug must still surface.
        try:
            serving = self.fetch_maintenance_units_for_rental_id(
                rental_id, location_type
            )
        except requests.RequestException as err:
            _logger.warning(
                "Could not fetch serving maintenance units for %s: %s", rental_id, err
            )
            serving = []
        on_property = self.fetch_maintenance_units(property_code, location_type)

        units = []
        seen = set()
        for unit in serving:
            if unit["id"] in seen:
                continue
            seen.add(unit["id"])
            units.append({**unit, "serves_rental_object": True})
        for unit in on_property:
            if unit["id"] in seen:
                continue
            seen.add(unit["id"])
            units.append({**unit, "serves_rental_object": False})
        return units

    def fetch_parking_space(self, id):
        return self._get_json(
            f"/parking-spaces/by-rental-id/{urllib.parse.quote(str(id), safe='')}"
        )

    def fetch_facility(self, id):
        return self._get_json(
            f"/facilities/by-rental-id/{urllib.parse.quote(str(id), safe='')}"
        )

    # ------------------------------------------------------------------
    # Management areas: property -> kvv area (kvartersvärdsområde) ->
    # cost center (distrikt). Owned by OneCore (onecore_* tables).
    # ------------------------------------------------------------------
    def fetch_kvv_area_for_location(
        self, rental_id=None, building_code=None, property_code=None, **kwargs
    ):
        """Management area of a location (MIM-1997: GET /kvv-areas/resolve).

        Exactly one key: ``rental_id`` (lägenhet, bilplats, lokal),
        ``building_code`` (byggnad) or ``property_code`` (fastighet). Send the
        most specific one — a split property has buildings in different kvv
        areas, so the property code alone is unreliable and the keys are never
        combined.

        Returns the ``content`` dict
        ``{"kvvArea": {id, code, name}, "costCenter": {id, code, name},
        "responsible": {...} | None}`` or ``None`` when nothing resolves
        (OneCore answers 404).
        """
        keys = {
            "rentalId": rental_id,
            "buildingCode": building_code,
            "propertyCode": property_code,
        }
        params = {name: str(value) for name, value in keys.items() if value}
        if len(params) != 1:
            raise ValueError(
                "fetch_kvv_area_for_location takes exactly one of rental_id, "
                "building_code or property_code"
            )
        response = self.request("GET", "/kvv-areas/resolve", params=params, **kwargs)
        if response.status_code == 404:
            # Only the route's own 404 means "no kvv area here". A 404 from a
            # core that does not know the route at all (this module deployed
            # ahead of the OneCore release) must stay an error, or the caller
            # stamps the request as looked-up and the backfill skips it
            # forever. The handler answers JSON, Koa answers text/plain for an
            # unrouted path — that is the whole difference.
            try:
                response.json()
            except ValueError:
                response.raise_for_status()
            return None
        response.raise_for_status()
        return response.json().get("content")

    def fetch_kvv_areas(self, **kwargs):
        """All kvv areas: ``[{"code", "name", "costCenter": {...},
        "responsible": {id, firstName, lastName, email, ...} | None,
        "responsibleKeycloakUserId"?: str | None}]``.

        ``responsible`` is None when core cannot name the user. Without the
        ``responsibleKeycloakUserId`` key (older core) the sync takes the id
        from ``responsible``, and keeps the stored id when that is None too;
        an explicit null clears it. A core that sends the key
        sends it in every response: the assigned id when Keycloak cannot be
        reached, and null only when nobody is assigned or Keycloak answered
        that the user lacks the role.
        """
        return self._get_json("/kvv-areas", **kwargs)

    def fetch_cost_centers(self, **kwargs):
        """All cost centers (distrikt): ``[{"id", "code", "name", ...}]``."""
        return self._get_json("/cost-centers", **kwargs)

    def fetch_property_tree_for_cost_center(self, cost_center_id, **kwargs):
        """Object-level property tree of one cost center (distrikt):
        ``{code, name, groups: [{code, name, properties: [node]}]}`` where
        ``groups`` are the kvv areas and each node is ``{type, code, name,
        children?, share?}`` down to the rental objects (``code`` = rental
        id). A property split between kvv areas appears once per area with
        only that area's buildings and ``share`` = ``"default"`` (the side
        its own kvv link points to) or ``"exception"``.

        Cached per root in the property service. Used by the backfill cron: a
        handful of calls give the full location -> kvv area map.
        """
        return self._get_json(
            "/property-tree",
            params={
                "groupBy": "costCenter",
                "rootId": str(cost_center_id),
                "includeObjects": "true",
            },
            **kwargs,
        )

    def fetch_cost_center_tree(self, cost_center_id, **kwargs):
        """Cost center tree: ``{code, name, lead, deputy, leadKeycloakUserId?,
        deputyKeycloakUserId?, kvvAreas: [{code, name, properties: [{code, ...}]}]}``.

        Used by the cost-center master sync for lead/deputy (distriktschef).
        ``lead`` / ``deputy`` are Keycloak user summaries ``{id, firstName,
        lastName, email, ...}``, or None when core cannot name the user.
        Without a ``*KeycloakUserId`` key (older core) the sync takes the id
        from the summary, and keeps the stored id when that is None too; an
        explicit null clears it. A core that sends the keys
        sends them in every response: the assigned id when Keycloak cannot be
        reached, and null only when nobody is assigned or Keycloak answered
        that the user lacks the role.
        """
        return self._get_json(
            f"/cost-centers/{urllib.parse.quote(str(cost_center_id), safe='')}/tree",
            **kwargs,
        )

    def fetch_rooms(self, rental_id):
        """Fetch rooms for a residence by rental id."""
        return self._get_json(
            f"/rooms?rentalId={urllib.parse.quote(str(rental_id), safe='')}"
        )

    def fetch_components_by_room(self, room_id):
        """Fetch components for a specific room."""
        return self._get_json(
            f"/components/by-room/{urllib.parse.quote(str(room_id), safe='')}"
        )

    def fetch_component_models(
        self, model_name, page=1, limit=20, type_id=None, subtype_id=None
    ):
        """Fetch component models matching the given model name.

        Args:
            model_name: The model name to search for
            page: Page number for pagination
            limit: Number of results per page
            type_id: Optional component type ID to filter by
            subtype_id: Optional component subtype ID to filter by
        """
        params = {
            "modelName": model_name,
            "page": page,
            "limit": limit,
        }
        if type_id:
            params["typeId"] = type_id
        if subtype_id:
            params["subtypeId"] = subtype_id
        return self._get_json("/component-models", params=params)

    def fetch_component_categories(self):
        """Fetch all component categories."""
        return self._get_json("/component-categories")

    def fetch_component_types(self, category_id, page=1, limit=100):
        """Fetch component types for a category."""
        return self._get_json(
            "/component-types",
            params={"categoryId": category_id, "page": page, "limit": limit},
        )

    def fetch_component_subtypes(self, type_id, page=1, limit=100):
        """Fetch component subtypes for a type."""
        return self._get_json(
            "/component-subtypes",
            params={"typeId": type_id, "page": page, "limit": limit},
        )

    def create_component(self, payload):
        """Create a component using the unified add-component process."""
        response = self.request("POST", "/processes/add-component", json=payload)
        response.raise_for_status()
        return response.json()

    def update_component(self, component_id, payload):
        """Update a component using PUT /components/{id}."""
        response = self.request("PUT", f"/components/{component_id}", json=payload)
        response.raise_for_status()
        return response.json()

    def update_component_installation(self, installation_id, payload):
        """Update component installation via PUT /component-installations/{id}."""
        response = self.request(
            "PUT", f"/component-installations/{installation_id}", json=payload
        )
        response.raise_for_status()
        return response.json()

    def upload_document(self, file_data, component_instance_id, file_name=None):
        """Upload a document/image to a component instance.

        Args:
            file_data: Base64 encoded image string
            component_instance_id: The component instance ID to attach the document to
            file_name: Optional filename for the image (auto-generated if not provided)

        Returns:
            dict: Response from the API
        """
        import base64 as b64
        import filetype

        # Ensure file_data is a string
        if isinstance(file_data, bytes):
            file_data = file_data.decode("utf-8")

        # Detect content type from image header bytes
        content_type = "image/jpeg"  # default
        try:
            header_bytes = b64.b64decode(file_data[:352])
            kind = filetype.guess(header_bytes)
            if kind is not None:
                content_type = kind.mime
        except Exception:
            pass  # Keep default image/jpeg

        # Generate filename with correct extension based on content type
        if file_name is None:
            import uuid
            from datetime import datetime

            ext_map = {
                "image/jpeg": ".jpg",
                "image/png": ".png",
                "image/gif": ".gif",
                "image/webp": ".webp",
            }
            extension = ext_map.get(content_type, ".jpg")
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            unique_id = uuid.uuid4().hex[:8]
            file_name = f"image_{timestamp}_{unique_id}{extension}"

        _logger.info(
            f"upload_document: component_id={component_instance_id}, content_type={content_type}, file_name={file_name}"
        )

        # Build JSON payload
        payload = {
            "fileData": file_data,
            "fileName": file_name,
            "contentType": content_type,
        }

        response = self.request(
            "POST", f"/components/{component_instance_id}/upload", json=payload
        )
        response.raise_for_status()
        return response.json() if response.text else {}

    def fetch_component_documents(self, component_instance_id):
        """Fetch documents/images for a component instance.

        Args:
            component_instance_id: The component instance ID

        Returns:
            list: List of document objects with fileData, fileName, contentType, etc.
        """
        # Using the documents endpoint for fetching component instance documents
        response = self.request(
            "GET", f"/documents/component-instances/{component_instance_id}"
        )
        response.raise_for_status()
        return response.json() if response.text else []

    def fetch_form_data(self, identifier, value, location_type):
        try:
            leases = self.fetch_leases(identifier, value, location_type)

            if leases and len(leases) > 0:
                data = []
                # A renewed contract is two leases on one object; fetch that
                # object's units once, not once per lease.
                units_by_object = {}
                fetch_error = None

                for lease in leases:
                    # Skip if lease is None or missing required fields.
                    if not lease or not lease.get("type"):
                        continue

                    lease_type = lease["type"].strip()
                    kind = LEASE_TYPE_TO_OBJECT_KIND.get(lease_type)
                    if kind:
                        try:
                            fetched_data = getattr(self, OBJECT_KIND_FETCHERS[kind])(
                                lease["rentalPropertyId"]
                            )
                        except requests.RequestException as err:
                            if not is_not_found(err):
                                fetch_error = err
                            _logger.warning(
                                "Skipping lease %s: could not fetch rental property %s as %s",
                                lease.get("leaseId"),
                                lease.get("rentalPropertyId"),
                                lease_type,
                            )
                            continue

                        maintenance_units = []
                        if (
                            kind in KINDS_WITH_MAINTENANCE_UNITS
                            and location_type in MAINTENANCE_UNIT_TYPES
                        ):
                            property_code = fetched_data["property"]["code"]
                            rental_id = lease["rentalPropertyId"]
                            if rental_id not in units_by_object:
                                # Xpand's residence -> unit relation only covers
                                # apartments; a facility gets the property's units.
                                units_by_object[rental_id] = (
                                    self.fetch_maintenance_units_for_object(
                                        rental_id, property_code, location_type
                                    )
                                    if kind == "residence"
                                    else self.fetch_maintenance_units(
                                        property_code, location_type
                                    )
                                )
                            maintenance_units = units_by_object[rental_id]

                        data.append(
                            build_form_item(
                                lease, kind, fetched_data, maintenance_units
                            )
                        )
                if not data and fetch_error:
                    raise fetch_error
                return data

            # Handle case when identifier is "rentalObjectId" (Hyresobjekt) and leases array is empty
            # Fetch rental property directly using the search value as rental property ID
            if identifier == "rentalObjectId" and (not leases or len(leases) == 0):
                data = []

                # The space caption (location_type) picks the object kind; residence
                # for "Lägenhet" and every other residence type.
                kind = {"Bilplats": "parking", "Lokal": "facility"}.get(
                    location_type, "residence"
                )
                # Only the object lookup can miss: a 404 for its maintenance
                # units is a failed call. For a residence id it doesn't know,
                # core answers 500 instead of 404.
                try:
                    rental_object = getattr(self, OBJECT_KIND_FETCHERS[kind])(value)
                except requests.HTTPError as err:
                    status = getattr(err.response, "status_code", None)
                    if not (
                        is_not_found(err) or (kind == "residence" and status == 500)
                    ):
                        raise
                    return None

                if rental_object:
                    maintenance_units = (
                        self.fetch_maintenance_units_for_object(
                            value,
                            rental_object["property"]["code"],
                            location_type,
                        )
                        if kind == "residence"
                        and location_type in MAINTENANCE_UNIT_TYPES
                        else []
                    )
                    data.append(
                        build_form_item(
                            None,
                            kind,
                            rental_object,
                            maintenance_units,
                            rental_id=value,
                        )
                    )
                    return data

            return None
        except Exception as err:
            # The error's text can hold the request URL, and so a personnummer.
            _logger.error("Could not fetch form data: %s", type(err).__name__)
            raise err


class OneCoreException(Exception):
    def __init__(self, message):
        super().__init__(message)
