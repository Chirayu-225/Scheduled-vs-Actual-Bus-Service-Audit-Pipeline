"""Trip matching with the feed's own route_id and start_time (hand-built data, runs in milliseconds)."""

from datetime import date

import pandas as pd
import pytest
from google.transit import gtfs_realtime_pb2

from bus_audit.config import Settings
from bus_audit.ingest.decode import feed_to_rows
from bus_audit.transform.arrivals import match_runs
from bus_audit.transform.clean import clean_positions

BASE = 1_800_000_000  # epoch seconds of midnight on the service day (any value works)
DAY = "2026-12-18"
STOPS = ["S1", "S2", "S3"]
OFFSETS = [0, 300, 600]


def _sched(trips: list[tuple[str, str, int]], shape_id: str = "SH") -> pd.DataFrame:
    """trips = [(trip_id, route_id, first_departure_seconds)]. All trips share one shape."""
    rows = []
    for trip_id, route_id, start_s in trips:
        for seq, (stop, off) in enumerate(zip(STOPS, OFFSETS, strict=True), start=1):
            rows.append({
                "service_date": DAY, "trip_id": trip_id, "route_id": route_id, "shape_id": shape_id,
                "direction_id": "0", "stop_id": stop, "stop_key": stop, "stop_sequence": seq,
                "arrival_s": start_s + off, "departure_s": start_s + off,
                "sched_arr_ts": BASE + start_s + off, "sched_dep_ts": BASE + start_s + off,
            })
    return pd.DataFrame(rows)


def _passages(first_obs_s: int, live_route=None, live_start_s=None, live_start_date=None, tagged=None) -> pd.DataFrame:
    """One run of one bus that passes S1, S2, S3 starting at first_obs_s (seconds after midnight)."""
    return pd.DataFrame({
        "run_id": "run1", "vehicle_id": "V1", "shape_id": "SH", "route_id": "R_A",
        "tagged_trip_id": tagged, "live_route_id": live_route, "live_start_s": live_start_s,
        "live_start_date": live_start_date, "stop_id": STOPS, "stop_key": STOPS, "pattern_idx": [0, 1, 2],
        "obs_ts": [BASE + first_obs_s + off for off in OFFSETS],
    })


def _trip(matches: pd.DataFrame):
    return matches["trip_id"].iloc[0] if len(matches) else None


def test_start_time_chooses_between_trips_that_fit_equally():
    # trips 4 min apart; the bus passes 2 min after the first and 2 min before the second
    sched = _sched([("T0800", "R_A", 8 * 3600), ("T0804", "R_A", 8 * 3600 + 240)])
    obs = 8 * 3600 + 120
    assert _trip(match_runs(_passages(obs, live_route="R_A", live_start_s=8 * 3600 + 240), sched)) == "T0804"
    assert _trip(match_runs(_passages(obs, live_route="R_A", live_start_s=8 * 3600), sched)) == "T0800"


def test_route_id_restricts_candidates():
    # two routes use the same shape and run 2 min apart: the observed times fit both
    sched = _sched([("A_0800", "R_A", 8 * 3600), ("B_0802", "R_B", 8 * 3600 + 120)])
    obs = 8 * 3600 + 60
    assert _trip(match_runs(_passages(obs, live_route="R_A"), sched)) == "A_0800"
    assert _trip(match_runs(_passages(obs, live_route="R_B"), sched)) == "B_0802"


def test_unknown_route_falls_back_to_observed_times():
    sched = _sched([("A_0800", "R_A", 8 * 3600), ("A_0900", "R_A", 9 * 3600)])
    m = match_runs(_passages(8 * 3600 + 30, live_route="NOT_IN_STATIC"), sched)
    assert _trip(m) == "A_0800"


def test_start_time_far_from_every_trip_is_unmatched():
    sched = _sched([("A_0800", "R_A", 8 * 3600), ("A_0900", "R_A", 9 * 3600)])
    m = match_runs(_passages(8 * 3600 + 30, live_route="R_A", live_start_s=20 * 3600), sched)
    assert m["trip_id"].isna().all() and m["match_status"].iloc[0] == "no_trip_within_30min"


def test_missing_live_fields_behave_as_before():
    sched = _sched([("A_0800", "R_A", 8 * 3600), ("A_0900", "R_A", 9 * 3600)])
    assert _trip(match_runs(_passages(9 * 3600 + 60), sched)) == "A_0900"
    # a passages table from an older run, without the live_* columns at all
    old = _passages(9 * 3600 + 60).drop(columns=["live_route_id", "live_start_s", "live_start_date"])
    assert _trip(match_runs(old, sched)) == "A_0900"


def test_start_date_must_agree_when_given():
    sched = pd.concat([_sched([("A_0800", "R_A", 8 * 3600)]),
                       _sched([("A_0800", "R_A", 8 * 3600)]).assign(service_date="2026-12-17",
                                                                     sched_arr_ts=lambda d: d.sched_arr_ts - 86400,
                                                                     sched_dep_ts=lambda d: d.sched_dep_ts - 86400)])
    m = match_runs(_passages(8 * 3600 + 30, live_route="R_A", live_start_s=8 * 3600, live_start_date="20261218"), sched)
    assert m["service_date"].iloc[0] == DAY


def test_trip_id_from_feed_is_still_forced():
    sched = _sched([("A_0800", "R_A", 8 * 3600), ("A_0900", "R_A", 9 * 3600)])
    m = match_runs(_passages(8 * 3600, live_route="R_A", live_start_s=8 * 3600, tagged="A_0900"), sched)
    assert _trip(m) == "A_0900"


def test_start_time_is_decoded_and_survives_cleaning():
    feed = gtfs_realtime_pb2.FeedMessage()
    feed.header.gtfs_realtime_version = "2.0"
    feed.header.timestamp = 1_700_000_000
    ent = feed.entity.add()
    ent.id = "e1"
    ent.vehicle.vehicle.id = "V1"
    ent.vehicle.trip.trip_id = "2114_09_36_637"
    ent.vehicle.trip.route_id = "2114"
    ent.vehicle.trip.start_time = "09:36:17"
    ent.vehicle.trip.start_date = "20261218"
    ent.vehicle.trip.schedule_relationship = gtfs_realtime_pb2.TripDescriptor.ADDED
    ent.vehicle.position.latitude = 28.61
    ent.vehicle.position.longitude = 77.21
    ent.vehicle.timestamp = 1_700_000_000 - 5
    row = feed_to_rows(feed.SerializeToString())[0]
    assert row["start_time"] == "09:36:17"
    df, _ = clean_positions(pd.DataFrame([row]), Settings())
    assert df["start_time"].iloc[0] == "09:36:17"
    # bronze written before start_time existed has no such column: cleaning adds it, empty
    old, _ = clean_positions(pd.DataFrame([row]).drop(columns=["start_time"]), Settings())
    assert old["start_time"].isna().all()


def test_stop_keys_tell_repeat_visits_apart():
    from bus_audit.gtfs_static import stop_keys
    from bus_audit.transform.arrivals import _visit_keys

    ids = ["A", "B", "A", "C", "A", "B"]
    assert _visit_keys(ids) == ["A", "B", "A#1", "C", "A#2", "B#1"]
    got = stop_keys(pd.Series(["t1"] * 6 + ["t2"]), pd.Series(ids + ["A"]))
    assert list(got) == ["A", "B", "A#1", "C", "A#2", "B#1", "A"]  # a new trip starts counting again


def test_a_loop_trip_that_visits_a_stop_twice_is_matched_on_both_visits():
    # shape visits L1 -> L2 -> L1 again. The late trip is 15 min later than the early one.
    def trip(trip_id, start_s):
        rows = []
        for seq, (stop, key, off) in enumerate([("L1", "L1", 0), ("L2", "L2", 300), ("L1", "L1#1", 600)], start=1):
            t = BASE + start_s + off
            rows.append({"service_date": DAY, "trip_id": trip_id, "route_id": "R_A", "shape_id": "SH", "direction_id": "0",
                         "stop_id": stop, "stop_key": key, "stop_sequence": seq, "arrival_s": start_s + off,
                         "departure_s": start_s + off, "sched_arr_ts": t, "sched_dep_ts": t})
        return rows

    sched = pd.DataFrame(trip("EARLY", 8 * 3600) + trip("LATE", 8 * 3600 + 900))
    passages = pd.DataFrame({
        "run_id": "run1", "vehicle_id": "V1", "shape_id": "SH", "route_id": "R_A", "tagged_trip_id": None,
        "live_route_id": None, "live_start_s": None, "live_start_date": None,
        "stop_id": ["L1", "L2", "L1"], "stop_key": ["L1", "L2", "L1#1"], "pattern_idx": [0, 1, 2],
        "obs_ts": [BASE + 8 * 3600 + 900 + off for off in (0, 300, 600)],
    })
    assert _trip(match_runs(passages, sched)) == "LATE"


def test_scheduled_times_have_one_row_per_visit(sim_settings):
    from bus_audit.gtfs_static import StaticGTFS

    settings, _, _ = sim_settings
    gtfs = StaticGTFS.from_zip(settings.static_gtfs, tz=settings.timezone)
    st = gtfs.stop_times.copy()
    first = st.groupby("trip_id").head(1)
    extra = first.copy()
    extra["stop_sequence"] = st["stop_sequence"].max() + 1  # every trip ends where it started
    extra["arrival_s"] = extra["departure_s"] = st["arrival_s"].max() + 60
    gtfs.stop_times = pd.concat([st, extra], ignore_index=True)
    sched = gtfs.scheduled_stop_times([date(2026, 12, 14)])  # the day the simulator ran
    assert len(sched) > 0
    assert not sched.duplicated(["service_date", "trip_id", "stop_key"]).any()
    assert sched["stop_key"].str.contains("#1").any()


def test_a_live_trip_id_is_one_run_even_if_the_bus_turns_back():
    import numpy as np
    from shapely.geometry import LineString

    from bus_audit.config import Settings as S
    from bus_audit.geo import LocalProjection
    from bus_audit.gtfs_static import Pattern
    from bus_audit.transform.arrivals import build_runs

    proj = LocalProjection(28.6, 77.2)
    line = LineString([(0.0, 0.0), (6000.0, 0.0)])
    pattern = Pattern(shape_id="SH", route_id="R_A", line=line, stop_ids=["A", "B"], stop_dist=np.array([0.0, 6000.0]))

    class Gtfs:
        trips = pd.DataFrame({"trip_id": ["x"], "shape_id": ["SH"]})

        def __init__(self):
            self.proj = proj
            self.patterns = {"SH": pattern}

        def patterns_for_route(self, route_id):
            return [pattern]

        def nearby_patterns(self, x, y, off):
            return []

    # out 0 -> 3 km, back to 1 km, out to 5.5 km: one live trip_id, 30 s apart. Cut at reversals it would be 2 runs.
    d = np.concatenate([np.linspace(0, 3000, 20), np.linspace(3000, 1000, 15), np.linspace(1000, 5500, 30)])
    lat, lon = proj.to_latlon(d, np.zeros_like(d))
    pos = pd.DataFrame({"vehicle_id": "V1", "trip_id": "R_A_08_00_1", "route_id": "R_A", "lat": lat, "lon": lon,
                        "ts": BASE + 30 * np.arange(len(d)), "start_time": "08:00:00", "start_date": "20261218"})
    runs = build_runs(pos, Gtfs(), S())
    assert len(runs) == 1 and runs[0].live_trip_id == "R_A_08_00_1"


def test_a_block_with_a_detour_keeps_its_on_route_points():
    import numpy as np
    from shapely.geometry import LineString

    from bus_audit.config import Settings as S
    from bus_audit.geo import LocalProjection
    from bus_audit.gtfs_static import Pattern
    from bus_audit.transform.arrivals import build_runs

    proj = LocalProjection(28.6, 77.2)
    line = LineString([(0.0, 0.0), (9000.0, 0.0)])
    pattern = Pattern(shape_id="SH", route_id="R_A", line=line, stop_ids=["A", "B"], stop_dist=np.array([0.0, 9000.0]))

    class Gtfs:
        trips = pd.DataFrame({"trip_id": ["x"], "shape_id": ["SH"]})

        def __init__(self):
            self.proj, self.patterns = proj, {"SH": pattern}

        def patterns_for_route(self, route_id):
            return [pattern]

        def nearby_patterns(self, x, y, off):
            return []

    d = np.linspace(0, 9000, 40)
    y = np.zeros_like(d)
    y[12:28] = 900.0  # 16 of 40 points (40%) on a detour 900 m off the shape
    lat, lon = proj.to_latlon(d, y)
    pos = pd.DataFrame({"vehicle_id": "V1", "trip_id": "R_A_08_00_1", "route_id": "R_A", "lat": lat, "lon": lon,
                        "ts": BASE + 30 * np.arange(len(d)), "start_time": "08:00:00", "start_date": "20261218"})
    runs = build_runs(pos, Gtfs(), S())
    assert len(runs) == 1 and len(runs[0].ts) == 24  # the 16 detour points are dropped, not the whole run


def _status(m: pd.DataFrame, run_id: str = "run1"):
    row = m[m["run_id"] == run_id].iloc[0]
    return row["trip_id"] if isinstance(row["trip_id"], str) else None, row["match_confidence"], row["match_status"]


def test_start_time_gap_over_30_minutes_is_unmatched():
    sched = _sched([("A_0800", "R_A", 8 * 3600)])
    inside = match_runs(_passages(8 * 3600 + 1750, live_route="R_A", live_start_s=8 * 3600 + 1799), sched)
    outside = match_runs(_passages(8 * 3600 + 1900, live_route="R_A", live_start_s=8 * 3600 + 1801), sched)
    assert _status(inside)[0] == "A_0800"
    assert _status(outside)[0] is None and _status(outside)[2] == "no_trip_within_30min"


def test_one_trip_is_never_given_to_two_runs():
    sched = _sched([("A_0800", "R_A", 8 * 3600), ("A_0810", "R_A", 8 * 3600 + 600)])
    two = pd.concat([
        _passages(8 * 3600 + 200, live_route="R_A", live_start_s=8 * 3600 + 200),
        _passages(8 * 3600 + 260, live_route="R_A", live_start_s=8 * 3600 + 260).assign(run_id="run2", vehicle_id="V2"),
    ])
    m = match_runs(two, sched)
    assert sorted(m["trip_id"].dropna()) == ["A_0800", "A_0810"]  # both near 08:00, but only one can have it


def test_assignment_minimises_total_gap_not_the_first_best_pair():
    # trips 08:00 and 08:10. Runs start 08:06 and 08:14. Greedy "nearest first" gives 08:06 -> 08:10 (4 min)
    # and leaves 08:14 -> 08:00 (14 min); the minimum total gap is 08:06 -> 08:00 (6) + 08:14 -> 08:10 (4).
    sched = _sched([("A_0800", "R_A", 8 * 3600), ("A_0810", "R_A", 8 * 3600 + 600)])
    two = pd.concat([
        _passages(8 * 3600 + 360, live_route="R_A", live_start_s=8 * 3600 + 360),
        _passages(8 * 3600 + 840, live_route="R_A", live_start_s=8 * 3600 + 840).assign(run_id="run2", vehicle_id="V2"),
    ])
    m = match_runs(two, sched)
    assert _status(m, "run1")[0] == "A_0800" and _status(m, "run2")[0] == "A_0810"


def test_a_pair_whose_times_do_not_fit_a_line_is_unmatched():
    sched = _sched([("A_0800", "R_A", 8 * 3600)])
    p = _passages(8 * 3600, live_route="R_A", live_start_s=8 * 3600)
    p["obs_ts"] = [BASE + 8 * 3600, BASE + 8 * 3600 + 300, BASE + 8 * 3600 + 600 + 1500]  # last stop 25 min late
    m = match_runs(p, sched)
    assert _status(m)[0] is None and _status(m)[2] == "poor_fit"
    ok = _passages(8 * 3600 + 240, live_route="R_A", live_start_s=8 * 3600)  # a steady 4 min delay: spread 0
    assert _status(match_runs(ok, sched))[0] == "A_0800"


def test_high_confidence_needs_a_gap_under_half_the_headway():
    sched = _sched([("A_0800", "R_A", 8 * 3600), ("A_0810", "R_A", 8 * 3600 + 600)])  # headway 10 min
    near = match_runs(_passages(8 * 3600 + 180, live_route="R_A", live_start_s=8 * 3600 + 180), sched)
    half = match_runs(_passages(8 * 3600 + 300, live_route="R_A", live_start_s=8 * 3600 + 300), sched)
    assert _status(near)[1] == "high"
    assert _status(half)[1] == "medium"  # exactly half a headway away: could be either trip


def test_a_route_with_one_trip_a_day_cannot_be_high_confidence():
    sched = _sched([("A_0800", "R_A", 8 * 3600)])
    m = match_runs(_passages(8 * 3600, live_route="R_A", live_start_s=8 * 3600), sched)
    assert _status(m)[0] == "A_0800" and _status(m)[1] == "medium"


def test_feed_trip_id_is_high_confidence_and_observed_time_matches_are_medium():
    sched = _sched([("A_0800", "R_A", 8 * 3600), ("A_0900", "R_A", 9 * 3600)])
    forced = match_runs(_passages(8 * 3600, tagged="A_0900"), sched)
    assert _status(forced)[1] == "high"
    assert _status(match_runs(_passages(9 * 3600 + 60), sched))[1] == "medium"


def test_a_pair_hours_away_from_its_schedule_is_unmatched_even_with_no_spread():
    sched = _sched([("A_0800", "R_A", 8 * 3600)])
    stale = _passages(8 * 3600 + 3 * 3600, live_route="R_A", live_start_s=8 * 3600)  # a steady 3 h delay
    m = match_runs(stale, sched)
    assert _status(m)[0] is None and _status(m)[2] == "implausible_delay"


def _long_trip(deltas: list[float], n: int = 10):
    """A trip with n stops 5 min apart, and one run whose (observed - scheduled) at each stop is deltas[i]."""
    stops = [f"L{i}" for i in range(n)]
    start = 8 * 3600
    sched = pd.DataFrame([{
        "service_date": DAY, "trip_id": "T", "route_id": "R_A", "shape_id": "SH", "direction_id": "0", "stop_id": s, "stop_key": s,
        "stop_sequence": i + 1, "arrival_s": start + 300 * i, "departure_s": start + 300 * i,
        "sched_arr_ts": BASE + start + 300 * i, "sched_dep_ts": BASE + start + 300 * i} for i, s in enumerate(stops)])
    run = pd.DataFrame({"run_id": "run1", "vehicle_id": "V1", "shape_id": "SH", "route_id": "R_A", "tagged_trip_id": None,
                        "live_route_id": "R_A", "live_start_s": start, "live_start_date": None, "stop_id": stops, "stop_key": stops,
                        "pattern_idx": range(n), "obs_ts": [BASE + start + 300 * i + d for i, d in enumerate(deltas)]})
    return match_runs(run, sched)


def test_a_constant_offset_and_a_slow_drift_are_accepted():
    offset = _long_trip([900.0] * 10)  # 15 min late all the way
    drift = _long_trip([60 + 0.1 * 300 * i for i in range(10)])  # 1 min late at the start, losing 30 s per stop
    assert _status(offset)[2] == "matched" and _status(drift)[2] == "matched"
    assert drift["drift_slope"].iloc[0] == pytest.approx(0.1, abs=1e-6)


def test_scatter_and_a_step_are_rejected_but_a_fast_drift_is_not():
    scatter = _long_trip([0, 900, 0, 900, 0, 900, 0, 900, 0, 900])  # alternately on time and 15 min late
    step = _long_trip([0] * 5 + [1500] * 5)  # on time, then suddenly 25 min late: not one trip's behaviour
    fast = _long_trip([0.4 * 300 * i for i in range(10)])  # 2 min worse at every stop: a very slow bus, but a clean line
    assert _status(scatter)[2] == "poor_fit" and _status(step)[2] == "poor_fit"
    assert _status(fast)[2] == "matched"  # drift is the signal the project measures, not a reason to reject


def test_the_old_spread_rule_would_have_rejected_a_steady_long_drift():
    drift = _long_trip([0.15 * 300 * i for i in range(30)], n=30)  # 0 to 22 min late over 30 stops, a smooth slide
    assert drift["spread_s"].iloc[0] > 600  # the old limit on p90 - p10
    assert _status(drift)[2] == "matched"


def test_a_run_first_seen_mid_route_is_not_high_confidence():
    # two trips 20 min apart, so a 2 min start gap is well under half a headway; only where the bus is first seen differs
    def run(first_stop: int):
        stops = [f"L{i}" for i in range(10)]
        start = 8 * 3600
        rows = [{"service_date": DAY, "trip_id": t, "route_id": "R_A", "shape_id": "SH", "direction_id": "0", "stop_id": s,
                 "stop_key": s, "stop_sequence": i + 1, "arrival_s": st + 300 * i, "departure_s": st + 300 * i,
                 "sched_arr_ts": BASE + st + 300 * i, "sched_dep_ts": BASE + st + 300 * i}
                for t, st in (("T0", start), ("T1", start + 1200)) for i, s in enumerate(stops)]
        seen = list(range(first_stop, 10))
        passages = pd.DataFrame({"run_id": "run1", "vehicle_id": "V1", "shape_id": "SH", "route_id": "R_A", "tagged_trip_id": None,
                                 "live_route_id": "R_A", "live_start_s": start + 120, "live_start_date": None,
                                 "stop_id": [stops[i] for i in seen], "stop_key": [stops[i] for i in seen], "pattern_idx": seen,
                                 "obs_ts": [BASE + start + 120 + 300 * i for i in seen]})
        return match_runs(passages, pd.DataFrame(rows))

    from_origin, mid_route = run(0), run(4)
    assert _status(from_origin)[1] == "high" and from_origin["entry_offset_s"].iloc[0] == 0
    assert _status(mid_route)[0] == "T0" and _status(mid_route)[1] == "medium"
    assert mid_route["entry_offset_s"].iloc[0] == 1200
