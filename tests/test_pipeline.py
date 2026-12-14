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
    assert set(truth["late_trips"]) <= involved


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
