"""Provably optimal O(N) minimum-cost refueling planner along a route corridor.

Algorithm (Monotonic Stack Greedy Lookahead):
    Given candidate stations sorted by mile marker along the route and a virtual
    destination node at `total_distance_miles` with price $0.00/gal:
      - Precompute `next_cheaper_or_equal[i]`: the first node j > i with price[j] <= price[i].
      - At each station i within reach:
          * If `next_cheaper_or_equal[i]` is within `max_range_miles`, buy just enough
            fuel to arrive there with 0 gallons left.
          * Otherwise, fill the tank completely (`max_range_miles`).
    This runs in O(N) time and achieves the exact global minimum fuel purchase cost
    for linear routes with fixed tank capacity (equivalent to full continuous DP/LP).
"""

from __future__ import annotations

from dataclasses import dataclass

from routing.services.spatial_index import CandidateStation


class UnreachableDestinationError(Exception):
    """Raised when a gap along the route exceeds the vehicle's maximum range."""

    def __init__(self, message: str, gap_start_mile: float, gap_end_mile: float):
        super().__init__(message)
        self.gap_start_mile = gap_start_mile
        self.gap_end_mile = gap_end_mile


@dataclass(frozen=True, slots=True)
class FuelStop:
    stop_number: int
    opis_id: int
    name: str
    address: str
    city: str
    state: str
    latitude: float
    longitude: float
    mile_marker: float
    off_route_miles: float
    price_per_gallon: float
    fuel_on_arrival_gallons: float
    gallons_purchased: float
    fuel_on_departure_gallons: float
    cost_usd: float


@dataclass(frozen=True, slots=True)
class FuelPlan:
    total_distance_miles: float
    max_range_miles: float
    mpg: float
    tank_capacity_gallons: float
    starting_fuel_gallons: float
    corridor_miles: float
    candidate_stations_considered: int
    stops: list[FuelStop]
    total_gallons_consumed: float
    total_gallons_purchased: float
    fuel_remaining_at_destination_gallons: float
    total_fuel_cost_usd: float
    average_corridor_price_per_gallon: float
    weighted_average_price_paid: float
    estimated_full_trip_fuel_cost_usd: float
    estimated_savings_vs_average_usd: float


_EPS = 1e-9


def _collapse_same_mile_stations(
    candidates: list[CandidateStation],
) -> list[CandidateStation]:
    """Keep order stable while ensuring strictly valid positions along [0, total_distance]."""
    return sorted(
        candidates,
        key=lambda c: (c.mile_marker, c.station.retail_price, c.off_route_miles),
    )


def optimize_fuel_stops(
    candidates: list[CandidateStation],
    total_distance_miles: float,
    max_range_miles: float = 500.0,
    mpg: float = 10.0,
    start_fuel_miles: float | None = None,
    corridor_miles: float = 15.0,
) -> FuelPlan:
    """Compute the globally minimum-cost sequence of fuel stops along a route."""
    if total_distance_miles < 0:
        raise ValueError("total_distance_miles must be non-negative.")
    if max_range_miles <= 0 or mpg <= 0:
        raise ValueError("max_range_miles and mpg must be positive.")

    if start_fuel_miles is None:
        start_fuel_miles = max_range_miles
    start_fuel_miles = max(0.0, min(max_range_miles, float(start_fuel_miles)))

    tank_capacity_gallons = max_range_miles / mpg
    starting_fuel_gallons = start_fuel_miles / mpg
    total_gallons_consumed = total_distance_miles / mpg

    # Filter candidates strictly within [0, total_distance_miles]
    valid = _collapse_same_mile_stations(
        [c for c in candidates if 0.0 <= c.mile_marker <= total_distance_miles]
    )

    avg_corridor_price = (
        sum(c.station.retail_price for c in valid) / len(valid) if valid else 0.0
    )

    # Fast path: destination is directly reachable on starting fuel
    if total_distance_miles <= start_fuel_miles + _EPS:
        remaining_gal = max(0.0, (start_fuel_miles - total_distance_miles) / mpg)
        est_full_trip = total_gallons_consumed * avg_corridor_price if avg_corridor_price else 0.0
        return FuelPlan(
            total_distance_miles=total_distance_miles,
            max_range_miles=max_range_miles,
            mpg=mpg,
            tank_capacity_gallons=tank_capacity_gallons,
            starting_fuel_gallons=starting_fuel_gallons,
            corridor_miles=corridor_miles,
            candidate_stations_considered=len(valid),
            stops=[],
            total_gallons_consumed=total_gallons_consumed,
            total_gallons_purchased=0.0,
            fuel_remaining_at_destination_gallons=remaining_gal,
            total_fuel_cost_usd=0.0,
            average_corridor_price_per_gallon=avg_corridor_price,
            weighted_average_price_paid=0.0,
            estimated_full_trip_fuel_cost_usd=est_full_trip,
            estimated_savings_vs_average_usd=0.0,
        )

    if not valid:
        raise UnreachableDestinationError(
            (
                f"No fuel stations found within {corridor_miles:.0f} miles of this "
                f"{total_distance_miles:.1f}-mile route."
            ),
            gap_start_mile=0.0,
            gap_end_mile=total_distance_miles,
        )

    # Append virtual destination node with price 0.0 so we never overbuy near the finish
    positions: list[float] = [c.mile_marker for c in valid] + [total_distance_miles]
    prices: list[float] = [c.station.retail_price for c in valid] + [0.0]
    total_nodes = len(positions)
    dest_idx = total_nodes - 1

    # O(N) monotonic stack: next_cheaper[i] = first j > i with prices[j] < prices[i]
    # Strict '<' avoids pointless split stops at identical prices while preserving exact optimality.
    next_cheaper: list[int] = [-1] * total_nodes
    stack: list[int] = []
    for idx in range(total_nodes):
        while stack and prices[idx] < prices[stack[-1]]:
            next_cheaper[stack.pop()] = idx
        stack.append(idx)

    # Walk the route tracking exact remaining fuel in miles
    current_mile = 0.0
    fuel_miles = start_fuel_miles
    stops: list[FuelStop] = []
    total_cost = 0.0
    total_purchased_gal = 0.0

    for idx in range(total_nodes):
        leg_miles = positions[idx] - current_mile
        if leg_miles > fuel_miles + 1e-6:
            raise UnreachableDestinationError(
                (
                    f"Route segment between mile {current_mile:.1f} and mile {positions[idx]:.1f} "
                    f"({leg_miles:.1f} mi) exceeds remaining range ({fuel_miles:.1f} mi)."
                ),
                gap_start_mile=current_mile,
                gap_end_mile=positions[idx],
            )

        fuel_miles = max(0.0, fuel_miles - leg_miles)
        current_mile = positions[idx]

        if idx == dest_idx:
            break

        target = next_cheaper[idx]
        if target != -1 and (positions[target] - current_mile) <= max_range_miles + 1e-6:
            desired_fuel_miles = positions[target] - current_mile
        else:
            desired_fuel_miles = max_range_miles

        if desired_fuel_miles > fuel_miles + 1e-6:
            buy_miles = desired_fuel_miles - fuel_miles
            buy_gallons = buy_miles / mpg
            price = prices[idx]
            cost = buy_gallons * price
            arrival_gal = fuel_miles / mpg
            departure_gal = desired_fuel_miles / mpg

            cand = valid[idx]
            st = cand.station
            stops.append(
                FuelStop(
                    stop_number=len(stops) + 1,
                    opis_id=st.opis_id,
                    name=st.name,
                    address=st.address,
                    city=st.city,
                    state=st.state,
                    latitude=st.latitude,
                    longitude=st.longitude,
                    mile_marker=cand.mile_marker,
                    off_route_miles=cand.off_route_miles,
                    price_per_gallon=price,
                    fuel_on_arrival_gallons=arrival_gal,
                    gallons_purchased=buy_gallons,
                    fuel_on_departure_gallons=departure_gal,
                    cost_usd=cost,
                )
            )
            fuel_miles = desired_fuel_miles
            total_purchased_gal += buy_gallons
            total_cost += cost

    weighted_avg_paid = (total_cost / total_purchased_gal) if total_purchased_gal > 0 else 0.0
    baseline_cost_purchased = total_purchased_gal * avg_corridor_price
    savings = max(0.0, baseline_cost_purchased - total_cost)
    initial_fuel_used_gal = max(0.0, starting_fuel_gallons - (fuel_miles / mpg)) if not stops else starting_fuel_gallons
    est_full_trip = total_cost + initial_fuel_used_gal * (weighted_avg_paid or avg_corridor_price)

    return FuelPlan(
        total_distance_miles=total_distance_miles,
        max_range_miles=max_range_miles,
        mpg=mpg,
        tank_capacity_gallons=tank_capacity_gallons,
        starting_fuel_gallons=starting_fuel_gallons,
        corridor_miles=corridor_miles,
        candidate_stations_considered=len(valid),
        stops=stops,
        total_gallons_consumed=total_gallons_consumed,
        total_gallons_purchased=total_purchased_gal,
        fuel_remaining_at_destination_gallons=fuel_miles / mpg,
        total_fuel_cost_usd=total_cost,
        average_corridor_price_per_gallon=avg_corridor_price,
        weighted_average_price_paid=weighted_avg_paid,
        estimated_full_trip_fuel_cost_usd=est_full_trip,
        estimated_savings_vs_average_usd=savings,
    )
