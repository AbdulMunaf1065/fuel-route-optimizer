"""OSRM driving route client designed for a single external HTTP call per route."""

from __future__ import annotations

import logging
from dataclasses import dataclass

import requests
from django.conf import settings
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from routing.services.text_utils import METERS_PER_MILE, haversine_miles

logger = logging.getLogger(__name__)


class RoutingError(Exception):
    """Raised when route calculation fails or no drivable route exists."""

    def __init__(self, message: str, status_code: int = 502):
        super().__init__(message)
        self.status_code = status_code


@dataclass(slots=True)
class RouteGeometry:
    distance_miles: float
    duration_seconds: float
    points_latlon: list[tuple[float, float]]
    cumulative_miles: list[float]
    geojson_coords_lonlat: list[list[float]]


_SESSION: requests.Session | None = None


def _get_session() -> requests.Session:
    global _SESSION
    if _SESSION is None:
        session = requests.Session()
        retry = Retry(
            total=2,
            backoff_factor=0.3,
            status_forcelist=(502, 503, 504),
            allowed_methods=("GET",),
        )
        adapter = HTTPAdapter(max_retries=retry, pool_connections=8, pool_maxsize=8)
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        session.headers.update({"User-Agent": "SpotterFuelRouteOptimizer/1.0"})
        _SESSION = session
    return _SESSION


def _downsample_route(
    points_latlon: list[tuple[float, float]],
    cumulative_miles: list[float],
    target_step_miles: float = 0.5,
) -> tuple[list[tuple[float, float]], list[float]]:
    """Keep points spaced at least `target_step_miles` apart for ultra-fast spatial matching."""
    if len(points_latlon) <= 2:
        return points_latlon, cumulative_miles

    kept_pts = [points_latlon[0]]
    kept_miles = [cumulative_miles[0]]
    last_mile = cumulative_miles[0]

    for i in range(1, len(points_latlon) - 1):
        if cumulative_miles[i] - last_mile >= target_step_miles:
            kept_pts.append(points_latlon[i])
            kept_miles.append(cumulative_miles[i])
            last_mile = cumulative_miles[i]

    kept_pts.append(points_latlon[-1])
    kept_miles.append(cumulative_miles[-1])
    return kept_pts, kept_miles


def _downsample_for_geojson(
    coords_lonlat: list[list[float]],
    max_points: int = 800,
) -> list[list[float]]:
    """Bound GeoJSON LineString size for fast JSON serialization and map rendering."""
    n = len(coords_lonlat)
    if n <= max_points:
        return [[round(lon, 5), round(lat, 5)] for lon, lat in coords_lonlat]
    step = (n - 1) / (max_points - 1)
    indices = sorted({int(round(i * step)) for i in range(max_points - 1)} | {0, n - 1})
    return [[round(coords_lonlat[i][0], 5), round(coords_lonlat[i][1], 5)] for i in indices]


def fetch_driving_route(
    start_lat: float,
    start_lon: float,
    finish_lat: float,
    finish_lon: float,
) -> RouteGeometry:
    """Fetch a driving route between two coordinates using ONE OSRM API call."""
    url = (
        f"{settings.OSRM_BASE_URL}/route/v1/driving/"
        f"{start_lon:.6f},{start_lat:.6f};{finish_lon:.6f},{finish_lat:.6f}"
    )
    params = {
        "overview": "full",
        "geometries": "geojson",
        "steps": "false",
    }
    try:
        resp = _get_session().get(url, params=params, timeout=settings.OSRM_TIMEOUT_SECONDS)
        resp.raise_for_status()
        data = resp.json()
    except requests.Timeout as exc:
        logger.warning("OSRM request timed out: %s", exc)
        raise RoutingError("Routing service timed out. Please try again.", status_code=504) from exc
    except requests.RequestException as exc:
        logger.warning("OSRM request failed: %s", exc)
        raise RoutingError("Unable to reach routing service (OSRM).", status_code=502) from exc
    except ValueError as exc:
        raise RoutingError("Invalid JSON response from routing service.", status_code=502) from exc

    code = data.get("code")
    if code == "NoRoute":
        raise RoutingError(
            "No drivable route found between these two locations.",
            status_code=422,
        )
    if code != "Ok" or not data.get("routes"):
        raise RoutingError(
            data.get("message") or f"Routing service returned status '{code}'.",
            status_code=502,
        )

    route = data["routes"][0]
    distance_miles = float(route["distance"]) / METERS_PER_MILE
    duration_seconds = float(route["duration"])
    raw_coords: list[list[float]] = route["geometry"]["coordinates"]  # [lon, lat]

    if len(raw_coords) < 2:
        raise RoutingError("Routing service returned insufficient route geometry.", status_code=502)

    # Compute cumulative mileage along the geometry and scale smoothly to OSRM's authoritative total
    points_latlon = [(float(lat), float(lon)) for lon, lat in raw_coords]
    cum_miles = [0.0]
    running = 0.0
    for i in range(1, len(points_latlon)):
        p1, p2 = points_latlon[i - 1], points_latlon[i]
        running += haversine_miles(p1[0], p1[1], p2[0], p2[1])
        cum_miles.append(running)

    if running > 0 and distance_miles > 0:
        scale = distance_miles / running
        cum_miles = [m * scale for m in cum_miles]
    else:
        cum_miles[-1] = distance_miles

    # Keep ~1-mile spaced polyline vertices for super-fast station corridor matching
    # (for very short routes, keep tighter spacing)
    step = 0.5 if distance_miles < 150 else 1.5
    match_pts, match_miles = _downsample_route(points_latlon, cum_miles, target_step_miles=step)
    geojson_coords = _downsample_for_geojson(raw_coords, max_points=800)

    return RouteGeometry(
        distance_miles=distance_miles,
        duration_seconds=duration_seconds,
        points_latlon=match_pts,
        cumulative_miles=match_miles,
        geojson_coords_lonlat=geojson_coords,
    )
