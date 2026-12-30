from django.db import models


class USCity(models.Model):
    """Offline US Census place lookup for zero-API-call city geocoding."""

    normalized_name = models.CharField(max_length=120)
    display_name = models.CharField(max_length=120)
    state = models.CharField(max_length=2, db_index=True)
    latitude = models.FloatField()
    longitude = models.FloatField()

    class Meta:
        verbose_name = "US City"
        verbose_name_plural = "US Cities"
        constraints = [
            models.UniqueConstraint(
                fields=["normalized_name", "state"],
                name="uniq_uscity_norm_state",
            )
        ]
        indexes = [
            models.Index(fields=["state", "normalized_name"]),
        ]

    def __str__(self) -> str:
        return f"{self.display_name}, {self.state}"


class FuelStation(models.Model):
    """Deduplicated US fuel station from OPIS retail price dataset."""

    opis_id = models.IntegerField(unique=True, db_index=True)
    name = models.CharField(max_length=200)
    address = models.CharField(max_length=255)
    city = models.CharField(max_length=120, db_index=True)
    state = models.CharField(max_length=2, db_index=True)
    rack_id = models.IntegerField(null=True, blank=True)
    retail_price = models.DecimalField(max_digits=9, decimal_places=5, db_index=True)
    latitude = models.FloatField(db_index=True)
    longitude = models.FloatField(db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["state", "city", "retail_price"]
        indexes = [
            models.Index(fields=["latitude", "longitude"]),
            models.Index(fields=["state", "city"]),
        ]

    def __str__(self) -> str:
        return f"{self.name} ({self.city}, {self.state}) - ${self.retail_price:.3f}/gal"


class CachedRoute(models.Model):
    """Persisted computed route result so map_url links remain valid across restarts/workers."""

    cache_key = models.CharField(max_length=64, unique=True, db_index=True)
    start_query = models.CharField(max_length=255)
    finish_query = models.CharField(max_length=255)
    payload = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.start_query} -> {self.finish_query} ({self.cache_key[:8]})"
