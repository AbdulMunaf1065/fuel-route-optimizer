from django.urls import path

from routing.views import (
    HealthView,
    RouteDetailView,
    RouteOptimizeView,
    home_view,
    route_map_view,
)

urlpatterns = [
    path("", home_view, name="home"),
    path("map/<str:route_id>/", route_map_view, name="route-map"),
    path("api/v1/health/", HealthView.as_view(), name="health"),
    path("api/v1/route/", RouteOptimizeView.as_view(), name="route-optimize"),
    path("api/v1/routes/<str:route_id>/", RouteDetailView.as_view(), name="route-detail"),
]
