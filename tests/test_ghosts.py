"""Which routes are audited and what counts as a ghost (hand-built data, runs in milliseconds)."""

import numpy as np
import pandas as pd

from bus_audit.analytics.metrics import coverage_by_agency, covered_routes, ghost_trips

BASE = 1_800_000_000
DAY = "2026-12-18"


def _sched(route: str, starts_min: list[int]) -> pd.DataFrame:
    rows = []
    for m in starts_min:
        for seq, off in enumerate((0, 300, 600), start=1):
            t = BASE + m * 60 + off
            rows.append({"service_date": DAY, "trip_id": f"{route}_{m:04d}", "route_id": route, "shape_id": f"{route}_sh",
                         "direction_id": "0", "stop_id": f"S{seq}", "stop_key": f"S{seq}", "stop_sequence": seq,
                         "arrival_s": m * 60 + off, "departure_s": m * 60 + off, "sched_arr_ts": t, "sched_dep_ts": t})
    return pd.DataFrame(rows)


def _live(route: str, starts_min: list[int], matched: bool = True) -> pd.DataFrame:
    return pd.DataFrame({"route_id": route, "ref_ts": [BASE + m * 60 for m in starts_min], "matched": matched,
                         "direction_id": None, "first_ts": [BASE + m * 60 for m in starts_min],
                         "last_ts": [BASE + m * 60 + 600 for m in starts_min]})


WINDOW = (BASE, BASE + 24 * 3600)


def test_a_missing_trip_on_a_covered_route_is_a_ghost():
    sched = _sched("R", [100, 120, 140, 160, 180])  # every 20 min
    live = _live("R", [100, 120, 160, 180])  # nobody at 140
    g = ghost_trips(sched, live, WINDOW)
    assert list(g["trip_id"]) == ["R_0140"] and g["confidence"].iloc[0] == "high"


def test_a_route_with_fewer_than_3_live_runs_is_no_coverage_not_ghosts():
    sched = _sched("R", [100, 120, 140, 160])
    live = _live("R", [100, 120])
    assert covered_routes(live) == set()
    assert ghost_trips(sched, live, WINDOW).empty


def test_trips_outside_the_recorded_time_range_are_not_ghosts():
    sched = _sched("R", [10, 100, 120, 140, 160, 180, 500])
    live = _live("R", [100, 120, 160, 180])
    g = ghost_trips(sched, live, (BASE + 60 * 60, BASE + 200 * 60))
    assert list(g["trip_id"]) == ["R_0140"]  # 0010 is before and 0500 after the recording


def test_a_live_start_within_the_tolerance_means_no_ghost():
    sched = _sched("R", [100, 120, 140, 160, 180])  # 20 min headway: the tolerance is 10 min
    base = _live("R", [100, 120, 160, 180])
    assert ghost_trips(sched, pd.concat([base, _live("R", [149])]), WINDOW).empty  # 9 min late
    assert list(ghost_trips(sched, pd.concat([base, _live("R", [151])]), WINDOW)["trip_id"]) == ["R_0140"]  # 11 min


def test_the_tolerance_is_at_least_10_min_even_on_a_busy_route():
    sched = _sched("R", list(range(100, 131, 3)))  # every 3 min: half a headway is only 1.5 min
    live = _live("R", [100, 103, 127, 130])
    # only the slot at 115 is more than 10 min from every live start (12 min from 103 and from 127)
    assert list(ghost_trips(sched, live, WINDOW)["trip_id"]) == ["R_0115"]


def test_a_long_headway_makes_the_ghost_medium():
    sched = _sched("R", [100, 160, 220, 280, 340])  # hourly
    live = _live("R", [100, 160, 280, 340])
    g = ghost_trips(sched, live, WINDOW)
    assert list(g["trip_id"]) == ["R_0220"] and g["confidence"].iloc[0] == "medium"
    assert g["tolerance_s"].iloc[0] == 1800  # half the 60 min headway


def test_a_trip_starting_while_the_feed_was_not_watched_is_not_a_ghost():
    sched = _sched("R", [100, 120, 140, 160, 180])
    live = _live("R", [100, 120, 160, 180])
    gap = [(BASE + 138 * 60, BASE + 142 * 60)]  # polls missing around the 140 slot
    assert ghost_trips(sched, live, WINDOW, gap).empty
    assert list(ghost_trips(sched, live, WINDOW, [(BASE + 50 * 60, BASE + 60 * 60)])["trip_id"]) == ["R_0140"]


def test_a_run_of_unknown_start_does_not_suppress_a_ghost():
    sched = _sched("R", [100, 120, 140, 160, 180])
    live = pd.concat([_live("R", [100, 120, 160, 180]), _live("R", [140]).assign(ref_ts=np.nan)])
    assert list(ghost_trips(sched, live, WINDOW)["trip_id"]) == ["R_0140"]


def test_coverage_is_counted_per_agency():
    sched = pd.concat([_sched("A1", [100, 110, 120]), _sched("A2", [100, 110]), _sched("B1", [100, 110, 120, 130])])
    routes = pd.DataFrame({"route_id": ["A1", "A2", "B1"], "agency_id": ["DTC", "DTC", "DIMTS"]})
    out = coverage_by_agency(sched, routes, {"A1", "B1"}, WINDOW).set_index("agency_id")
    assert out.loc["DTC", ["trips_in_window", "covered_trips", "uncovered_trips"]].tolist() == [5, 3, 2]
    assert out.loc["DIMTS", ["trips_in_window", "covered_trips", "uncovered_trips"]].tolist() == [4, 4, 0]
    assert np.isclose(out["trips_in_window"].sum(), 9)


def test_on_time_uses_high_confidence_matches_only():
    from bus_audit.analytics.metrics import on_time_by_route_hour
    from bus_audit.config import Settings

    base = {"route_id": "R", "matched": True, "sched_ts": BASE + 9 * 3600}
    arr = pd.DataFrame([
        {**base, "run_id": "a", "match_confidence": "high", "delay_s": 30.0},
        {**base, "run_id": "b", "match_confidence": "high", "delay_s": 600.0},
        {**base, "run_id": "c", "match_confidence": "medium", "delay_s": 0.0},
        {**base, "run_id": "d", "match_confidence": "medium", "delay_s": 10.0},
    ])
    out = on_time_by_route_hour(arr, Settings())
    assert out["arrivals"].iloc[0] == 2 and out["on_time_pct"].iloc[0] == 50.0  # not 75%: the medium ones are left out


def test_ghosts_with_a_vehicle_on_the_route_are_counted():
    from bus_audit.analytics.metrics import vehicle_seen_near

    positions = pd.DataFrame({"route_id": ["R", "R", "Q"], "ts": [BASE + 6000, BASE + 6600, BASE]})
    ghosts = pd.DataFrame({"route_id": ["R", "R", "Q"], "sched_start_ts": [BASE + 7000, BASE + 60000, BASE + 7000]})
    assert list(vehicle_seen_near(ghosts, positions)) == [True, False, False]


def test_supply_vs_schedule_counts_starts_per_route_and_hour_without_matching():
    from bus_audit.analytics.metrics import supply_vs_schedule

    sched = pd.concat([_sched("R", [60, 70, 80, 130]), _sched("Q", [60])])  # R: three trips in hour 1, one in hour 2
    live = pd.DataFrame({
        "route_id": ["R"] * 6 + ["Q"], "vehicle_id": "V", "live_trip_id": ["a", "b", "c", "c", "d", None, "x"],
        "ref_ts": [BASE + m * 60 for m in (61, 62, 75, 75, 130, 131, 61)], "first_ts": [BASE + m * 60 for m in (61, 62, 75, 75, 130, 131, 61)],
    })
    out = supply_vs_schedule(sched, live, {"R"}, WINDOW, "UTC").set_index(["route_id", "hour"])
    assert sorted(out["scheduled_starts"]) == [1, 3]  # one hour has three scheduled starts, the next has one
    assert out["scheduled_starts"].sum() == 4 and "Q" not in out.index.get_level_values(0)
    assert out["live_starts"].sum() == 5  # a, b, c (listed twice, counted once), d and one trip without an id
