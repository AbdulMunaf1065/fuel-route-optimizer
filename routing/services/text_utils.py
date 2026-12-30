"""Shared text normalization and geographic constants for US fuel stations and places."""

from __future__ import annotations

import math
import re

EARTH_RADIUS_MILES = 3958.7613
METERS_PER_MILE = 1609.344

US_STATE_NAME_TO_CODE: dict[str, str] = {
    "ALABAMA": "AL", "ALASKA": "AK", "ARIZONA": "AZ", "ARKANSAS": "AR",
    "CALIFORNIA": "CA", "COLORADO": "CO", "CONNECTICUT": "CT", "DELAWARE": "DE",
    "FLORIDA": "FL", "GEORGIA": "GA", "HAWAII": "HI", "IDAHO": "ID",
    "ILLINOIS": "IL", "INDIANA": "IN", "IOWA": "IA", "KANSAS": "KS",
    "KENTUCKY": "KY", "LOUISIANA": "LA", "MAINE": "ME", "MARYLAND": "MD",
    "MASSACHUSETTS": "MA", "MICHIGAN": "MI", "MINNESOTA": "MN", "MISSISSIPPI": "MS",
    "MISSOURI": "MO", "MONTANA": "MT", "NEBRASKA": "NE", "NEVADA": "NV",
    "NEW HAMPSHIRE": "NH", "NEW JERSEY": "NJ", "NEW MEXICO": "NM", "NEW YORK": "NY",
    "NORTH CAROLINA": "NC", "NORTH DAKOTA": "ND", "OHIO": "OH", "OKLAHOMA": "OK",
    "OREGON": "OR", "PENNSYLVANIA": "PA", "RHODE ISLAND": "RI", "SOUTH CAROLINA": "SC",
    "SOUTH DAKOTA": "SD", "TENNESSEE": "TN", "TEXAS": "TX", "UTAH": "UT",
    "VERMONT": "VT", "VIRGINIA": "VA", "WASHINGTON": "WA", "WEST VIRGINIA": "WV",
    "WISCONSIN": "WI", "WYOMING": "WY", "DISTRICT OF COLUMBIA": "DC",
}

US_STATE_CODES: frozenset[str] = frozenset(US_STATE_NAME_TO_CODE.values())

# Bounding boxes covering contiguous US, Alaska, and Hawaii (for fast US validation)
US_BOUNDS = (
    (24.3, 49.5, -125.0, -66.8),   # Contiguous US
    (51.2, 71.5, -179.2, -129.9),  # Alaska
    (18.8, 22.3, -160.3, -154.7),  # Hawaii
)

# Common city-name abbreviations mapped to canonical Census spellings
_CITY_REPLACEMENTS = (
    (re.compile(r"\bst\s+"), "saint "),
    (re.compile(r"\bste\s+"), "sainte "),
    (re.compile(r"\bft\s+"), "fort "),
    (re.compile(r"\bmt\s+"), "mount "),
    (re.compile(r"\bn\s+"), "north "),
    (re.compile(r"\bs\s+"), "south "),
    (re.compile(r"\be\s+"), "east "),
    (re.compile(r"\bw\s+"), "west "),
    (re.compile(r"\bmc\s+"), "mc"),
)


def normalize_city(name: str) -> str:
    """Normalize a US city name consistently across ETL and runtime geocoding."""
    cleaned = name.strip().lower().replace(".", "")
    cleaned = re.sub(r"\s+", " ", cleaned)
    cleaned = re.sub(r"\s*\(.*?\)\s*$", "", cleaned).strip()
    for pattern, repl in _CITY_REPLACEMENTS:
        cleaned = pattern.sub(repl, cleaned)
    cleaned = re.sub(r"[^a-z0-9\s-]", "", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def clean_display_text(value: str) -> str:
    """Collapse internal whitespace and repair common UTF-8/CP1252 mojibake."""
    text = " ".join((value or "").strip().split())
    if "â€" in text or "Ã" in text:
        try:
            text = text.encode("latin-1").decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            pass
    return text


def normalize_state(value: str) -> str | None:
    """Convert a state code or full state name into a 2-letter US postal code."""
    cleaned = re.sub(r"\s+", " ", (value or "").strip().upper().replace(".", ""))
    if cleaned in US_STATE_CODES:
        return cleaned
    return US_STATE_NAME_TO_CODE.get(cleaned)


def is_in_usa(lat: float, lon: float) -> bool:
    """Return True if coordinates fall within US bounding boxes."""
    return any(
        min_lat <= lat <= max_lat and min_lon <= lon <= max_lon
        for min_lat, max_lat, min_lon, max_lon in US_BOUNDS
    )


def haversine_miles(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Compute great-circle distance in statute miles between two WGS84 points."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlam = math.radians(lon2 - lon1)
    sin_dphi = math.sin(dphi * 0.5)
    sin_dlam = math.sin(dlam * 0.5)
    a = sin_dphi * sin_dphi + math.cos(phi1) * math.cos(phi2) * sin_dlam * sin_dlam
    return 2.0 * EARTH_RADIUS_MILES * math.asin(min(1.0, math.sqrt(a)))
