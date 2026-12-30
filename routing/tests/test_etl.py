import json
import tempfile
from decimal import Decimal
from io import StringIO
from pathlib import Path

from django.core.management import call_command
from django.test import TestCase

from routing.models import FuelStation, USCity


class LoadFuelDataCommandTests(TestCase):
    def test_etl_filters_canada_cleans_whitespace_and_deduplicates_lowest_price(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            csv_file = tmp_path / "fuel.csv"
            cities_file = tmp_path / "cities.json"

            csv_file.write_text(
                "\n".join(
                    [
                        "OPIS Truckstop ID,Truckstop Name,Address,City,State,Rack ID,Retail Price",
                        '105,TA TRAVEL CENTER,"I-75, EXIT 144",Bridgeport                              ,MI,260,3.429',
                        '105,TA SAGINAW I 75 TRAVEL CENTER,"I-75, EXIT 144",Bridgeport,MI,260,3.269',
                        '629,FLYING J #850,TCH-16,Edmonton,AB,80,4.399',
                        '999,BAD PRICE STOP,US-1,Chicago,IL,10,not-a-number',
                        '200,PILOT #200,US-50,Dallas,TX,50,2.899',
                    ]
                ),
                encoding="utf-8",
            )
            cities_file.write_text(
                json.dumps(
                    {
                        "bridgeport,MI": [43.3614, -83.8816],
                        "chicago,IL": [41.8781, -87.6298],
                        "dallas,TX": [32.7767, -96.7970],
                    }
                ),
                encoding="utf-8",
            )

            out = StringIO()
            call_command("load_fuel_data", csv=str(csv_file), cities=str(cities_file), stdout=out)
            self.assertEqual(FuelStation.objects.count(), 2)
            self.assertEqual(USCity.objects.count(), 3)

            st = FuelStation.objects.get(opis_id=105)
            self.assertEqual(st.retail_price, Decimal("3.26900"))
            self.assertEqual(st.city, "Bridgeport")
            self.assertEqual(st.name, "TA SAGINAW I 75 TRAVEL CENTER")

            # Re-run command to confirm idempotency
            call_command("load_fuel_data", csv=str(csv_file), cities=str(cities_file), stdout=StringIO())
            self.assertEqual(FuelStation.objects.count(), 2)
            self.assertEqual(USCity.objects.count(), 3)
