"""GeoJSON FeatureCollection builder for routes, endpoints, and optimal fuel stops."""

from __future__ import annotations

from typing import Any

from routing.services.geocoder import GeocodedLocation
from routing.services.optimizer import FuelPlan
from routing.services.routing_client import RouteGeometry


def build_route_geojson(
    start: GeocodedLocation,
    finish: GeocodedLocation,
    route: RouteGeometry,
    plan: FuelPlan,
) -> dict[str, Any]:
    """Build an RFC 7946 GeoJSON FeatureCollection representing the optimized trip."""
    features: list[dict[str, Any]] = [
        {
            "type": "Feature",
            "geometry": {
                "type": "LineString",
                "coordinates": route.geojson_coords_lonlat,
            },
            "properties": {
                "role": "route",
                "distance_miles": round(plan.total_distance_miles, 2),
                "duration_hours": round(route.duration_seconds / 3600.0, 2),
                "total_fuel_cost_usd": round(plan.total_fuel_cost_usd, 2),
                "stops_count": len(plan.stops),
                "stroke": "#2563eb",
                "stroke-width": 4,
            },
        },
        {
            "type": "Feature",
            "geometry": {
                "type": "Point",
                "coordinates": [round(start.longitude, 6), round(start.latitude, 6)],
            },
            "properties": {
                "role": "start",
                "name": start.display_name,
                "marker-color": "#16a34a",
                "marker-symbol": "star",
            },
        },
        {
            "type": "Feature",
            "geometry": {
                "type": "Point",
                "coordinates": [round(finish.longitude, 6), round(finish.latitude, 6)],
            },
            "properties": {
                "role": "finish",
                "name": finish.display_name,
                "marker-color": "#dc2626",
                "marker-symbol": "flag",
            },
        },
    ]

    for stop in plan.stops:
        features.append(
            {
                "type": "Feature",
                "geometry": {
                    "type": "Point",
                    "coordinates": [round(stop.longitude, 6), round(stop.latitude, 6)],
                },
                "properties": {
                    "role": "fuel_stop",
                    "stop_number": stop.stop_number,
                    "opis_id": stop.opis_id,
                    "name": stop.name,
                    "address": stop.address,
                    "city": stop.city,
                    "state": stop.state,
                    "mile_marker": round(stop.mile_marker, 1),
                    "off_route_miles": round(stop.off_route_miles, 2),
                    "price_per_gallon": round(stop.price_per_gallon, 4),
                    "gallons_purchased": round(stop.gallons_purchased, 2),
                    "cost_usd": round(stop.cost_usd, 2),
                    "marker-color": "#f59e0b",
                    "marker-symbol": "fuel",
                },
            }
        )

    return {
        "type": "FeatureCollection",
        "features": features,
    }
