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
