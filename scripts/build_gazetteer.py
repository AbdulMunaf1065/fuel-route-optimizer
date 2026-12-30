"""Download the official US Census Places Gazetteer and resolve coordinates for
US cities (used for both offline start/finish geocoding and fuel station loading).

Run once offline to regenerate data/us_cities.json and data/missing_city_overrides.json:
    python scripts/build_gazetteer.py
"""

from __future__ import annotations

import csv
import io
import json
import re
import time
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
CSV_PATH = DATA_DIR / "fuel-prices-for-be-assessment.csv"
CITIES_OUT = DATA_DIR / "us_cities.json"

CENSUS_ZIP_URL = (
    "https://www2.census.gov/geo/docs/maps-data/data/gazetteer/"
    "2024_Gazetteer/2024_Gaz_place_national.zip"
)
CENSUS_COUSUBS_URL = (
    "https://www2.census.gov/geo/docs/maps-data/data/gazetteer/"
    "2024_Gazetteer/2024_Gaz_cousubs_national.zip"
)

US_STATES = {
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "FL", "GA",
    "HI", "ID", "IL", "IN", "IA", "KS", "KY", "LA", "ME", "MD",
    "MA", "MI", "MN", "MS", "MO", "MT", "NE", "NV", "NH", "NJ",
    "NM", "NY", "NC", "ND", "OH", "OK", "OR", "PA", "RI", "SC",
    "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY",
    "DC",
}

SUFFIX_RE = re.compile(
    r"\s+(city and borough|city|town|village|borough|cdp|municipality|urban county|"
    r"charter township|township|plantation|gore|grant|purchase|location|unorganized|"
    r"metro government|metropolitan government|unified government|consolidated government)$",
    re.IGNORECASE,
)


def normalize_city(name: str) -> str:
    """Normalize a US city name for fuzzy-resistant dictionary matching."""
    cleaned = name.strip().lower()
    cleaned = cleaned.replace(".", "")
    cleaned = re.sub(r"\s+", " ", cleaned)
    # Strip trailing parenthetical qualifiers like " (balance)"
    cleaned = re.sub(r"\s*\(.*?\)\s*$", "", cleaned).strip()
    # Normalize common directional/prefix abbreviations
    replacements = [
        (r"\bst\s+", "saint "),
        (r"\bste\s+", "sainte "),
        (r"\bft\s+", "fort "),
        (r"\bmt\s+", "mount "),
        (r"\bn\s+", "north "),
        (r"\bs\s+", "south "),
        (r"\be\s+", "east "),
        (r"\bw\s+", "west "),
        (r"\bmc\s+", "mc"),
    ]
    for pattern, repl in replacements:
        cleaned = re.sub(pattern, repl, cleaned)
    cleaned = re.sub(r"[^a-z0-9\s-]", "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def _ingest_gazetteer_zip(url: str, cities: dict[str, list[float]], prefer: bool = False) -> int:
    print(f"Downloading {url} ...")
    req = urllib.request.Request(url, headers={"User-Agent": "SpotterFuelOptimizer/1.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        raw = resp.read()

    added = 0
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        txt_name = next(n for n in zf.namelist() if n.endswith(".txt"))
        with zf.open(txt_name) as tf:
            reader = csv.DictReader(io.TextIOWrapper(tf, encoding="utf-8-sig"), delimiter="\t")
            for row in reader:
                state = (row.get("USPS") or "").strip().upper()
                if state not in US_STATES:
                    continue
                raw_name = (row.get("NAME") or "").strip()
                if not raw_name or "not defined" in raw_name.lower():
                    continue
                # Strip Census legal/statistical area description suffixes (repeat twice for e.g. "Boise City city")
                clean_name = re.sub(r"\s*\(.*?\)\s*$", "", raw_name).strip()
                clean_name_once = SUFFIX_RE.sub("", clean_name).strip()
                clean_name_twice = SUFFIX_RE.sub("", clean_name_once).strip()
                lat_s = (row.get("INTPTLAT") or "").strip()
                lon_s = ""
                for k, v in row.items():
                    if k and "INTPTLONG" in k:
                        lon_s = (v or "").strip()
                        break
                if not lat_s or not lon_s:
                    continue
                coords = [round(float(lat_s), 6), round(float(lon_s), 6)]
                is_primary = prefer and "CDP" not in raw_name
                candidates = [(normalize_city(clean_name_once), is_primary)]
                if clean_name_twice and clean_name_twice != clean_name_once:
                    candidates.append((normalize_city(clean_name_twice), is_primary))
                # Index hyphenated aliases and parts as fallback only (never overwrite primary places)
                base_norm = normalize_city(clean_name_once)
                if " " in base_norm:
                    candidates.append((base_norm.replace(" ", ""), False))
                if "-" in base_norm:
                    candidates.append((base_norm.replace("-", " "), False))
                    candidates.append((base_norm.replace("-", ""), False))
                    for part in base_norm.split("-"):
                        part = part.strip()
                        if len(part) >= 5 and part not in {"north", "south", "east", "west", "saint", "sainte", "mount"}:
                            candidates.append((part, False))
                for norm, allow_overwrite in candidates:
                    if not norm:
                        continue
                    key = f"{norm},{state}"
                    if key not in cities:
                        added += 1
                        cities[key] = coords
                    elif allow_overwrite:
                        cities[key] = coords
    return added


def load_census_places() -> tuple[dict[str, list[float]], dict[str, list[float]]]:
    """Return (cities_exact, cities_exact) mapping 'normalized_city,ST' -> [lat, lon]."""
    cities: dict[str, list[float]] = {}
    n1 = _ingest_gazetteer_zip(CENSUS_ZIP_URL, cities, prefer=True)
    n2 = _ingest_gazetteer_zip(CENSUS_COUSUBS_URL, cities, prefer=False)
    print(f"Loaded {len(cities):,} normalized US place entries ({n1:,} places + {n2:,} county subdivisions).")
    return cities, cities


def geocode_nominatim(city: str, state: str) -> list[float] | None:
    """Fallback lookup for small unincorporated truckstop communities via Nominatim."""
    query = f"{city}, {state}, USA"
    params = urllib.parse.urlencode({"q": query, "format": "jsonv2", "countrycodes": "us", "limit": 1})
    url = f"https://nominatim.openstreetmap.org/search?{params}"
    req = urllib.request.Request(url, headers={"User-Agent": "SpotterFuelOptimizer-DataBuild/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        if data:
            return [round(float(data[0]["lat"]), 6), round(float(data[0]["lon"]), 6)]
    except Exception as exc:
        print(f"  [WARN] Nominatim failed for {query}: {exc}")
    return None


def main() -> None:
    cities, _ = load_census_places()

    # Load existing cached overrides if present so reruns are fast
    overrides_path = DATA_DIR / "city_overrides.json"
    overrides: dict[str, list[float]] = {}
    if overrides_path.exists():
        overrides = json.loads(overrides_path.read_text(encoding="utf-8"))
        cities.update(overrides)

    # Check coverage against fuel CSV
    missing: list[tuple[str, str, str]] = []
    seen: set[str] = set()
    with CSV_PATH.open("r", encoding="utf-8-sig", errors="replace") as f:
        for row in csv.DictReader(f):
            state = row["State"].strip().upper()
            if state not in US_STATES:
                continue
            raw_city = " ".join(row["City"].strip().split()).title()
            key = f"{normalize_city(raw_city)},{state}"
            if key in seen:
                continue
            seen.add(key)
            if key not in cities:
                # Try hyphenated / space-collapsed variants (e.g. "La Place" -> "Laplace", "De Forest" -> "Deforest")
                norm_city = normalize_city(raw_city)
                alt_keys = [
                    f"{norm_city.replace(' ', '-')},{state}",
                    f"{norm_city.replace(' ', '')},{state}",
                ]
                matched_alt = next((ak for ak in alt_keys if ak in cities), None)
                if matched_alt:
                    cities[key] = cities[matched_alt]
                else:
                    missing.append((key, raw_city, state))

    print(f"Unique US fuel CSV cities: {len(seen):,} | Matched in Census: {len(seen) - len(missing):,} | Missing: {len(missing)}")

    if missing:
        print(f"Sample missing: {missing[:15]}")
        # Resolve missing via US Census Geocoder / Nominatim politely (if <= 250 missing)
        if len(missing) <= 400:
            for idx, (key, raw_city, state) in enumerate(missing, 1):
                coords = geocode_nominatim(raw_city, state)
                if coords:
                    cities[key] = coords
                    overrides[key] = coords
                    print(f"  [{idx}/{len(missing)}] Resolved {raw_city}, {state} -> {coords}", flush=True)
                else:
                    print(f"  [{idx}/{len(missing)}] UNRESOLVED {raw_city}, {state}", flush=True)
                if idx % 20 == 0:
                    overrides_path.write_text(json.dumps(overrides, indent=2, sort_keys=True), encoding="utf-8")
                time.sleep(1.05)  # Respect Nominatim 1 req/sec policy
            overrides_path.write_text(json.dumps(overrides, indent=2, sort_keys=True), encoding="utf-8")

    # Sort deterministically and write compact JSON
    CITIES_OUT.write_text(
        json.dumps(dict(sorted(cities.items())), separators=(",", ":")),
        encoding="utf-8",
    )
    print(f"Wrote {CITIES_OUT} ({CITIES_OUT.stat().st_size / 1024:.1f} KB, {len(cities):,} entries)")


if __name__ == "__main__":
    main()
