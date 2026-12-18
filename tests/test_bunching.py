"""Bunching rules: end stops, scheduled headway, feed resolution, distinct vehicles (hand-built data)."""

import pandas as pd

from bus_audit.analytics.metrics import bunching
from bus_audit.config import Settings

BASE = 1_800_000_000
N_STOPS = 8


def _sched(headway_min: int) -> pd.DataFrame:
    rows = []
    for k in range(6):
        for seq in range(N_STOPS):
            rows.append({"service_date": "2026-12-18", "trip_id": f"T{k}", "shape_id": "SH", "route_id": "R", "stop_id": f"S{seq}",
                         "stop_sequence": seq, "sched_dep_ts": BASE + k * headway_min * 60 + seq * 120})
    return pd.DataFrame(rows)


def _arr(gap_s: int, same_vehicle: bool = False) -> pd.DataFrame:
    """Two buses pass every stop gap_s apart."""
    rows = []
    for run, (veh, lag) in enumerate([("V1", 0), ("V1" if same_vehicle else "V2", gap_s)]):
        for seq in range(N_STOPS):
            rows.append({"run_id": f"run{run}", "vehicle_id": veh, "trip_id": None, "route_id": "R", "shape_id": "SH",
                         "stop_id": f"S{seq}", "pattern_idx": seq, "obs_ts": BASE + 3600 + seq * 120 + lag})
    return pd.DataFrame(rows)


def _run(arr, headway_min=20):
    return bunching(arr, _sched(headway_min), Settings())


def test_two_buses_two_minutes_apart_on_a_20_min_route_are_bunched():
    events, incidents = _run(_arr(120))
    assert len(incidents) == 1
    assert set(events["pattern_idx"]) == set(range(2, N_STOPS - 2))  # the first and last 2 stops are skipped


def test_gaps_under_the_feed_resolution_are_ignored():
    events, incidents = _run(_arr(40))
    assert events.empty and incidents.empty


def test_routes_with_a_scheduled_headway_under_8_minutes_are_ignored():
    events, _ = _run(_arr(70), headway_min=7)  # 70 s is under 25% of 7 min, but the route is too frequent to judge
    assert events.empty


def test_the_leader_must_be_another_vehicle():
    events, _ = _run(_arr(120, same_vehicle=True))
    assert events.empty
