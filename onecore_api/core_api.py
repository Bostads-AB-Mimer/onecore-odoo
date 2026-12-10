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
# Space captions that ARE maintenance units (what the user picked as utrymme).
MAINTENANCE_UNIT_TYPES = ["Tvättstuga", "Miljöbod", "Lekplats", "Skyddsrum"]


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
            response.raise_for_status()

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

    def fetch_leases(self, identifier, value, location_type):
        paths = {
            "leaseId": "/leases",
            "rentalObjectId": "/leases/by-rental-property-id",
            "contactCode": "/leases/by-contact-code",
            "pnr": "/leases/by-pnr",
        }

        if identifier not in paths:
            raise OneCoreException(f"Ogiltig söktyp: {identifier}")

        try:
            content = self._get_json(
                f"{paths[identifier]}/{urllib.parse.quote(str(value), safe='')}",
                params={"includeContacts": "true", "includeUpcomingLeases": "true"},
            )

            # If no content returned, return empty list.
            if content is None:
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
            raise OneCoreException(
                f"Kunde inte hitta något resultat för {identifier}: {value}. Det verkar som att det inte finns någon koppling till OneCore-servern.",
            )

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

    # Fetch staircases for specified building code
    # Note: Fix the endpoint in OneCore so it follows the same naming structure?
    def fetch_staircases_for_building(self, code):
        return self._get_json(
            f"/staircases?buildingCode={urllib.parse.quote(str(code), safe='')}"
        )

    def fetch_building(self, id, location_type):
        building = self._get_json(
            f"/buildings/by-building-code/{urllib.parse.quote(str(id), safe='')}"
        )
        if building:
            maintenance_units = (
                self.fetch_maintenance_units_for_building(building["code"])
                if location_type in MAINTENANCE_UNIT_TYPES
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

        building_types = ["Byggnad", "Övrigt"]

        for property in properties:
            buildings = (
                self.fetch_buildings_for_property(property["code"])
                if location_type in building_types
                else []
            )
            maintenance_units = (
                self.fetch_maintenance_units(property["code"], location_type)
                if location_type in MAINTENANCE_UNIT_TYPES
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
        content = self._get_json(
            f"/maintenance-units/by-property-code/{urllib.parse.quote(str(id), safe='')}"
        )
        return self.filter_maintenance_units_by_location_type(content, location_type)

    def filter_maintenance_units_by_location_type(
        self, maintenance_units, location_type
    ):
        return filter(
            lambda maintenance_unit: maintenance_unit["type"] == location_type,
            maintenance_units,
        )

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
    def fetch_kvv_area_for_property(self, property_code, **kwargs):
        """Reverse lookup of a property's management area.

        Returns the ``content`` dict
        ``{"kvvArea": {id, code, name}, "costCenter": {id, code, name},
        "responsible": {...} | None}`` or ``None`` when the property has no
        management-area link (OneCore answers 404).
        """
        response = self.request(
            "GET",
            f"/properties/{urllib.parse.quote(str(property_code), safe='')}/kvv-area",
            **kwargs,
        )
        if response.status_code == 404:
            # Only the route's own 404 means "this property has no link". A 404
            # from a core that does not know the route at all (this module
            # deployed ahead of the OneCore release) must stay an error, or the
            # caller stamps the request as looked-up and the backfill skips it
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
        "responsible": {firstName, lastName, email, ...} | None}]``."""
        return self._get_json("/kvv-areas", **kwargs)

    def fetch_cost_centers(self, **kwargs):
        """All cost centers (distrikt): ``[{"id", "code", "name", ...}]``."""
        return self._get_json("/cost-centers", **kwargs)

    def fetch_cost_center_tree(self, cost_center_id, **kwargs):
        """Cost center tree: ``{code, name, kvvAreas: [{code, name, properties: [{code, ...}]}]}``.

        Used by the backfill cron: a handful of tree calls give the full
        property -> kvv area -> cost center map.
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

    def fetch_rooms_by_facility_id(self, facility_id):
        """Fetch the rooms of a facility (lokal) by its facility id, in the
        same shape as fetch_rooms."""
        return self._get_json(
            f"/rooms/by-facility-id/{urllib.parse.quote(str(facility_id), safe='')}"
        )

    def fetch_components_by_room(self, room_id):
        """Fetch components for a specific room."""
        return self._get_json(
            f"/components/by-room/{urllib.parse.quote(str(room_id), safe='')}"
        )

    def fetch_component_models(
        self, model_name, page=1, limit=20, type_id=None, subtype_id=None, **kwargs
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
        return self._get_json("/component-models", params=params, **kwargs)

    def fetch_component_categories(self):
        """Fetch all component categories."""
        return self._get_json("/component-categories")

    def fetch_component_types(self, category_id, page=1, limit=100):
        """Fetch component types for a category."""
        return self._get_json(
            "/component-types",
            params={"categoryId": category_id, "page": page, "limit": limit},
        )

    def fetch_component_subtypes(self, type_id, page=1, limit=100, **kwargs):
        """Fetch component subtypes for a type."""
        return self._get_json(
            "/component-subtypes",
            params={"typeId": type_id, "page": page, "limit": limit},
            **kwargs,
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

    def create_component_event(self, component_id, payload, **kwargs):
        """POST /components/{id}/events. Returns the response without checking
        its status: 201 (created), 200 (the same event already existed), 400,
        404 and 5xx each mean something different to the caller."""
        return self.request(
            "POST",
            f"/components/{urllib.parse.quote(str(component_id), safe='')}/events",
            json=payload,
            **kwargs,
        )

    def renew_component(self, component_id, payload, **kwargs):
        """POST /components/{id}/renewals. Returns the response without
        checking its status, as create_component_event does."""
        return self.request(
            "POST",
            f"/components/{urllib.parse.quote(str(component_id), safe='')}/renewals",
            json=payload,
            **kwargs,
        )

    def replace_component(self, payload, **kwargs):
        """POST /processes/replace-component: deinstall the old component and
        install a new one. Returns the response without checking its status,
        as create_component_event does."""
        return self.request(
            "POST", "/processes/replace-component", json=payload, **kwargs
        )

    def fetch_component(self, component_id, **kwargs):
        """GET /components/{id}: the component with its subtype."""
        return self._get_json(
            f"/components/{urllib.parse.quote(str(component_id), safe='')}", **kwargs
        )

    def fetch_component_actions(self, component_ids, **kwargs):
        """GET /component-actions: the action lists of several components, in
        one call per 100 ids."""
        component_ids = list(component_ids)
        content = []
        for start in range(0, len(component_ids), 100):
            chunk = component_ids[start : start + 100]
            chunk_content = self._get_json(
                "/component-actions",
                params={"componentIds": ",".join(chunk)},
                **kwargs,
            )
            if chunk_content is None:
                continue
            if not isinstance(chunk_content, list):
                raise ValueError("component actions are not a list")
            content += chunk_content
        return content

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
        fetch_fns = {
            "Bostadskontrakt": lambda id: self.fetch_residence(id),
            "Kooperativ hyresrätt": lambda id: self.fetch_residence(id),
            "P-Platskontrakt": lambda id: self.fetch_parking_space(id),
            "Garagekontrakt": lambda id: self.fetch_parking_space(id),
            "Lokalkontrakt": lambda id: self.fetch_facility(id),
        }
        lease_types_with_maintenance_units = [
            "Bostadskontrakt",
            "Kooperativ hyresrätt",
            "Lokalkontrakt",
        ]

        try:
            leases = self.fetch_leases(identifier, value, location_type)

            if leases and len(leases) > 0:
                data = []

                for lease in leases:
                    # Skip if lease is None or missing required fields.
                    if not lease or not lease.get("type"):
                        continue

                    lease_type = lease["type"].strip()
                    if lease_type in fetch_fns:
                        try:
                            fetched_data = fetch_fns[lease_type](
                                lease["rentalPropertyId"]
                            )
                        except Exception:
                            _logger.warning(
                                "Skipping lease %s: could not fetch rental property %s as %s",
                                lease.get("leaseId"),
                                lease.get("rentalPropertyId"),
                                lease_type,
                            )
                            continue

                        rental_property = (
                            fetched_data
                            if lease_type == "Bostadskontrakt"
                            or lease_type == "Kooperativ hyresrätt"
                            else None
                        )
                        parking_space = (
                            fetched_data
                            if lease_type in ("P-Platskontrakt", "Garagekontrakt")
                            else None
                        )
                        facility = (
                            fetched_data if lease_type == "Lokalkontrakt" else None
                        )

                        maintenance_units = (
                            self.fetch_maintenance_units(
                                fetched_data["property"]["code"], location_type
                            )
                            if lease_type in lease_types_with_maintenance_units
                            and location_type in MAINTENANCE_UNIT_TYPES
                            else []
                        )

                        data.append(
                            {
                                "lease": lease,
                                "rental_property": rental_property,
                                "parking_space": parking_space,
                                "facility": facility,
                                "maintenance_units": maintenance_units,
                            }
                        )
                return data

            # Handle case when identifier is "rentalObjectId" (Hyresobjekt) and leases array is empty
            # Fetch rental property directly using the search value as rental property ID
            if identifier == "rentalObjectId" and (not leases or len(leases) == 0):
                data = []

                # Use space caption (location_type) to determine which fetch method to call
                try:
                    if location_type == "Bilplats":
                        # Fetch parking space
                        parking_space = self.fetch_parking_space(value)
                        if parking_space:
                            data.append(
                                {
                                    "lease": None,
                                    "rental_property": None,
                                    "parking_space": parking_space,
                                    "facility": None,
                                    "maintenance_units": [],
                                }
                            )
                            return data
                    elif location_type == "Lokal":
                        # Fetch facility
                        facility = self.fetch_facility(value)
                        if facility:
                            maintenance_units = (
                                self.fetch_maintenance_units(
                                    facility["property"]["code"], location_type
                                )
                                if location_type in MAINTENANCE_UNIT_TYPES
                                else []
                            )

                            data.append(
                                {
                                    "lease": None,
                                    "rental_property": None,
                                    "parking_space": None,
                                    "facility": facility,
                                    "maintenance_units": maintenance_units,
                                }
                            )
                            return data
                    else:
                        # Default to fetching as residence (for "Lägenhet" and other residence types)
                        rental_property = self.fetch_residence(value)
                        if rental_property:
                            maintenance_units = (
                                self.fetch_maintenance_units(
                                    rental_property["property"]["code"], location_type
                                )
                                if location_type in MAINTENANCE_UNIT_TYPES
                                else []
                            )

                            data.append(
                                {
                                    "lease": None,
                                    "rental_property": rental_property,
                                    "parking_space": None,
                                    "facility": None,
                                    "maintenance_units": maintenance_units,
                                }
                            )
                            return data
                except Exception:
                    pass

            return None
        except Exception as err:
            _logger.error(f"An error occurred: {err}")
            raise err


class OneCoreException(Exception):
    def __init__(self, message):
        super().__init__(message)
