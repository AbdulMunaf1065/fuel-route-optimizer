"""High-level orchestration combining geocoding, routing, spatial lookup, optimization, and caching."""

from __future__ import annotations

import hashlib
import time
from typing import Any

from django.conf import settings
from django.core.cache import cache

from routing.models import CachedRoute
from routing.services.geocoder import geocode_us_location
from routing.services.map_builder import build_route_geojson
from routing.services.optimizer import UnreachableDestinationError, optimize_fuel_stops
from routing.services.routing_client import fetch_driving_route
from routing.services.spatial_index import get_station_index


def _format_duration(seconds: float) -> str:
    total_minutes = int(round(seconds / 60.0))
    hours, minutes = divmod(total_minutes, 60)
    return f"{hours}h {minutes:02d}m"


def plan_optimal_fuel_route(
    start_input: str,
    finish_input: str,
    start_fuel_miles: float | None = None,
    corridor_miles: float | None = None,
    include_geojson: bool = True,
) -> tuple[str, dict[str, Any]]:
    """Compute (or retrieve from cache) the full optimal fuel route payload.

    Returns (cache_key, payload_dict).
    """
    t0 = time.perf_counter()

    max_range = float(settings.VEHICLE_MAX_RANGE_MILES)
    mpg = float(settings.VEHICLE_MPG)
    effective_start_fuel = max_range if start_fuel_miles is None else float(start_fuel_miles)
    requested_corridor = (
        float(settings.DEFAULT_CORRIDOR_MILES) if corridor_miles is None else float(corridor_miles)
    )

    # Resolve start & finish (0 external calls for US cities in local Census DB)
    start_loc, geo_calls_start = geocode_us_location(start_input)
    finish_loc, geo_calls_finish = geocode_us_location(finish_input)
    geocoding_calls = geo_calls_start + geo_calls_finish

    # Build deterministic cache key from resolved coordinates & parameters
    key_material = (
        f"{start_loc.latitude:.5f},{start_loc.longitude:.5f}|"
        f"{finish_loc.latitude:.5f},{finish_loc.longitude:.5f}|"
        f"{effective_start_fuel:.1f}|{requested_corridor:.1f}|{max_range:.1f}|{mpg:.1f}"
    )
    cache_key = hashlib.sha256(key_material.encode("utf-8")).hexdigest()[:24]
    django_cache_key = f"route_plan:{cache_key}"

    cached_payload = cache.get(django_cache_key)
    if cached_payload is not None:
        result = dict(cached_payload)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        result["meta"] = {
            **result["meta"],
            "cached": True,
            "external_api_calls": 0,
            "osrm_calls": 0,
            "geocoding_calls": 0,
            "processing_time_ms": round(elapsed_ms, 2),
        }
        if not include_geojson:
            result.pop("map_geojson", None)
        return cache_key, result

    # Single external call to OSRM for full driving geometry & exact road distance
    route = fetch_driving_route(
        start_loc.latitude,
        start_loc.longitude,
        finish_loc.latitude,
        finish_loc.longitude,
    )
    osrm_calls = 1

    # Spatial corridor match + automatic widening if a remote stretch lacks stations within range
    station_index = get_station_index()
    corridor_attempts = [requested_corridor]
    for fallback_mi in (25.0, 40.0, float(settings.MAX_CORRIDOR_MILES)):
        if fallback_mi > requested_corridor and fallback_mi not in corridor_attempts:
            corridor_attempts.append(fallback_mi)

    plan = None
    last_error: UnreachableDestinationError | None = None
    for attempt_corridor in corridor_attempts:
        candidates = station_index.find_stations_along_route(
            route.points_latlon,
            route.cumulative_miles,
            corridor_miles=attempt_corridor,
        )
        try:
            plan = optimize_fuel_stops(
                candidates=candidates,
                total_distance_miles=route.distance_miles,
                max_range_miles=max_range,
                mpg=mpg,
                start_fuel_miles=effective_start_fuel,
                corridor_miles=attempt_corridor,
            )
            break
        except UnreachableDestinationError as exc:
            last_error = exc

    if plan is None:
        assert last_error is not None
        raise last_error

    geojson = build_route_geojson(start_loc, finish_loc, route, plan)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    payload: dict[str, Any] = {
        "route_id": cache_key,
        "start": {
            "query": start_input,
            "name": start_loc.display_name,
            "latitude": round(start_loc.latitude, 6),
            "longitude": round(start_loc.longitude, 6),
            "geocode_source": start_loc.source,
        },
        "finish": {
            "query": finish_input,
            "name": finish_loc.display_name,
            "latitude": round(finish_loc.latitude, 6),
            "longitude": round(finish_loc.longitude, 6),
            "geocode_source": finish_loc.source,
        },
        "summary": {
            "total_distance_miles": round(plan.total_distance_miles, 2),
            "estimated_duration_seconds": int(round(route.duration_seconds)),
            "estimated_duration_human": _format_duration(route.duration_seconds),
            "vehicle_max_range_miles": plan.max_range_miles,
            "vehicle_mpg": plan.mpg,
            "tank_capacity_gallons": round(plan.tank_capacity_gallons, 2),
            "starting_fuel_gallons": round(plan.starting_fuel_gallons, 2),
            "fuel_stops_count": len(plan.stops),
            "total_gallons_consumed": round(plan.total_gallons_consumed, 2),
            "total_gallons_purchased": round(plan.total_gallons_purchased, 2),
            "fuel_remaining_at_destination_gallons": round(
                plan.fuel_remaining_at_destination_gallons, 2
            ),
            "total_fuel_cost_usd": round(plan.total_fuel_cost_usd, 2),
            "estimated_full_trip_fuel_cost_usd": round(plan.estimated_full_trip_fuel_cost_usd, 2),
            "average_corridor_price_per_gallon": round(plan.average_corridor_price_per_gallon, 4),
            "weighted_average_price_paid_per_gallon": round(plan.weighted_average_price_paid, 4),
            "estimated_savings_vs_average_usd": round(plan.estimated_savings_vs_average_usd, 2),
        },
        "fuel_stops": [
            {
                "stop_number": s.stop_number,
                "opis_id": s.opis_id,
                "name": s.name,
                "address": s.address,
                "city": s.city,
                "state": s.state,
                "latitude": round(s.latitude, 6),
                "longitude": round(s.longitude, 6),
                "mile_marker": round(s.mile_marker, 1),
                "off_route_miles": round(s.off_route_miles, 2),
                "price_per_gallon": round(s.price_per_gallon, 4),
                "fuel_on_arrival_gallons": round(s.fuel_on_arrival_gallons, 2),
                "gallons_purchased": round(s.gallons_purchased, 2),
                "fuel_on_departure_gallons": round(s.fuel_on_departure_gallons, 2),
                "cost_usd": round(s.cost_usd, 2),
            }
            for s in plan.stops
        ],
        "map_geojson": geojson,
        "meta": {
            "cached": False,
            "external_api_calls": geocoding_calls + osrm_calls,
            "osrm_calls": osrm_calls,
            "geocoding_calls": geocoding_calls,
            "routing_provider": "OSRM (OpenStreetMap)",
            "corridor_miles_used": plan.corridor_miles,
            "candidate_stations_considered": plan.candidate_stations_considered,
            "processing_time_ms": round(elapsed_ms, 2),
            "assumptions": (
                f"Vehicle starts with {plan.starting_fuel_gallons:.1f} gallons "
                f"({effective_start_fuel:.0f} mi range), achieves {mpg:.0f} MPG, "
                f"and has a {plan.tank_capacity_gallons:.0f}-gallon tank ({max_range:.0f} mi max range). "
                "total_fuel_cost_usd reflects cash spent at recommended stops; "
                "estimated_full_trip_fuel_cost_usd also accounts for starting tank fuel burned."
            ),
        },
    }

    # L1 in-memory cache (fast repeats) + L2 DB persistence (shareable map_url across restarts)
    cache.set(django_cache_key, payload, timeout=settings.ROUTE_CACHE_TTL_SECONDS)
    CachedRoute.objects.update_or_create(
        cache_key=cache_key,
        defaults={
            "start_query": start_input[:255],
            "finish_query": finish_input[:255],
            "payload": payload,
        },
    )

    if not include_geojson:
        trimmed = dict(payload)
        trimmed.pop("map_geojson", None)
        return cache_key, trimmed
    return cache_key, payload
