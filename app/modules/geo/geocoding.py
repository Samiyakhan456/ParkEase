"""Place lookup ("Bandra", "400050") behind an interface (spec 6.2 rule 4; DECISIONS D28).

`NominatimGeocoder` calls OpenStreetMap's Nominatim. Its usage policy: at most one request a
second, an identifying User-Agent, results cached, and no search-as-you-type (the Geo service
and the search page respect all four). Tests use a fake; `DisabledGeocoder` switches the
feature off.
"""

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from typing import Any, Protocol

from app.core.config import Settings

MAX_RESPONSE_BYTES = 1024 * 1024
PINCODE = re.compile(r"^\d{6}$")  # Indian postal code
BIAS_DEGREES = 0.5  # prefer places within about 50 km of the map centre


@dataclass(frozen=True)
class Place:
    name: str
    label: str
    latitude: float
    longitude: float

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


class GeocoderUnavailable(Exception):
    """The provider could not answer (switched off, unreachable, or a bad response)."""


class Geocoder(Protocol):
    def search(self, query: str, *, near: tuple[float, float] | None) -> list[Place]: ...


class DisabledGeocoder:
    def search(self, query: str, *, near: tuple[float, float] | None) -> list[Place]:
        raise GeocoderUnavailable("place search is switched off")


class NominatimGeocoder:
    def __init__(
        self,
        base_url: str,
        *,
        user_agent: str,
        country_codes: str,
        limit: int = 5,
        timeout_seconds: float = 4.0,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._user_agent = user_agent
        self._country_codes = country_codes
        self._limit = limit
        self._timeout = timeout_seconds

    def _params(self, query: str, near: tuple[float, float] | None) -> dict[str, str]:
        params = {
            "format": "jsonv2",
            "limit": str(self._limit),
            "countrycodes": self._country_codes,
            "addressdetails": "0",
        }
        if PINCODE.match(query):
            params["postalcode"] = query  # structured query: free text matches pincodes poorly
        else:
            params["q"] = query
        if near is not None:
            lat, lng = near
            corners = (
                lng - BIAS_DEGREES,
                lat + BIAS_DEGREES,
                lng + BIAS_DEGREES,
                lat - BIAS_DEGREES,
            )
            params["viewbox"] = ",".join(f"{value:.4f}" for value in corners)
        return params

    def search(self, query: str, *, near: tuple[float, float] | None) -> list[Place]:
        url = f"{self._base_url}/search?{urllib.parse.urlencode(self._params(query, near))}"
        request = urllib.request.Request(  # noqa: S310 (fixed https base URL from settings)
            url, headers={"User-Agent": self._user_agent, "Accept-Language": "en"}
        )
        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as response:  # noqa: S310
                body = response.read(MAX_RESPONSE_BYTES + 1)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise GeocoderUnavailable(type(exc).__name__) from exc
        if len(body) > MAX_RESPONSE_BYTES:
            raise GeocoderUnavailable("response too large")
        try:
            items = json.loads(body)
            return [_place(item) for item in items]
        except (ValueError, KeyError, TypeError) as exc:
            raise GeocoderUnavailable("unexpected response") from exc


def _place(item: dict[str, Any]) -> Place:
    label = str(item["display_name"])
    name = str(item.get("name") or "") or label.split(",")[0]
    return Place(
        name=name.strip(),
        label=label,
        latitude=float(item["lat"]),
        longitude=float(item["lon"]),
    )


def make_geocoder(settings: Settings) -> Geocoder:
    if settings.geocoder == "none":
        return DisabledGeocoder()
    return NominatimGeocoder(
        settings.nominatim_url,
        user_agent=settings.geocoder_user_agent,
        country_codes=settings.geocoder_country_codes,
    )
