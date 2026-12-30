"""Idempotent management command to load US cities and deduplicated OPIS fuel stations."""

from __future__ import annotations

import csv
import json
import time
from decimal import Decimal, InvalidOperation
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from routing.models import FuelStation, USCity
from routing.services.spatial_index import invalidate_station_index
from routing.services.text_utils import (
    US_STATE_CODES,
    clean_display_text,
    normalize_city,
)


def _lookup_coords(
    city_map: dict[str, list[float]],
    city: str,
    state: str,
) -> tuple[float, float] | None:
    norm = normalize_city(city)
    candidates = [
        f"{norm},{state}",
        f"{norm.replace(' ', '-')},{state}",
        f"{norm.replace(' ', '')},{state}",
        f"{norm.replace('-', ' ')},{state}",
        f"{norm.replace('-', '')},{state}",
    ]
    for key in candidates:
        coords = city_map.get(key)
        if coords is not None:
            return float(coords[0]), float(coords[1])
    return None


class Command(BaseCommand):
    help = "Load US Census city coordinates and deduplicated US fuel prices CSV into the database."

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--csv",
            type=str,
            default=str(settings.FUEL_CSV_PATH),
            help="Path to fuel prices CSV file.",
        )
        parser.add_argument(
            "--cities",
            type=str,
            default=str(settings.US_CITIES_JSON_PATH),
            help="Path to prebuilt US cities JSON gazetteer.",
        )
        parser.add_argument(
            "--clear",
            action="store_true",
            help="Delete existing FuelStation and USCity rows before importing.",
        )

    def handle(self, *args, **options) -> None:
        t0 = time.perf_counter()
        csv_path = Path(options["csv"])
        cities_path = Path(options["cities"])

        if not cities_path.exists():
            raise CommandError(
                f"Cities gazetteer not found at {cities_path}. Run scripts/build_gazetteer.py first."
            )
        if not csv_path.exists():
            raise CommandError(f"Fuel prices CSV not found at {csv_path}.")

        city_map: dict[str, list[float]] = json.loads(cities_path.read_text(encoding="utf-8"))

        if options["clear"]:
            FuelStation.objects.all().delete()
            USCity.objects.all().delete()

        # 1. Bulk load USCity rows
        city_objs: list[USCity] = []
        for key, coords in city_map.items():
            if "," not in key:
                continue
            norm_name, state = key.rsplit(",", 1)
            if state not in US_STATE_CODES:
                continue
            city_objs.append(
                USCity(
                    normalized_name=norm_name,
                    display_name=norm_name.title(),
                    state=state,
                    latitude=float(coords[0]),
                    longitude=float(coords[1]),
                )
            )

        with transaction.atomic():
            USCity.objects.bulk_create(
                city_objs,
                batch_size=2000,
                update_conflicts=True,
                unique_fields=["normalized_name", "state"],
                update_fields=["display_name", "latitude", "longitude"],
            )

        # 2. Read, filter to USA, clean, and deduplicate CSV by OPIS Truckstop ID
        total_rows = 0
        skipped_non_us = 0
        skipped_invalid = 0
        by_opis: dict[int, dict] = {}

        with csv_path.open("r", encoding="utf-8-sig", errors="replace", newline="") as f:
            reader = csv.DictReader(f)
            for row in reader:
                total_rows += 1
                state = (row.get("State") or "").strip().upper()
                if state not in US_STATE_CODES:
                    skipped_non_us += 1
                    continue

                try:
                    opis_id = int((row.get("OPIS Truckstop ID") or "").strip())
                    price = Decimal((row.get("Retail Price") or "").strip()).quantize(
                        Decimal("0.00001")
                    )
                except (ValueError, InvalidOperation):
                    skipped_invalid += 1
                    continue

                if price <= 0:
                    skipped_invalid += 1
                    continue

                rack_raw = (row.get("Rack ID") or "").strip()
                rack_id = int(rack_raw) if rack_raw.isdigit() else None
                name = clean_display_text(row.get("Truckstop Name") or "")
                address = clean_display_text(row.get("Address") or "")
                city = clean_display_text(row.get("City") or "").title()

                existing = by_opis.get(opis_id)
                if existing is None:
                    by_opis[opis_id] = {
                        "opis_id": opis_id,
                        "name": name,
                        "address": address,
                        "city": city,
                        "state": state,
                        "rack_id": rack_id,
                        "retail_price": price,
                    }
                else:
                    # Keep lowest retail price per station; prefer more descriptive name on tie
                    if price < existing["retail_price"]:
                        existing["retail_price"] = price
                        existing["rack_id"] = rack_id
                    if len(name) > len(existing["name"]):
                        existing["name"] = name

        # 3. Assign coordinates from offline US gazetteer
        unresolved_cities: set[str] = set()
        station_objs: list[FuelStation] = []
        for data in by_opis.values():
            coords = _lookup_coords(city_map, data["city"], data["state"])
            if coords is None:
                unresolved_cities.add(f"{data['city']}, {data['state']}")
                continue
            station_objs.append(
                FuelStation(
                    opis_id=data["opis_id"],
                    name=data["name"],
                    address=data["address"],
                    city=data["city"],
                    state=data["state"],
                    rack_id=data["rack_id"],
                    retail_price=data["retail_price"],
                    latitude=coords[0],
                    longitude=coords[1],
                )
            )

        with transaction.atomic():
            FuelStation.objects.bulk_create(
                station_objs,
                batch_size=1000,
                update_conflicts=True,
                unique_fields=["opis_id"],
                update_fields=[
                    "name",
                    "address",
                    "city",
                    "state",
                    "rack_id",
                    "retail_price",
                    "latitude",
                    "longitude",
                ],
            )

        invalidate_station_index()
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        collapsed_dups = (total_rows - skipped_non_us - skipped_invalid) - len(by_opis)

        self.stdout.write(
            self.style.SUCCESS(
                f"ETL complete in {elapsed_ms:.0f} ms | "
                f"CSV rows: {total_rows:,} | Non-US skipped: {skipped_non_us:,} | "
                f"Invalid skipped: {skipped_invalid:,} | Duplicates collapsed: {collapsed_dups:,} | "
                f"Unresolved cities: {len(unresolved_cities):,} | "
                f"US cities loaded: {len(city_objs):,} | Fuel stations loaded: {len(station_objs):,}"
            )
        )
        if unresolved_cities:
            sample = sorted(unresolved_cities)[:10]
            self.stdout.write(self.style.WARNING(f"Sample unresolved cities: {sample}"))
