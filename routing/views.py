from __future__ import annotations

import json

import django
from django.core.cache import cache
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import render
from django.urls import reverse
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from routing.models import CachedRoute, FuelStation, USCity
from routing.serializers import RouteRequestSerializer, RouteResponseSerializer
from routing.services.geocoder import GeocodingError
from routing.services.optimizer import UnreachableDestinationError
from routing.services.planner import plan_optimal_fuel_route
from routing.services.routing_client import RoutingError


class HealthView(APIView):
    """Health check reporting dataset readiness and Django version."""

    @extend_schema(summary="Health and dataset status check", responses={200: OpenApiTypes.OBJECT})
    def get(self, request: HttpRequest) -> Response:
        stations_count = FuelStation.objects.count()
        cities_count = USCity.objects.count()
        return Response(
            {
                "status": "ok" if stations_count > 0 else "degraded",
                "django_version": django.get_version(),
                "fuel_stations_loaded": stations_count,
                "us_cities_loaded": cities_count,
            }
        )


class RouteOptimizeView(APIView):
    """Compute an optimal US driving route and minimum-cost fuel stops."""

    def _handle(self, request: HttpRequest, data: dict) -> Response:
        serializer = RouteRequestSerializer(data=data)
        serializer.is_valid(raise_exception=True)
        params = serializer.validated_data

        try:
            cache_key, payload = plan_optimal_fuel_route(
                start_input=params["start"],
                finish_input=params["finish"],
                start_fuel_miles=params.get("start_fuel_miles"),
                corridor_miles=params.get("corridor_miles"),
                include_geojson=params.get("include_geojson", True),
            )
        except GeocodingError as exc:
            return Response(
                {"error": str(exc), "code": "geocoding_error"},
                status=exc.status_code,
            )
        except RoutingError as exc:
            return Response(
                {"error": str(exc), "code": "routing_error"},
                status=exc.status_code,
            )
        except UnreachableDestinationError as exc:
            return Response(
                {
                    "error": str(exc),
                    "code": "unreachable_destination",
                    "gap_start_mile": round(exc.gap_start_mile, 1),
                    "gap_end_mile": round(exc.gap_end_mile, 1),
                },
                status=status.HTTP_422_UNPROCESSABLE_ENTITY,
            )

        map_url = request.build_absolute_uri(reverse("route-map", kwargs={"route_id": cache_key}))
        payload["map_url"] = map_url
        return Response(payload, status=status.HTTP_200_OK)

    @extend_schema(
        summary="Optimize fuel stops for a US route (POST)",
        request=RouteRequestSerializer,
        responses={200: RouteResponseSerializer},
    )
    def post(self, request: HttpRequest) -> Response:
        return self._handle(request, request.data)

    @extend_schema(
        summary="Optimize fuel stops for a US route (GET)",
        parameters=[
            OpenApiParameter(name="start", type=str, required=True, description="Start location in USA"),
            OpenApiParameter(name="finish", type=str, required=True, description="Finish location in USA"),
            OpenApiParameter(name="start_fuel_miles", type=float, required=False, description="Initial fuel range (0-500)"),
            OpenApiParameter(name="corridor_miles", type=float, required=False, description="Off-route search radius in miles"),
            OpenApiParameter(name="include_geojson", type=bool, required=False, description="Include GeoJSON FeatureCollection"),
        ],
        responses={200: RouteResponseSerializer},
    )
    def get(self, request: HttpRequest) -> Response:
        return self._handle(request, request.query_params.dict())


def _get_saved_route_payload(route_id: str) -> dict | None:
    payload = cache.get(f"route_plan:{route_id}")
    if payload is not None:
        return payload
    record = CachedRoute.objects.filter(cache_key=route_id).values("payload").first()
    if record is None:
        return None
    cache.set(f"route_plan:{route_id}", record["payload"], timeout=3600)
    return record["payload"]


class RouteDetailView(APIView):
    """Retrieve a previously computed route plan by route_id (0 external calls)."""

    @extend_schema(
        summary="Retrieve cached route plan by route_id",
        responses={200: RouteResponseSerializer, 404: OpenApiTypes.OBJECT},
    )
    def get(self, request: HttpRequest, route_id: str) -> Response:
        payload = _get_saved_route_payload(route_id)
        if payload is None:
            return Response(
                {"error": f"Route '{route_id}' not found.", "code": "not_found"},
                status=status.HTTP_404_NOT_FOUND,
            )
        result = dict(payload)
        result["map_url"] = request.build_absolute_uri(
            reverse("route-map", kwargs={"route_id": route_id})
        )
        return Response(result, status=status.HTTP_200_OK)


def route_map_view(request: HttpRequest, route_id: str) -> HttpResponse:
    """Render an interactive Leaflet map for a computed route."""
    payload = _get_saved_route_payload(route_id)
    if payload is None:
        raise Http404("Route plan not found.")
    return render(
        request,
        "routing/map.html",
        {
            "route_data_json": json.dumps(payload),
            "route": payload,
            "summary": payload["summary"],
        },
    )


def home_view(request: HttpRequest) -> HttpResponse:
    """Interactive route planner UI backed by POST /api/v1/route/."""
    return render(
        request,
        "routing/index.html",
        {
            "station_count": FuelStation.objects.count(),
            "city_count": USCity.objects.count(),
        },
    )
