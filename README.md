# Spotter Fuel Route Optimizer API

A high-performance **Django 6.1.4 + Django REST Framework** API that calculates the driving route between any two US locations, finds the **globally minimum-cost sequence of fuel stops** along the route from the provided OPIS retail fuel dataset, returns total fuel spend (assuming **500-mile max range** and **10 MPG**), and provides both **inline GeoJSON** and an **interactive Leaflet map URL**.

## Key Highlights

- **Latest Stable Django:** Built on **Django 6.1.4** (Python 3.13) + **DRF 3.18.3** + **drf-spectacular** OpenAPI 3 / Swagger UI.
- **Minimal External API Calls (Ideal = 1):**
  - **0 geocoding calls** for US cities/states — resolved in `< 1 ms` from an offline database of **73,973 normalized US Census place entries** (`2024_Gaz_place_national` + `2024_Gaz_cousubs_national` + targeted overrides for unincorporated truckstop towns).
  - **1 OSRM call** per uncached route (`https://router.project-osrm.org`) returns exact road distance, duration, and full polyline geometry.
  - **0 external calls** on repeat requests thanks to L1 in-memory caching (`LocMemCache`) + L2 database persistence (`CachedRoute`) so `map_url` links stay shareable across restarts.
  - Street addresses / ZIP codes not found locally gracefully fall back to cached **Nominatim** (`countrycodes=us`).
- **Provably Optimal O(N) Fuel Algorithm:** Uses a monotonic stack (`next_cheaper_or_equal`) greedy-lookahead planner equivalent to full continuous dynamic programming — verified against an exact reference DP solver on 40 randomized routes in the test suite.
- **Fast Corridor Matching:** Pure-Python 0.5° spatial hash grid (`StationSpatialIndex`) with local equirectangular segment projection + exact Haversine distance refinement finds corridor stations along a 2,800-mile coast-to-coast route in milliseconds with zero heavy GIS/C dependencies.
- **Clean Data Pipeline (ETL):** `load_fuel_data` is idempotent and cleans the raw CSV (8,151 rows):
  - Filters strictly to the 50 US states + DC (drops 620 Canadian rows).
  - Strips excess whitespace and repairs UTF-8/CP1252 mojibake.
  - Deduplicates by `OPIS Truckstop ID` (7,531 US rows → 6,626 unique stations), keeping the lowest retail price per station.
  - Achieves **100% coordinate coverage** (0 unresolved US cities).
- **Rich Map Output:** Returns RFC 7946 `map_geojson` directly **and** a live interactive Leaflet map at `map_url` (`/map/<route_id>/`), plus a clean web route planner UI at `/`.

## Architecture Overview

```text
Client (Postman / Web UI)
        │
        ▼
POST /api/v1/route/  (or GET with query params)
        │
        ├── 1. Geocoder          → Local USCity DB (0 ext. calls) | Nominatim fallback
        ├── 2. Cache Check (L1)  → Instant hit (0 ext. calls, < 2 ms)
        ├── 3. OSRM Client       → 1 HTTP call (persistent keep-alive session + retry)
        ├── 4. Spatial Index     → Pure-Python 0.5° grid + segment projection
        ├── 5. Fuel Optimizer    → O(N) monotonic stack greedy-lookahead (auto-widens corridor if needed)
        └── 6. Map Builder       → RFC 7946 GeoJSON + L1/L2 cached Leaflet map_url
```

## Quick Start

### 1. Clone & Install

```bash
git clone https://github.com/AbdulMunaf1065/fuel-route-optimizer.git
cd fuel-route-optimizer
python -m venv .venv
# Windows (PowerShell):
.venv\Scripts\Activate.ps1
# macOS / Linux:
# source .venv/bin/activate

pip install -r requirements.txt
```

### 2. Migrate & Load Fuel Data

```bash
python manage.py migrate
python manage.py load_fuel_data
```

### 3. Run the Server

```bash
python manage.py runserver
```

- **Interactive Route Planner UI:** `http://127.0.0.1:8000/`
- **Swagger / OpenAPI Docs:** `http://127.0.0.1:8000/api/docs/`
- **Health Check:** `http://127.0.0.1:8000/api/v1/health/`
- **Django Admin:** `http://127.0.0.1:8000/admin/`

### 4. Docker (Optional)

```bash
docker build -t fuel-route-optimizer .
docker run -p 8000:8000 fuel-route-optimizer
```

## API Reference

### `POST /api/v1/route/` (also supports `GET`)

**Request Body:**

```json
{
  "start": "New York, NY",
  "finish": "Los Angeles, CA"
}
```

Optional parameters:
- `start_fuel_miles` (`0`–`500`, default `500`): starting fuel level in miles of range (`500` = full 50-gallon tank; set `0` if starting empty).
- `corridor_miles` (`1`–`60`, default `15`): max off-route distance for candidate stations (auto-widens `15 → 25 → 40 → 60` only if a remote segment exceeds 500 miles).
- `include_geojson` (bool, default `true`): include inline RFC 7946 GeoJSON `FeatureCollection`.

Flexible location inputs:
- `"City, ST"` / `"City, State"` (e.g., `"Chicago, IL"`, `"Miami, Florida"`)
- Coordinate strings (`"41.8781, -87.6298"`)
- Coordinate objects (`{ "lat": 41.8781, "lon": -87.6298 }`)
- Street addresses / ZIP codes (via cached Nominatim fallback)

**Response Fields:**
- `route_id`: deterministic hash identifying this route plan
- `map_url`: interactive Leaflet map URL showing the polyline, start/finish pins, and numbered fuel stops
- `summary`: `total_distance_miles`, `estimated_duration_human`, `fuel_stops_count`, `total_gallons_consumed`, `total_gallons_purchased`, `total_fuel_cost_usd`, `estimated_full_trip_fuel_cost_usd`, `average_corridor_price_per_gallon`, `weighted_average_price_paid_per_gallon`, `estimated_savings_vs_average_usd`
- `fuel_stops`: ordered stops with OPIS ID, station name, address, city, state, lat/lon, mile marker, off-route distance, price/gal, tank arrival/departure gallons, gallons purchased, and exact cost USD
- `map_geojson`: RFC 7946 `FeatureCollection` (`LineString` + `Point` markers)
- `meta`: `cached`, `external_api_calls`, `osrm_calls`, `geocoding_calls`, `corridor_miles_used`, `candidate_stations_considered`, `processing_time_ms`, `assumptions`

### Cost & Tank Assumptions

- Vehicle range: **500 miles** (`50`-gallon tank at **10 MPG**).
- By default, the vehicle begins with a **full tank (50 gal / 500 mi)** so trips ≤ 500 miles require `0` stops (`total_fuel_cost_usd: 0.00`).
- `total_fuel_cost_usd` is the **exact cash spent at recommended fuel stops**.
- `estimated_full_trip_fuel_cost_usd` additionally accounts for the initial tank fuel burned during the trip so both accounting perspectives are transparent.
- Set `"start_fuel_miles": 0` to buy every gallon burned from mile 0.

### Other Endpoints

| Method | Path | Description |
| --- | --- | --- |
| `GET` | `/api/v1/health/` | Health check, Django version, loaded station & city counts |
| `GET` | `/api/v1/routes/<route_id>/` | Retrieve a persisted route plan (`0` external calls) |
| `GET` | `/map/<route_id>/` | Interactive Leaflet map page for a computed route |
| `GET` | `/api/docs/` | Interactive Swagger UI (OpenAPI 3) |
| `GET` | `/` | Web route planner UI |

## Postman Collection

Import [`postman/spotter_fuel_route_api.postman_collection.json`](postman/spotter_fuel_route_api.postman_collection.json) directly into Postman for 7 ready-to-run requests covering cross-country routes, GET query params, coordinate objects, empty-tank mode, short routes, and error validation.

## Testing

```bash
python manage.py test -v 2
```

Includes:
- **`test_optimizer.py`**: edge cases + randomized equivalence test proving our `O(N)` algorithm matches an exact DP solver.
- **`test_api.py`**: single-OSRM-call guarantee, L1/L2 caching (`0` external calls on repeat), coordinate inputs, short routes, non-US rejection (`400`), unreachable gap handling (`422`), GeoJSON validity, and Leaflet map view.
- **`test_etl.py`**: CSV cleaning, Canadian filtering, OPIS ID lowest-price deduplication, and idempotent reload.

## Regenerating the Offline US Gazetteer

The prebuilt `data/us_cities.json` is committed in the repo for instant zero-network setup. To rebuild it from official US Census files:

```bash
python scripts/build_gazetteer.py
```

## Production Notes

- Swap `CACHES` in `config/settings.py` to Redis when running multiple Gunicorn workers.
- Move from SQLite to PostgreSQL (+ PostGIS if scaling beyond ~100k stations).
- Set `DJANGO_SECRET_KEY`, `DJANGO_DEBUG=false`, and `DJANGO_ALLOWED_HOSTS` via environment variables.
