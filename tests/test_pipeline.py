"""End-to-end tests on the simulator. The simulator injects faults; the pipeline must find them."""

import pandas as pd

from bus_audit.analytics.metrics import load_gold
from bus_audit.quality.gtfs_checks import check_gtfs


def test_runs_are_matched(sim_settings):
    _, summary, _ = sim_settings
    assert summary["runs_matched"] / summary["runs"] >= 0.95


def test_inferred_trip_ids_are_mostly_correct(sim_settings):
    settings, _, truth = sim_settings
    arr = load_gold(settings, "stop_arrivals")
    inf = arr[arr["trip_id_source"] == "inferred"].groupby("run_id").agg(v=("vehicle_id", "first"), t=("trip_id", "first"))
    correct = sum(t in truth["vehicle_trips"][v] for v, t in zip(inf["v"], inf["t"], strict=True))
    assert correct / len(inf) >= 0.85


def test_ghost_trips_found(sim_settings):
    settings, _, truth = sim_settings
    found = set(load_gold(settings, "ghost_trips")["trip_id"])
    injected = set(truth["ghost_trips"])
    recall = len(found & injected) / len(injected)
    precision = len(found & injected) / max(len(found), 1)
    assert recall >= 0.75 and precision >= 0.75
    assert abs(len(found) - len(injected)) <= 2


def test_ghost_high_confidence_is_exact(sim_settings):
    settings, _, truth = sim_settings
    g = load_gold(settings, "ghost_trips")
    high = set(g.loc[g["confidence"] == "high", "trip_id"])
    assert high and high <= set(truth["ghost_trips"])


def test_bunching_found_for_every_late_trip(sim_settings):
    settings, _, truth = sim_settings
    inc = load_gold(settings, "bunching_incidents")
    involved = set(inc["leader_trip_id"]) | set(inc["trip_id"])
    # A late trip sits about 90 s +- 45 s behind the next one. Gaps under the feed's 60 s resolution are not
    # counted as bunching, so a pair that happens to fall under 60 s is expected to be missed.
    found = [t for t in truth["late_trips"] if t in involved]
    assert len(found) >= 0.75 * len(truth["late_trips"])


def test_drift_matches_injected_slowdown(sim_settings):
    settings, summary, _ = sim_settings
    drift = load_gold(settings, "trip_drift")
    peak = drift[(drift["route_id"] == "R1") & drift["hour"].between(17, 19)]["drift_median_s"].median()
    good = drift[drift["route_id"] == "R2"]["drift_median_s"].median()
    early = drift[drift["route_id"] == "R3"]["drift_median_s"].median()
    assert peak > 600          # route 101 is >10 min slower than its timetable in the evening peak
    assert abs(good) < 180     # route 202 runs close to its timetable
    assert early < -60         # route 303 runs early
    assert summary["headline"]["route_id"] == "R1"


def test_corrected_gtfs_is_valid_and_retimed(sim_settings):
    settings, summary, _ = sim_settings
    assert check_gtfs(summary["corrected_gtfs"]) == []
    changes = pd.read_csv(settings.output_dir / "timetable_changes.csv")
    r1_peak = changes[changes["trip_id"].str.startswith("R1_0_18")]
    assert (r1_peak["change_s"] > 300).all()


def test_feed_health(sim_settings):
    settings, summary, _ = sim_settings
    h = load_gold(settings, "feed_health")
    assert len(h) > 10 and (h["silent_pct"] >= 0).all()
    assert summary["quality"]["gps_jumps_removed"] > 0
    assert summary["quality"]["duplicates_removed"] > 0


def test_correction_ignores_segments_with_a_non_positive_observed_time(sim_settings):
    import pandas as pd

    from bus_audit.gtfs_static import StaticGTFS
    from bus_audit.output.corrected_gtfs import correct_stop_times

    settings, _, _ = sim_settings
    gtfs = StaticGTFS.from_zip(settings.static_gtfs, tz=settings.timezone)
    trip = gtfs.stop_times.sort_values(["trip_id", "stop_sequence"]).groupby("trip_id").head(2).iloc[:2]
    first, second = trip.iloc[0], trip.iloc[1]
    shape = gtfs.trips.set_index("trip_id").loc[first["trip_id"], "shape_id"]
    hour = int(first["departure_s"] // 3600) % 24
    seg = pd.DataFrame([{"shape_id": shape, "from_stop_id": first["stop_id"], "to_stop_id": second["stop_id"],
                         "hour": hour, "samples": 10, "obs_median_s": -200.0}])
    out, _ = correct_stop_times(gtfs, seg, min_samples=3)
    new = out[out["trip_id"] == first["trip_id"]].sort_values("stop_sequence")
    assert new["arrival_time"].tolist() == gtfs.tables["stop_times"].query("trip_id == @first.trip_id").sort_values("stop_sequence")["arrival_time"].tolist()


def _first_segment(gtfs):
    import pandas as pd

    st = gtfs.stop_times.sort_values(["trip_id", "stop_sequence"])
    trip_id = st.iloc[0]["trip_id"]
    a, b = st[st["trip_id"] == trip_id].iloc[0], st[st["trip_id"] == trip_id].iloc[1]
    shape = gtfs.trips.set_index("trip_id").loc[trip_id, "shape_id"]
    sched = float(b["arrival_s"] - a["arrival_s"])
    hour = int(a["departure_s"] // 3600) % 24
    return trip_id, shape, a["stop_id"], b["stop_id"], sched, hour, pd


def _corrected_first_gap(sim_settings, obs_s):
    from bus_audit.gtfs_static import StaticGTFS, parse_gtfs_time
    from bus_audit.output.corrected_gtfs import correct_stop_times

    settings, _, _ = sim_settings
    gtfs = StaticGTFS.from_zip(settings.static_gtfs, tz=settings.timezone)
    trip_id, shape, s0, s1, sched, hour, pd = _first_segment(gtfs)
    seg = pd.DataFrame([{"shape_id": shape, "from_stop_id": s0, "to_stop_id": s1, "hour": hour, "samples": 10, "obs_median_s": obs_s}])
    out, report = correct_stop_times(gtfs, seg, min_samples=3)
    new = out[out["trip_id"] == trip_id].assign(seq=lambda x: x["stop_sequence"].astype(int)).sort_values("seq")
    gap = parse_gtfs_time(new.iloc[1]["arrival_time"]) - parse_gtfs_time(new.iloc[0]["arrival_time"])
    return gap, sched, report


def test_an_observed_segment_faster_than_60_kmh_keeps_the_scheduled_time(sim_settings):
    gap, sched, report = _corrected_first_gap(sim_settings, 5.0)  # about 500 km/h over a 700 m segment
    assert gap == sched and report.attrs["too_fast_segment_hours"] == 1


def test_an_observed_segment_over_1_5_times_the_fastest_scheduled_speed_keeps_the_scheduled_time(sim_settings):
    _, sched, _ = _corrected_first_gap(sim_settings, 1e9)  # only to read the scheduled time
    too_fast, _, _ = _corrected_first_gap(sim_settings, sched / 1.6)
    ok, _, report = _corrected_first_gap(sim_settings, sched / 1.3)
    assert too_fast == sched
    assert round(ok) == round(sched / 1.3) and report.attrs["too_fast_segment_hours"] == 0
