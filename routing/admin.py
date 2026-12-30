from django.contrib import admin

from routing.models import CachedRoute, FuelStation, USCity


@admin.register(FuelStation)
class FuelStationAdmin(admin.ModelAdmin):
    list_display = ("opis_id", "name", "city", "state", "retail_price", "latitude", "longitude")
    list_filter = ("state",)
    search_fields = ("name", "city", "address", "opis_id")
    ordering = ("state", "city", "retail_price")


@admin.register(USCity)
class USCityAdmin(admin.ModelAdmin):
    list_display = ("display_name", "state", "latitude", "longitude")
    list_filter = ("state",)
    search_fields = ("display_name", "normalized_name")


@admin.register(CachedRoute)
class CachedRouteAdmin(admin.ModelAdmin):
    list_display = ("cache_key", "start_query", "finish_query", "created_at")
    search_fields = ("cache_key", "start_query", "finish_query")
    readonly_fields = ("created_at",)
