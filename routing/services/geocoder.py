"""Fast US location geocoder: local Census DB lookup first, cached Nominatim fallback."""

from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass

import requests
from django.conf import settings
from django.core.cache import cache

from routing.models import USCity
from routing.services.text_utils import is_in_usa, normalize_city, normalize_state

logger = logging.getLogger(__name__)

_COORD_RE = re.compile(
    r"^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$"
)
_USA_SUFFIX_RE = re.compile(
    r",?\s*(?:united states(?: of america)?|u\.?s\.?a\.?|u\.?s\.?)\s*$",
    re.IGNORECASE,
)


class GeocodingError(Exception):
    """Raised when a location cannot be resolved or is outside the USA."""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True, slots=True)
class GeocodedLocation:
    query: str
    display_name: str
    latitude: float
    longitude: float
    source: str  # "coordinates", "local_gazetteer", "nominatim", "cache"


_SESSION: requests.Session | None = None


def _get_session() -> requests.Session:
    global _SESSION
    if _SESSION is None:
        _SESSION = requests.Session()
        _SESSION.headers.update({"User-Agent": settings.NOMINATIM_USER_AGENT})
    return _SESSION


def _lookup_local_city(city_raw: str, state_code: str) -> GeocodedLocation | None:
    norm = normalize_city(city_raw)
    if not norm:
        return None
    candidates = [norm]
    if " " in norm:
        candidates.append(norm.replace(" ", "-"))
        candidates.append(norm.replace(" ", ""))
    if "-" in norm:
        candidates.append(norm.replace("-", " "))
        candidates.append(norm.replace("-", ""))

    row = (
        USCity.objects.filter(state=state_code, normalized_name__in=candidates)
        .values("display_name", "state", "latitude", "longitude")
        .first()
    )
    if row is None:
        return None
    return GeocodedLocation(
        query=f"{city_raw}, {state_code}",
        display_name=f"{row['display_name']}, {row['state']}",
        latitude=row["latitude"],
        longitude=row["longitude"],
        source="local_gazetteer",
    )


def _lookup_nominatim(query: str) -> GeocodedLocation:
    url = f"{settings.NOMINATIM_BASE_URL}/search"
    params = {
        "q": query,
        "format": "jsonv2",
        "countrycodes": "us",
        "limit": 1,
        "addressdetails": 1,
    }
    try:
        resp = _get_session().get(url, params=params, timeout=settings.NOMINATIM_TIMEOUT_SECONDS)
        resp.raise_for_status()
        results = resp.json()
    except requests.RequestException as exc:
        logger.warning("Nominatim geocoding failed for %r: %s", query, exc)
        raise GeocodingError(
            f"Unable to geocode '{query}' via external geocoding service.",
            status_code=503,
        ) from exc

    if not results:
        raise GeocodingError(
            f"Location '{query}' could not be found within the United States.",
            status_code=400,
        )

    item = results[0]
    lat = float(item["lat"])
    lon = float(item["lon"])
    country_code = (item.get("address") or {}).get("country_code", "").lower()
    if country_code and country_code != "us":
        raise GeocodingError(
            f"Location '{query}' is outside the United States.",
            status_code=400,
        )
    if not is_in_usa(lat, lon):
        raise GeocodingError(
            f"Location '{query}' is outside the United States.",
            status_code=400,
        )
    return GeocodedLocation(
        query=query,
        display_name=item.get("display_name", query),
        latitude=lat,
        longitude=lon,
        source="nominatim",
    )


def geocode_us_location(raw_location: str) -> tuple[GeocodedLocation, int]:
    """Resolve a US location string to (GeocodedLocation, external_api_calls_used)."""
    query = " ".join((raw_location or "").strip().split())
    if not query:
        raise GeocodingError("Location cannot be empty.", status_code=400)

    # 1. Direct "lat, lon" coordinates
    coord_match = _COORD_RE.match(query)
    if coord_match:
        lat, lon = float(coord_match.group(1)), float(coord_match.group(2))
        if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
            raise GeocodingError(f"Invalid coordinates: '{query}'.", status_code=400)
        if not is_in_usa(lat, lon):
            raise GeocodingError(
                f"Coordinates ({lat:.4f}, {lon:.4f}) are outside the United States.",
                status_code=400,
            )
        return (
            GeocodedLocation(
                query=query,
                display_name=f"{lat:.4f}, {lon:.4f}",
                latitude=lat,
                longitude=lon,
                source="coordinates",
            ),
            0,
        )

    # 2. Cache check
    cache_key = "geo:" + hashlib.sha256(query.lower().encode("utf-8")).hexdigest()[:24]
    cached = cache.get(cache_key)
    if cached is not None:
        return (
            GeocodedLocation(
                query=query,
                display_name=cached["display_name"],
                latitude=cached["latitude"],
                longitude=cached["longitude"],
                source="cache",
            ),
            0,
        )

    # 3. Fast offline US Census Gazetteer lookup for "City, State" / "City, ST, USA"
    stripped = _USA_SUFFIX_RE.sub("", query).strip()
    parts = [p.strip() for p in stripped.split(",") if p.strip()]
    if len(parts) == 2:
        state_code = normalize_state(parts[1])
        if state_code:
            local = _lookup_local_city(parts[0], state_code)
            if local is not None:
                cache.set(
                    cache_key,
                    {
                        "display_name": local.display_name,
                        "latitude": local.latitude,
                        "longitude": local.longitude,
                    },
                    timeout=settings.GEOCODE_CACHE_TTL_SECONDS,
                )
                return local, 0

    # Also support "City ST" without comma (e.g. "Chicago IL", "Miami FL")
    if len(parts) == 1:
        tokens = stripped.split()
        if len(tokens) >= 2:
            # Check 1-word and 2-word state names at the end
            for state_words in (1, 2):
                if len(tokens) > state_words:
                    st_code = normalize_state(" ".join(tokens[-state_words:]))
                    if st_code:
                        city_part = " ".join(tokens[:-state_words])
                        local = _lookup_local_city(city_part, st_code)
                        if local is not None:
                            cache.set(
                                cache_key,
                                {
                                    "display_name": local.display_name,
                                    "latitude": local.latitude,
                                    "longitude": local.longitude,
                                },
                                timeout=settings.GEOCODE_CACHE_TTL_SECONDS,
                            )
                            return local, 0

    # 4. External Nominatim fallback (only for street addresses / ZIPs / rare places)
    loc = _lookup_nominatim(query)
    cache.set(
        cache_key,
        {
            "display_name": loc.display_name,
            "latitude": loc.latitude,
            "longitude": loc.longitude,
        },
        timeout=settings.GEOCODE_CACHE_TTL_SECONDS,
    )
    return loc, 1
