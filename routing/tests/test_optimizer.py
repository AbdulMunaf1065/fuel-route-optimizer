import random
import unittest

from routing.services.optimizer import UnreachableDestinationError, optimize_fuel_stops
from routing.services.spatial_index import CandidateStation, IndexedStation


def _cand(opis_id: int, mile: float, price: float, off_route: float = 1.0) -> CandidateStation:
    return CandidateStation(
        station=IndexedStation(
            opis_id=opis_id,
            name=f"Station {opis_id}",
            address=f"{opis_id} Main St",
            city="Testville",
            state="TX",
            retail_price=price,
            latitude=32.0,
            longitude=-97.0,
        ),
        mile_marker=mile,
        off_route_miles=off_route,
    )


def _exact_dp_cost(
    candidates: list[CandidateStation],
    total_distance: float,
    max_range: float,
    mpg: float,
    start_fuel: float,
) -> float:
    """Reference exact DP solver (discretized to 1-mile steps) for verifying optimality."""
    nodes = [(c.mile_marker, c.station.retail_price) for c in candidates] + [(total_distance, 0.0)]
    max_r = int(round(max_range))
    inf = float("inf")
    dp = [inf] * (max_r + 1)
    init_f = int(round(start_fuel))
    dp[init_f] = 0.0
    prev_pos = 0

    for pos_f, price in nodes:
        pos = int(round(pos_f))
        dist = pos - prev_pos
        prev_pos = pos
        if dist > max_r:
            return inf

        # Arrive with fuel decreased by dist
        arr = [inf] * (max_r + 1)
        for f in range(dist, max_r + 1):
            arr[f - dist] = dp[f]

        if pos == int(round(total_distance)):
            return min(arr)

        # Purchase optimal integer gallons (miles) at this station
        nxt = [inf] * (max_r + 1)
        best = inf
        for f in range(max_r + 1):
            if arr[f] < best:
                best = arr[f]
            if best < inf:
                # Re-center from previous fuel level
                pass
        # Direct O(R^2) transition (tiny test instances)
        for f_in in range(max_r + 1):
            if arr[f_in] == inf:
                continue
            for f_out in range(f_in, max_r + 1):
                c = arr[f_in] + ((f_out - f_in) / mpg) * price
                if c < nxt[f_out]:
                    nxt[f_out] = c
        dp = nxt
    return min(dp)


class OptimizerTests(unittest.TestCase):
    def test_short_route_requires_no_stops(self):
        plan = optimize_fuel_stops(
            candidates=[_cand(1, 50, 3.10)],
            total_distance_miles=250.0,
            max_range_miles=500.0,
            mpg=10.0,
            start_fuel_miles=500.0,
        )
        self.assertEqual(plan.stops, [])
        self.assertAlmostEqual(plan.total_fuel_cost_usd, 0.0)
        self.assertAlmostEqual(plan.total_gallons_consumed, 25.0)
        self.assertAlmostEqual(plan.fuel_remaining_at_destination_gallons, 25.0)

    def test_exact_lookahead_buys_only_enough_to_reach_cheaper_station(self):
        # Start full (500mi). Station 1 at 400mi ($4.00) -> 100mi left.
        # Station 2 at 600mi ($2.50) is 200mi ahead and cheaper -> buy ONLY 100mi (10 gal) at $4.00!
        # Destination at 800mi is 200mi after station 2 -> buy 200mi (20 gal) at $2.50!
        plan = optimize_fuel_stops(
            candidates=[_cand(1, 400, 4.00), _cand(2, 600, 2.50)],
            total_distance_miles=800.0,
            max_range_miles=500.0,
            mpg=10.0,
            start_fuel_miles=500.0,
        )
        self.assertEqual([s.opis_id for s in plan.stops], [1, 2])
        self.assertAlmostEqual(plan.stops[0].gallons_purchased, 10.0)
        self.assertAlmostEqual(plan.stops[1].gallons_purchased, 20.0)
        self.assertAlmostEqual(plan.total_fuel_cost_usd, 10.0 * 4.00 + 20.0 * 2.50)

    def test_no_overbuy_near_destination(self):
        # Start empty (0mi). Station at mile 0 ($3.00). Destination at 320mi. Buy exactly 32 gal.
        plan = optimize_fuel_stops(
            candidates=[_cand(1, 0, 3.00)],
            total_distance_miles=320.0,
            max_range_miles=500.0,
            mpg=10.0,
            start_fuel_miles=0.0,
        )
        self.assertEqual(len(plan.stops), 1)
        self.assertAlmostEqual(plan.stops[0].gallons_purchased, 32.0)
        self.assertAlmostEqual(plan.total_fuel_cost_usd, 96.0)
        self.assertAlmostEqual(plan.fuel_remaining_at_destination_gallons, 0.0)

    def test_unreachable_gap_raises_structured_error(self):
        with self.assertRaises(UnreachableDestinationError) as ctx:
            optimize_fuel_stops(
                candidates=[_cand(1, 100, 3.00), _cand(2, 700, 3.00)],
                total_distance_miles=900.0,
                max_range_miles=500.0,
                mpg=10.0,
                start_fuel_miles=500.0,
            )
        self.assertAlmostEqual(ctx.exception.gap_start_mile, 100.0)
        self.assertAlmostEqual(ctx.exception.gap_end_mile, 700.0)

    def test_matches_exact_dp_on_random_routes(self):
        rng = random.Random(42)
        for _ in range(40):
            total_dist = rng.randint(150, 400)
            max_range = 100
            start_fuel = rng.choice([0, 40, 100])
            positions = sorted({0} | set(rng.sample(range(5, total_dist), rng.randint(4, 12))))
            if start_fuel > 0:
                positions = sorted(set(rng.sample(range(5, total_dist), rng.randint(4, 12))))
            cands = [
                _cand(i + 1, float(p), round(rng.uniform(2.50, 5.00), 2))
                for i, p in enumerate(positions)
            ]
            dp_cost = _exact_dp_cost(cands, float(total_dist), float(max_range), 10.0, float(start_fuel))
            if dp_cost == float("inf"):
                with self.assertRaises(UnreachableDestinationError):
                    optimize_fuel_stops(cands, float(total_dist), float(max_range), 10.0, float(start_fuel))
            else:
                plan = optimize_fuel_stops(cands, float(total_dist), float(max_range), 10.0, float(start_fuel))
                self.assertAlmostEqual(plan.total_fuel_cost_usd, dp_cost, places=4)
                # Verify tank invariants at every stop
                for stop in plan.stops:
                    self.assertGreaterEqual(stop.fuel_on_arrival_gallons, -1e-6)
                    self.assertLessEqual(stop.fuel_on_departure_gallons, max_range / 10.0 + 1e-6)
                    self.assertGreater(stop.gallons_purchased, 0.0)
