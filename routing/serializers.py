from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers


@extend_schema_field(OpenApiTypes.ANY)
class FlexibleLocationField(serializers.Field):
    """Accept either a string ('New York, NY') or a dict ({'lat': 40.71, 'lon': -74.00})."""

    def to_internal_value(self, data) -> str:
        if isinstance(data, str):
            cleaned = data.strip()
            if not cleaned:
                raise serializers.ValidationError("Location cannot be empty.")
            if len(cleaned) > 250:
                raise serializers.ValidationError("Location string is too long (max 250 chars).")
            return cleaned
        if isinstance(data, dict):
            lat = data.get("lat", data.get("latitude"))
            lon = data.get("lon", data.get("lng", data.get("longitude")))
            if lat is None or lon is None:
                raise serializers.ValidationError(
                    "Coordinate object must include 'lat' and 'lon' (or 'latitude' and 'longitude')."
                )
            try:
                lat_f = float(lat)
                lon_f = float(lon)
            except (TypeError, ValueError) as exc:
                raise serializers.ValidationError("Coordinates must be numeric.") from exc
            return f"{lat_f},{lon_f}"
        raise serializers.ValidationError(
            "Location must be a string (e.g. 'Chicago, IL') or a {'lat': ..., 'lon': ...} object."
        )

    def to_representation(self, value) -> str:
        return str(value)


class RouteRequestSerializer(serializers.Serializer):
    start = FlexibleLocationField(
        help_text="US starting location (e.g. 'New York, NY', full address, or {'lat': 40.71, 'lon': -74.00})."
    )
    finish = FlexibleLocationField(
        help_text="US destination location (e.g. 'Los Angeles, CA', full address, or {'lat': 34.05, 'lon': -118.24})."
    )
    start_fuel_miles = serializers.FloatField(
        required=False,
        min_value=0.0,
        max_value=500.0,
        default=500.0,
        help_text="Initial fuel remaining in miles of range (default 500 = full 50-gallon tank).",
    )
    corridor_miles = serializers.FloatField(
        required=False,
        min_value=1.0,
        max_value=60.0,
        default=15.0,
        help_text="Max off-route search distance in miles for candidate fuel stations (auto-widens if needed).",
    )
    include_geojson = serializers.BooleanField(
        required=False,
        default=True,
        help_text="Include RFC 7946 GeoJSON FeatureCollection in the response (default true).",
    )


class FuelStopSerializer(serializers.Serializer):
    stop_number = serializers.IntegerField()
    opis_id = serializers.IntegerField()
    name = serializers.CharField()
    address = serializers.CharField()
    city = serializers.CharField()
    state = serializers.CharField()
    latitude = serializers.FloatField()
    longitude = serializers.FloatField()
    mile_marker = serializers.FloatField()
    off_route_miles = serializers.FloatField()
    price_per_gallon = serializers.FloatField()
    fuel_on_arrival_gallons = serializers.FloatField()
    gallons_purchased = serializers.FloatField()
    fuel_on_departure_gallons = serializers.FloatField()
    cost_usd = serializers.FloatField()


class RouteSummarySerializer(serializers.Serializer):
    total_distance_miles = serializers.FloatField()
    estimated_duration_seconds = serializers.IntegerField()
    estimated_duration_human = serializers.CharField()
    vehicle_max_range_miles = serializers.FloatField()
    vehicle_mpg = serializers.FloatField()
    tank_capacity_gallons = serializers.FloatField()
    starting_fuel_gallons = serializers.FloatField()
    fuel_stops_count = serializers.IntegerField()
    total_gallons_consumed = serializers.FloatField()
    total_gallons_purchased = serializers.FloatField()
    fuel_remaining_at_destination_gallons = serializers.FloatField()
    total_fuel_cost_usd = serializers.FloatField()
    estimated_full_trip_fuel_cost_usd = serializers.FloatField()
    average_corridor_price_per_gallon = serializers.FloatField()
    weighted_average_price_paid_per_gallon = serializers.FloatField()
    estimated_savings_vs_average_usd = serializers.FloatField()


class RouteResponseSerializer(serializers.Serializer):
    route_id = serializers.CharField()
    map_url = serializers.URLField()
    start = serializers.DictField()
    finish = serializers.DictField()
    summary = RouteSummarySerializer()
    fuel_stops = FuelStopSerializer(many=True)
    map_geojson = serializers.DictField(required=False)
    meta = serializers.DictField()
