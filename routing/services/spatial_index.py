"""Thread-safe in-memory spatial grid index for sub-15ms corridor station lookup."""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass

from routing.models import FuelStation
from routing.services.text_utils import haversine_miles

CELL_SIZE_DEG = 0.5


@dataclass(frozen=True, slots=True)
class IndexedStation:
    opis_id: int
    name: str
    address: str
    city: str
    state: str
    retail_price: float
    latitude: float
    longitude: float


@dataclass(frozen=True, slots=True)
class CandidateStation:
    station: IndexedStation
    mile_marker: float
    off_route_miles: float


def _project_point_to_segment(
    px: float,
    py: float,
    ax: float,
    ay: float,
    bx: float,
    by: float,
    cos_lat: float,
) -> tuple[float, float]:
    """Project station P(lat, lon) onto segment A->B using local equirectangular coords.

    Returns (t in [0, 1], distance_miles).
    """
    dx_scale = 69.172 * cos_lat
    dy_scale = 69.047

    vax = (bx - ax) * dy_scale
    vay = (by - ay) * dx_scale
    len_sq = vax * vax + vay * vay
    if len_sq == 0.0:
        return 0.0, haversine_miles(px, py, ax, ay)

    apx = (px - ax) * dy_scale
    apy = (py - ay) * dx_scale
    t = (apx * vax + apy * vay) / len_sq
    if t <= 0.0:
        t = 0.0
    elif t >= 1.0:
        t = 1.0

    proj_lat = ax + t * (bx - ax)
    proj_lon = ay + t * (by - ay)
    return t, haversine_miles(px, py, proj_lat, proj_lon)


class StationSpatialIndex:
    """Grid-bucketed spatial index over US fuel stations."""

    def __init__(self, stations: list[IndexedStation], cell_size_deg: float = CELL_SIZE_DEG):
        self.cell_size = cell_size_deg
        self.total_stations = len(stations)
        self.grid: dict[tuple[int, int], list[IndexedStation]] = {}
        for st in stations:
            key = self._cell_key(st.latitude, st.longitude)
            self.grid.setdefault(key, []).append(st)

    def _cell_key(self, lat: float, lon: float) -> tuple[int, int]:
        return (int(math.floor(lat / self.cell_size)), int(math.floor(lon / self.cell_size)))

    def find_stations_along_route(
        self,
        points_latlon: list[tuple[float, float]],
        cumulative_miles: list[float],
        corridor_miles: float,
    ) -> list[CandidateStation]:
        """Return deduplicated stations within `corridor_miles` of the route, sorted by mile marker."""
        n = len(points_latlon)
        if n < 2 or self.total_stations == 0:
            return []

        lat_deg_pad = corridor_miles / 68.5
        lat_cell_pad = max(1, int(math.ceil(lat_deg_pad / self.cell_size)))

        # Map each nearby station cell to the closest route vertex seen in that cell (fast candidate pruning)
        # Note: a station can match multiple passes of a winding route; keep its closest mile marker.
        best_match: dict[int, tuple[IndexedStation, float, float]] = {}  # opis_id -> (station, dist, mile)
        checked_cell_vertex: dict[tuple[int, int], set[int]] = {}

        # Step 1: Collect candidate (cell -> route vertex indices) by walking route vertices
        # Recording a vertex every ~3.5 miles per cell guarantees continuous coverage with ±6 segment refinement.
        visited_cell_at_mile: dict[tuple[int, int], float] = {}

        for idx, (lat, lon) in enumerate(points_latlon):
            mile = cumulative_miles[idx]
            cos_lat = max(0.2, math.cos(math.radians(lat)))
            lon_cell_pad = max(1, int(math.ceil((corridor_miles / (68.5 * cos_lat)) / self.cell_size)))
            base_r, base_c = self._cell_key(lat, lon)

            for dr in range(-lat_cell_pad, lat_cell_pad + 1):
                r = base_r + dr
                for dc in range(-lon_cell_pad, lon_cell_pad + 1):
                    cell = (r, base_c + dc)
                    bucket = self.grid.get(cell)
                    if not bucket:
                        continue
                    prev_m = visited_cell_at_mile.get(cell)
                    if prev_m is None or mile - prev_m >= 3.5:
                        visited_cell_at_mile[cell] = mile
                        checked_cell_vertex.setdefault(cell, set()).add(idx)

        # Step 2: Refine exact segment projection for each station in touched cells
        for cell, vertex_indices in checked_cell_vertex.items():
            bucket = self.grid[cell]
            for st in bucket:
                slat, slon = st.latitude, st.longitude
                best_dist = float("inf")
                best_mile = 0.0
                for v_idx in vertex_indices:
                    # Check a tight local window of segments around each recorded vertex
                    lo = max(0, v_idx - 6)
                    hi = min(n - 2, v_idx + 6)
                    cos_lat = max(0.2, math.cos(math.radians(slat)))
                    for s_idx in range(lo, hi + 1):
                        a_lat, a_lon = points_latlon[s_idx]
                        b_lat, b_lon = points_latlon[s_idx + 1]
                        t, dist = _project_point_to_segment(
                            slat, slon, a_lat, a_lon, b_lat, b_lon, cos_lat
                        )
                        if dist < best_dist:
                            best_dist = dist
                            best_mile = cumulative_miles[s_idx] + t * (
                                cumulative_miles[s_idx + 1] - cumulative_miles[s_idx]
                            )
                if best_dist <= corridor_miles:
                    prev = best_match.get(st.opis_id)
                    if prev is None or best_dist < prev[1]:
                        best_match[st.opis_id] = (st, best_dist, best_mile)

        candidates = [
            CandidateStation(station=st, mile_marker=mile, off_route_miles=dist)
            for st, dist, mile in best_match.values()
        ]
        candidates.sort(key=lambda c: (c.mile_marker, c.station.retail_price))
        return candidates


_INDEX_LOCK = threading.Lock()
_GLOBAL_INDEX: StationSpatialIndex | None = None


def get_station_index(force_reload: bool = False) -> StationSpatialIndex:
    """Return the singleton in-memory spatial index, loading from DB lazily."""
    global _GLOBAL_INDEX
    if _GLOBAL_INDEX is not None and not force_reload:
        return _GLOBAL_INDEX

    with _INDEX_LOCK:
        if _GLOBAL_INDEX is not None and not force_reload:
            return _GLOBAL_INDEX
        rows = FuelStation.objects.values_list(
            "opis_id",
            "name",
            "address",
            "city",
            "state",
            "retail_price",
            "latitude",
            "longitude",
        )
        stations = [
            IndexedStation(
                opis_id=r[0],
                name=r[1],
                address=r[2],
                city=r[3],
                state=r[4],
                retail_price=float(r[5]),
                latitude=r[6],
                longitude=r[7],
            )
            for r in rows
        ]
        _GLOBAL_INDEX = StationSpatialIndex(stations)
        return _GLOBAL_INDEX


def invalidate_station_index() -> None:
    """Clear the cached spatial index (used after ETL reloads or in tests)."""
    global _GLOBAL_INDEX
    with _INDEX_LOCK:
        _GLOBAL_INDEX = None
