"""Gold metrics: on-time performance, ghost trips, bunching, schedule drift and feed health."""

from __future__ import annotations

import json
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from ..config import Settings
from ..gtfs_static import StaticGTFS
from ..transform.arrivals import service_days
from ..transform.clean import read_bronze

EDGE_S = 600  # a trip must sit fully inside the observed window, with this margin, to count as a ghost


def _local_hour(ts: pd.Series, tz: str) -> pd.Series:
    return pd.to_datetime(ts, unit="s", utc=True).dt.tz_convert(ZoneInfo(tz)).dt.hour


def on_time_by_route_hour(arr: pd.DataFrame, settings: Settings) -> pd.DataFrame:
    m = arr[arr["matched"]].copy()
    m["hour"] = _local_hour(m["sched_ts"], settings.timezone)
    m["on_time"] = m["delay_s"].between(settings.on_time_early_s, settings.on_time_late_s)
    out = m.groupby(["route_id", "hour"]).agg(
        arrivals=("delay_s", "size"),
        on_time_pct=("on_time", lambda s: round(100 * s.mean(), 1)),
        median_delay_s=("delay_s", "median"),
        p90_delay_s=("delay_s", lambda s: s.quantile(0.9)),
    )
    return out.reset_index()


def ghost_trips(arr: pd.DataFrame, sched: pd.DataFrame) -> pd.DataFrame:
    lo, hi = arr["obs_ts"].min() + EDGE_S, arr["obs_ts"].max() - EDGE_S
    trips = sched.groupby(["service_date", "trip_id"]).agg(
        route_id=("route_id", "first"), shape_id=("shape_id", "first"),
        sched_start_ts=("sched_dep_ts", "min"), sched_end_ts=("sched_arr_ts", "max"),
    ).reset_index()
    inside = trips[(trips["sched_start_ts"] >= lo) & (trips["sched_end_ts"] <= hi)]
    covered_routes = set(arr["route_id"].dropna())  # routes with no live data are a coverage gap, not ghosts
    inside = inside[inside["route_id"].isin(covered_routes)]
    seen = set(zip(arr.loc[arr["matched"], "service_date"], arr.loc[arr["matched"], "trip_id"], strict=True))
    mask = [(d, t) not in seen for d, t in zip(inside["service_date"], inside["trip_id"], strict=True)]
    ghosts = inside[mask].sort_values("sched_start_ts").reset_index(drop=True)
    # Without a trip_id in the feed, a very late bus can be matched to the next slot. A ghost
    # next to such an inferred match is "medium" confidence: the count is right, the slot may not be.
    inferred = arr[(arr["trip_id_source"] == "inferred") & (arr["match_score_s"] >= 240)].groupby("run_id").agg(
        shape_id=("shape_id", "first"), start=("sched_ts", "min"))
    conf = []
    for g in ghosts.itertuples():
        near = inferred[(inferred["shape_id"] == g.shape_id) & ((inferred["start"] - g.sched_start_ts).abs() <= 1800)]
        conf.append("medium" if len(near) else "high")
    ghosts["confidence"] = conf
    return ghosts


def bunching(arr: pd.DataFrame, sched: pd.DataFrame, settings: Settings) -> tuple[pd.DataFrame, pd.DataFrame]:
    tz = settings.timezone
    s = sched.copy()
    s["t"] = s["sched_dep_ts"]
    s = s.sort_values(["shape_id", "stop_id", "t"])
    s["sched_headway_s"] = s.groupby(["shape_id", "stop_id"])["t"].diff()
    s["hour"] = _local_hour(s["t"], tz)
    sched_hw = s.groupby(["shape_id", "stop_id", "hour"])["sched_headway_s"].median().rename("sched_headway_s")

    a = arr.sort_values(["shape_id", "stop_id", "obs_ts"]).copy()
    g = a.groupby(["shape_id", "stop_id"])
    a["obs_headway_s"] = g["obs_ts"].diff()
    a["leader_vehicle_id"] = g["vehicle_id"].shift()
    a["leader_trip_id"] = g["trip_id"].shift()
    a["leader_run_id"] = g["run_id"].shift()
    a["hour"] = _local_hour(a["obs_ts"], tz)
    a = a.join(sched_hw, on=["shape_id", "stop_id", "hour"])
    ev = a[a["obs_headway_s"].notna() & a["sched_headway_s"].notna()
           & (a["obs_headway_s"] < settings.bunching_ratio * a["sched_headway_s"])
           & (a["leader_vehicle_id"] != a["vehicle_id"])].copy()
    ev = ev[["route_id", "shape_id", "stop_id", "pattern_idx", "obs_ts", "vehicle_id", "trip_id", "run_id",
             "leader_vehicle_id", "leader_trip_id", "leader_run_id", "obs_headway_s", "sched_headway_s"]]
    if ev.empty:
        incidents = pd.DataFrame(columns=["route_id", "shape_id", "leader_run_id", "run_id", "leader_trip_id", "trip_id",
                                          "leader_vehicle_id", "vehicle_id", "start_ts", "end_ts", "stops", "min_headway_s"])
        return ev.reset_index(drop=True), incidents
    incidents = ev.groupby(["route_id", "shape_id", "leader_run_id", "run_id"], dropna=False).agg(
        leader_trip_id=("leader_trip_id", "first"), trip_id=("trip_id", "first"),
        leader_vehicle_id=("leader_vehicle_id", "first"), vehicle_id=("vehicle_id", "first"),
        start_ts=("obs_ts", "min"), end_ts=("obs_ts", "max"), stops=("stop_id", "nunique"),
        min_headway_s=("obs_headway_s", "min"),
    ).reset_index().sort_values("start_ts")
    return ev.sort_values("obs_ts").reset_index(drop=True), incidents.reset_index(drop=True)


def segment_drift(arr: pd.DataFrame, settings: Settings) -> tuple[pd.DataFrame, pd.DataFrame]:
    m = arr[arr["matched"]].sort_values(["run_id", "stop_sequence"]).copy()
    g = m.groupby("run_id")
    m["to_stop_id"] = g["stop_id"].shift(-1)
    m["to_seq"] = g["stop_sequence"].shift(-1)
    m["obs_seg_s"] = g["obs_ts"].shift(-1) - m["obs_ts"]
    m["sched_seg_s"] = g["sched_ts"].shift(-1) - m["sched_ts"]
    m["hour"] = _local_hour(m["sched_ts"], settings.timezone)
    seg = m[(m["to_seq"] - m["stop_sequence"]) == 1]
    seg_out = seg.groupby(["route_id", "shape_id", "stop_id", "to_stop_id", "stop_sequence", "hour"]).agg(
        samples=("obs_seg_s", "size"), obs_median_s=("obs_seg_s", "median"), sched_median_s=("sched_seg_s", "median"),
    ).reset_index().rename(columns={"stop_id": "from_stop_id", "stop_sequence": "from_seq"})
    seg_out["drift_s"] = seg_out["obs_median_s"] - seg_out["sched_median_s"]

    # end-to-end drift for runs that cover the full pattern
    n_stops = arr.groupby("shape_id")["pattern_idx"].max() + 1
    full = g.agg(route_id=("route_id", "first"), shape_id=("shape_id", "first"), trip_id=("trip_id", "first"),
                 first_idx=("pattern_idx", "min"), last_idx=("pattern_idx", "max"),
                 obs_start=("obs_ts", "min"), obs_end=("obs_ts", "max"),
                 sched_start=("sched_ts", "min"), sched_end=("sched_ts", "max")).reset_index()
    full = full[(full["first_idx"] == 0) & (full["last_idx"] == full["shape_id"].map(n_stops) - 1)].copy()
    full["obs_total_s"] = full["obs_end"] - full["obs_start"]
    full["sched_total_s"] = full["sched_end"] - full["sched_start"]
    full["drift_s"] = full["obs_total_s"] - full["sched_total_s"]
    full["hour"] = _local_hour(full["sched_start"], settings.timezone)
    trip_out = full.groupby(["route_id", "shape_id", "hour"]).agg(
        trips=("drift_s", "size"), obs_median_s=("obs_total_s", "median"), sched_median_s=("sched_total_s", "median"),
        drift_median_s=("drift_s", "median"),
    ).reset_index()
    return seg_out, trip_out


def feed_health(settings: Settings, bucket_s: int = 300) -> pd.DataFrame:
    raw = read_bronze(settings.bronze_dir)
    if raw.empty:
        return pd.DataFrame()
    raw["bucket"] = (raw["feed_ts"] // bucket_s) * bucket_s
    raw["lag_s"] = raw["feed_ts"] - raw["ts"]
    out = raw.groupby("bucket").agg(
        messages=("vehicle_id", "size"), vehicles=("vehicle_id", "nunique"),
        median_lag_s=("lag_s", "median"), p95_lag_s=("lag_s", lambda s: s.quantile(0.95)),
        missing_trip_id_pct=("trip_id", lambda s: round(100 * (s.isna() | (s == "")).mean(), 1)),
    )
    seen = raw.groupby(["vehicle_id", "bucket"]).size().unstack(fill_value=0) > 0
    first = seen.idxmax(axis=1)
    last = seen.iloc[:, ::-1].idxmax(axis=1)
    cols = np.array(seen.columns)
    active = (cols[None, :] >= first.to_numpy()[:, None]) & (cols[None, :] <= last.to_numpy()[:, None])
    silent = active & ~seen.to_numpy()
    out["active_vehicles"] = active.sum(axis=0)
    out["silent_vehicles"] = silent.sum(axis=0)
    out["silent_pct"] = np.round(100 * out["silent_vehicles"] / np.maximum(out["active_vehicles"], 1), 1)
    return out.reset_index()


def _headline(trip_drift: pd.DataFrame, gtfs: StaticGTFS, min_trips: int) -> dict | None:
    d = trip_drift[trip_drift["trips"] >= min_trips]
    if d.empty:
        return None
    row = d.loc[d["drift_median_s"].abs().idxmax()]
    names = gtfs.routes.set_index("route_id")["route_short_name"].to_dict() if "route_short_name" in gtfs.routes else {}
    name = names.get(row["route_id"], row["route_id"])
    mins = row["drift_median_s"] / 60
    word = "too fast" if mins > 0 else "too slow"
    dirs = gtfs.trips.drop_duplicates("shape_id").set_index("shape_id")["direction_id"].to_dict()
    direction = {"0": "outbound", "1": "inbound"}.get(str(dirs.get(row["shape_id"], "")), row["shape_id"])
    h = int(row["hour"])
    return {
        "route_id": row["route_id"], "route_name": name, "shape_id": row["shape_id"], "hour": h,
        "drift_min": round(float(mins), 1), "trips": int(row["trips"]),
        "direction": direction,
        "text": (f"Route {name} ({direction}) timetable is wrong by {abs(mins):.0f} min at "
                 f"{h:02d}:00-{(h + 1) % 24:02d}:00: the timetable is {word} (median of {int(row['trips'])} trips)."),
    }


def run_metrics(settings: Settings, gtfs: StaticGTFS | None = None) -> dict:
    gtfs = gtfs or StaticGTFS.from_zip(settings.static_gtfs, tz=settings.timezone, cache_dir=settings.cache_dir)
    arr = pd.read_parquet(settings.gold_dir / "stop_arrivals.parquet")
    sched = gtfs.scheduled_stop_times(service_days(arr["obs_ts"], settings.timezone))
    gold = settings.gold_dir

    ontime = on_time_by_route_hour(arr, settings)
    ghosts = ghost_trips(arr, sched)
    events, incidents = bunching(arr, sched, settings)
    seg, trip_drift = segment_drift(arr, settings)
    health = feed_health(settings)

    for name, df in {
        "on_time_route_hour": ontime, "ghost_trips": ghosts, "bunching_events": events,
        "bunching_incidents": incidents, "segment_drift": seg, "trip_drift": trip_drift, "feed_health": health,
    }.items():
        df.to_parquet(gold / f"{name}.parquet", index=False)

    m = arr[arr["matched"]]
    on_time = m["delay_s"].between(settings.on_time_early_s, settings.on_time_late_s)
    scorecard = []
    for route_id, r in m.groupby("route_id"):
        scorecard.append({
            "route_id": route_id,
            "trips_observed": int(r["trip_id"].nunique()),
            "on_time_pct": round(100 * float(on_time[r.index].mean()), 1),
            "median_delay_s": float(r["delay_s"].median()),
            "ghost_trips": int((ghosts["route_id"] == route_id).sum()),
            "bunching_incidents": int((incidents["route_id"] == route_id).sum()),
        })
    pd.DataFrame(scorecard).to_parquet(gold / "route_scorecard.parquet", index=False)

    quality_path = settings.silver_dir / "quality.json"
    summary = {
        "window_start_ts": int(arr["obs_ts"].min()),
        "window_end_ts": int(arr["obs_ts"].max()),
        "arrivals": int(len(arr)),
        "runs": int(arr["run_id"].nunique()),
        "runs_matched": int(m["run_id"].nunique()),
        "trip_id_from_feed_pct": round(100 * float((arr["trip_id_source"] == "feed").mean()), 1),
        "on_time_pct": round(100 * float(on_time.mean()), 1) if len(m) else None,
        "ghost_trips": int(len(ghosts)),
        "bunching_incidents": int(len(incidents)),
        "headline": _headline(trip_drift, gtfs, settings.min_samples_for_correction),
        "quality": json.loads(quality_path.read_text()) if quality_path.exists() else {},
    }
    (gold / "summary.json").write_text(json.dumps(summary, indent=2, default=str))
    return summary


def load_gold(settings: Settings, name: str) -> pd.DataFrame:
    path = Path(settings.gold_dir) / f"{name}.parquet"
    return pd.read_parquet(path) if path.exists() else pd.DataFrame()
