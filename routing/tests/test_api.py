from decimal import Decimal
from unittest.mock import MagicMock, patch

from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from routing.models import FuelStation, USCity
from routing.services.spatial_index import invalidate_station_index


def _mock_osrm_response(distance_miles: float = 950.0, duration_s: float = 52000.0):
    """Build a synthetic straight-line east-west OSRM JSON payload (Chicago -> Denver-ish)."""
    coords = []
    num_pts = 200
    for i in range(num_pts):
        t = i / (num_pts - 1)
        lat = 41.8781 + t * (39.7392 - 41.8781)
        lon = -87.6298 + t * (-104.9903 - -87.6298)
        coords.append([lon, lat])
    mock_resp = MagicMock()
    mock_resp.raise_for_status.return_value = None
    mock_resp.json.return_value = {
        "code": "Ok",
        "routes": [
            {
                "distance": distance_miles * 1609.344,
                "duration": duration_s,
                "geometry": {"type": "LineString", "coordinates": coords},
            }
        ],
    }
    return mock_resp


class RouteAPITests(TestCase):
    def setUp(self):
        cache.clear()
        invalidate_station_index()
        self.client = APIClient()

        USCity.objects.bulk_create(
            [
                USCity(normalized_name="chicago", display_name="Chicago", state="IL", latitude=41.8781, longitude=-87.6298),
                USCity(normalized_name="des moines", display_name="Des Moines", state="IA", latitude=41.5868, longitude=-93.6250),
                USCity(normalized_name="omaha", display_name="Omaha", state="NE", latitude=41.2565, longitude=-95.9345),
                USCity(normalized_name="denver", display_name="Denver", state="CO", latitude=39.7392, longitude=-104.9903),
            ]
        )
        FuelStation.objects.bulk_create(
            [
                FuelStation(opis_id=101, name="Cheap IA Stop", address="I-80", city="Des Moines", state="IA", retail_price=Decimal("2.95000"), latitude=41.35, longitude=-92.20),
                FuelStation(opis_id=102, name="Pricey IA Stop", address="I-80", city="Des Moines", state="IA", retail_price=Decimal("3.85000"), latitude=41.35, longitude=-92.20),
                FuelStation(opis_id=103, name="NE Stop", address="I-80", city="Omaha", state="NE", retail_price=Decimal("3.05000"), latitude=40.80, longitude=-96.30),
                FuelStation(opis_id=104, name="CO Stop", address="I-76", city="Denver", state="CO", retail_price=Decimal("3.20000"), latitude=40.25, longitude=-100.80),
            ]
        )

    def tearDown(self):
        cache.clear()
        invalidate_station_index()

    def test_health_endpoint(self):
        res = self.client.get("/api/v1/health/")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data["status"], "ok")
        self.assertEqual(res.data["fuel_stations_loaded"], 4)
        self.assertEqual(res.data["us_cities_loaded"], 4)

    @patch("routing.services.routing_client._get_session")
    def test_post_route_uses_one_osrm_call_and_caches_repeat(self, mock_session_fn):
        mock_session = MagicMock()
        mock_session.get.return_value = _mock_osrm_response(distance_miles=950.0)
        mock_session_fn.return_value = mock_session

        res1 = self.client.post(
            "/api/v1/route/",
            {"start": "Chicago, IL", "finish": "Denver, CO"},
            format="json",
        )
        self.assertEqual(res1.status_code, 200)
        self.assertEqual(mock_session.get.call_count, 1)
        self.assertEqual(res1.data["meta"]["external_api_calls"], 1)
        self.assertEqual(res1.data["meta"]["osrm_calls"], 1)
        self.assertEqual(res1.data["meta"]["geocoding_calls"], 0)
        self.assertFalse(res1.data["meta"]["cached"])
        self.assertGreaterEqual(len(res1.data["fuel_stops"]), 1)
        self.assertEqual(res1.data["map_geojson"]["type"], "FeatureCollection")
        self.assertIn("/map/", res1.data["map_url"])

        # Should prefer cheaper station #101 over #102
        opis_ids = [s["opis_id"] for s in res1.data["fuel_stops"]]
        self.assertNotIn(102, opis_ids)

        # Second identical request must be served from cache with 0 external calls
        res2 = self.client.post(
            "/api/v1/route/",
            {"start": "Chicago, IL", "finish": "Denver, CO"},
            format="json",
        )
        self.assertEqual(res2.status_code, 200)
        self.assertEqual(mock_session.get.call_count, 1)
        self.assertTrue(res2.data["meta"]["cached"])
        self.assertEqual(res2.data["meta"]["external_api_calls"], 0)

        # Detail endpoint and interactive map view should both resolve cleanly
        route_id = res1.data["route_id"]
        detail = self.client.get(f"/api/v1/routes/{route_id}/")
        self.assertEqual(detail.status_code, 200)

        map_res = self.client.get(f"/map/{route_id}/")
        self.assertEqual(map_res.status_code, 200)
        self.assertContains(map_res, "leaflet")

    @patch("routing.services.routing_client._get_session")
    def test_get_route_with_coordinate_objects(self, mock_session_fn):
        mock_session = MagicMock()
        mock_session.get.return_value = _mock_osrm_response(distance_miles=300.0)
        mock_session_fn.return_value = mock_session

        res = self.client.post(
            "/api/v1/route/",
            {
                "start": {"lat": 41.8781, "lon": -87.6298},
                "finish": {"lat": 41.5868, "lon": -93.6250},
            },
            format="json",
        )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data["summary"]["fuel_stops_count"], 0)
        self.assertEqual(res.data["summary"]["total_fuel_cost_usd"], 0.0)
        self.assertEqual(res.data["meta"]["external_api_calls"], 1)

    def test_non_us_coordinates_rejected(self):
        res = self.client.post(
            "/api/v1/route/",
            {"start": "51.5074, -0.1278", "finish": "Chicago, IL"},
            format="json",
        )
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.data["code"], "geocoding_error")

    def test_invalid_payload_returns_400(self):
        res = self.client.post("/api/v1/route/", {"start": "Chicago, IL"}, format="json")
        self.assertEqual(res.status_code, 400)

    def test_home_page_renders(self):
        res = self.client.get("/")
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "Spotter Fuel Route Optimizer API")

    @patch("routing.services.routing_client._get_session")
    def test_unreachable_gap_returns_422(self, mock_session_fn):
        FuelStation.objects.all().delete()
        invalidate_station_index()
        mock_session = MagicMock()
        mock_session.get.return_value = _mock_osrm_response(distance_miles=950.0)
        mock_session_fn.return_value = mock_session

        res = self.client.get("/api/v1/route/?start=Chicago,%20IL&finish=Denver,%20CO")
        self.assertEqual(res.status_code, 422)
        self.assertEqual(res.data["code"], "unreachable_destination")
