"""Gold metrics: on-time performance, ghost trips, bunching, schedule drift and feed health."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from ..config import Settings
from ..gtfs_static import StaticGTFS, parse_gtfs_times
from ..transform.arrivals import MAX_MATCH_S, MERGE_REISSUED, service_days, trip_table
from ..transform.blocks import block_ids
from ..transform.clean import read_bronze

MIN_LIVE_RUNS = 3  # a route needs this many live runs in the recording to be audited
SKIP_END_STOPS = 2  # bunching is not judged at the first and last stops of a pattern (terminal queues, layovers)
MIN_SCHED_HEADWAY_S = 480  # a route that runs less often than every 8 min cannot bunch in a meaningful way
GHOST_MIN_TOL_S = 600  # a live start within 10 min of the scheduled start (or half a headway, if more) is the trip
GHOST_HIGH_HEADWAY_S = 1800  # ghosts on routes with a longer headway are medium: the window is wide
FEED_RESOLUTION_S = 60  # the feed updates about once a minute: closer passages cannot be told apart


def _local_hour(ts: pd.Series, tz: str) -> pd.Series:
    return pd.to_datetime(ts, unit="s", utc=True).dt.tz_convert(ZoneInfo(tz)).dt.hour


def high_confidence(arr: pd.DataFrame) -> pd.DataFrame:
    """Arrivals of runs matched to a trip with high confidence. On-time and late figures use only these."""
    if "match_confidence" not in arr:  # gold written before confidence existed
        return arr[arr["matched"]]
    return arr[arr["matched"] & (arr["match_confidence"] == "high")]


def vehicle_seen_near(ghosts: pd.DataFrame, positions: pd.DataFrame, slack_s: int = 1800) -> pd.Series:
    """True for a ghost when any live vehicle on its route was seen within slack_s of its scheduled start. Not a
    test of the ghost rule (that looks at trip starts), but of how many ghosts sit on routes with buses about."""
    by_route = {r: np.sort(g["ts"].to_numpy()) for r, g in positions.dropna(subset=["route_id"]).groupby("route_id")}
    out = []
    for g in ghosts.itertuples():
        ts = by_route.get(g.route_id)
        if ts is None:
            out.append(False)
            continue
        i = np.searchsorted(ts, g.sched_start_ts - slack_s)
        out.append(bool(i < len(ts) and ts[i] <= g.sched_start_ts + slack_s))
    return pd.Series(out, index=ghosts.index, dtype=bool)


def unobserved_windows(settings: Settings) -> list[tuple[int, int]]:
    """Stretches of the recording in which the feed was not watched: each degraded poll that was excluded, and each
    gap of more than two poll intervals between polls that were kept. A trip that starts there cannot be judged."""
    feed = np.sort(pd.read_parquet(settings.silver_dir / "positions.parquet", columns=["feed_ts"])["feed_ts"].unique())
    if len(feed) < 2:
        return []
    step = float(np.median(np.diff(feed)))
    out = [(int(a), int(b)) for a, b in zip(feed[:-1], feed[1:], strict=True) if b - a > 2 * step]
    path = settings.silver_dir / "quality.json"
    if path.exists():
        for t in json.loads(path.read_text()).get("degraded_poll_ts", []):
            out.append((int(t - step), int(t + step)))
    return sorted(out)


def on_time_by_route_hour(arr: pd.DataFrame, settings: Settings) -> pd.DataFrame:
    m = high_confidence(arr).copy()
    m["hour"] = _local_hour(m["sched_ts"], settings.timezone)
    m["on_time"] = m["delay_s"].between(settings.on_time_early_s, settings.on_time_late_s)
    out = m.groupby(["route_id", "hour"]).agg(
        arrivals=("delay_s", "size"),
        on_time_pct=("on_time", lambda s: round(100 * s.mean(), 1)),
        median_delay_s=("delay_s", "median"),
        p90_delay_s=("delay_s", lambda s: s.quantile(0.9)),
    )
    return out.reset_index()


def live_runs(settings: Settings, gtfs: StaticGTFS, positions: pd.DataFrame | None = None,
              arr: pd.DataFrame | None = None, sched: pd.DataFrame | None = None) -> pd.DataFrame:
    """Every live run in the recording: a (vehicle, trip_id) key, cut where the vehicle is silent for BLOCK_GAP_S, with reissued trip_ids merged (see blocks.py).

    ref_ts is when the run says it starts: the feed's start_time on its start_date; else, for a trip_id that is
    in the static GTFS, that trip's scheduled start; else, for a run matched to a trip by its observed times,
    that trip's scheduled start. A run with none of these has an unknown start (NaN): it counts towards route
    coverage, but cannot say that a scheduled trip was served.
    """
    pos = positions if positions is not None else pd.read_parquet(
        settings.silver_dir / "positions.parquet",
        columns=["vehicle_id", "trip_id", "route_id", "ts", "lat", "lon", "start_time", "start_date"])
    pos = pos.sort_values(["vehicle_id", "ts"])
    block, _ = block_ids(pos, merge=MERGE_REISSUED)
    pos = pos.assign(block=block)
    runs = pos.groupby("block", sort=False).agg(
        vehicle_id=("vehicle_id", "first"), live_trip_id=("trip_id", "first"), route_id=("route_id", "first"),
        first_ts=("ts", "min"), last_ts=("ts", "max"), start_time=("start_time", "first"), start_date=("start_date", "first"),
    ).reset_index(drop=True)
    start_s = parse_gtfs_times(runs["start_time"].fillna(""))
    tz = ZoneInfo(settings.timezone)
    first_local = pd.to_datetime(runs["first_ts"], unit="s", utc=True).dt.tz_convert(tz).dt.date
    day = [datetime.strptime(d, "%Y%m%d").date() if isinstance(d, str) and len(d) == 8 else f
           for d, f in zip(runs["start_date"], first_local, strict=True)]
    midnight = np.array([gtfs.service_midnight_epoch(d) for d in day], dtype=float)
    ref = midnight + start_s
    # no start_time: the static trip named by the feed, else the first sighting
    trips = gtfs.trips.set_index("trip_id")
    first_dep = gtfs.stop_times.sort_values(["trip_id", "stop_sequence"]).groupby("trip_id")["departure_s"].first()
    tagged_s = runs["live_trip_id"].map(first_dep).to_numpy(dtype=float)
    ref = np.where(np.isnan(ref), np.where(np.isnan(tagged_s), np.nan, midnight + tagged_s), ref)
    runs["ref_ts"] = ref
    runs["in_static"] = runs["live_trip_id"].isin(trips.index)
    runs["direction_id"] = pd.Series([None] * len(runs), dtype=object)
    runs["matched"] = False  # matched with high confidence: the run is explained by its trip
    if arr is None or arr.empty:
        return runs
    shape_dir = gtfs.trips.drop_duplicates("shape_id").set_index("shape_id")["direction_id"]
    r = arr.groupby("run_id").agg(
        vehicle_id=("vehicle_id", "first"), route_id=("route_id", "first"), shape_id=("shape_id", "first"),
        t0=("obs_ts", "min"), t1=("obs_ts", "max"), service_date=("service_date", "first"), trip_id=("trip_id", "first"),
        conf=("match_confidence", "first")).reset_index(drop=True).sort_values("t0")
    r["direction_id"] = r["shape_id"].map(shape_dir)
    r["matched"] = r["conf"] == "high"
    r["trip_start"] = np.nan
    if sched is not None:
        starts = trip_table(sched).set_index(["service_date", "trip_id"])["start_ts"].to_dict()
        r["trip_start"] = [starts.get(k, np.nan) for k in zip(r["service_date"], r["trip_id"], strict=True)]
    blocks = runs.reset_index().rename(columns={"index": "blk"}).sort_values("first_ts")
    m = pd.merge_asof(r, blocks[["blk", "vehicle_id", "first_ts", "last_ts"]], left_on="t0", right_on="first_ts",
                      by="vehicle_id", direction="backward")
    m = m[m["blk"].notna() & (m["t0"] <= m["last_ts"])]
    # a block with a live trip_id is one run: it takes the attributes of the run snapped from it
    keyed = runs["live_trip_id"].notna()
    first = m[m["blk"].map(keyed)].drop_duplicates("blk").set_index("blk")
    runs.loc[first.index, "direction_id"] = first["direction_id"]
    runs.loc[first.index, "matched"] = first["matched"]
    use = first.index[np.isnan(start_s[first.index.to_numpy(dtype=int)]) & ~runs.loc[first.index, "in_static"].to_numpy()]
    runs.loc[use, "ref_ts"] = first.loc[use, "trip_start"]
    # a block without one (a vehicle that sends no trip_id) may hold several runs: replace it by them
    multi = m[~m["blk"].map(keyed)]
    if len(multi):
        extra = pd.DataFrame({
            "vehicle_id": multi["vehicle_id"], "live_trip_id": None, "route_id": multi["route_id"], "first_ts": multi["t0"],
            "last_ts": multi["t1"], "start_time": None, "start_date": None, "ref_ts": multi["trip_start"], "in_static": False,
            "direction_id": multi["direction_id"], "matched": multi["matched"]})
        runs = pd.concat([runs.drop(index=multi["blk"].astype(int).unique()), extra], ignore_index=True)
    return runs


def covered_routes(live: pd.DataFrame) -> set:
    """Routes with at least MIN_LIVE_RUNS live runs in the recording. Others are 'no coverage', not ghosts."""
    n = live.groupby("route_id").size()
    return set(n[n >= MIN_LIVE_RUNS].index)


def recorded_window(settings: Settings) -> tuple[int, int]:
    """First and last feed time of the polls that were used."""
    pos = pd.read_parquet(settings.silver_dir / "positions.parquet", columns=["feed_ts"])
    return int(pos["feed_ts"].min()), int(pos["feed_ts"].max())


def coverage_by_agency(sched: pd.DataFrame, routes: pd.DataFrame, covered: set, window: tuple[int, int]) -> pd.DataFrame:
    """Static trips scheduled inside the recorded time range, split into covered and uncovered routes, per agency."""
    trips = trip_table(sched)
    lo, hi = window
    inside = trips[(trips["start_ts"] >= lo) & (trips["end_ts"] <= hi)].copy()
    agency = routes.set_index("route_id")["agency_id"].to_dict() if "agency_id" in routes else {}
    inside["agency_id"] = inside["route_id"].map(agency).fillna("?")
    inside["covered"] = inside["route_id"].isin(covered)
    out = inside.groupby("agency_id").agg(
        trips_in_window=("trip_id", "size"), covered_trips=("covered", "sum"),
        routes=("route_id", "nunique"), covered_routes=("route_id", lambda r: r[inside.loc[r.index, "covered"]].nunique()),
    ).reset_index()
    out["uncovered_trips"] = out["trips_in_window"] - out["covered_trips"]
    out["uncovered_routes"] = out["routes"] - out["covered_routes"]
    return out


def supply_vs_schedule(sched: pd.DataFrame, live: pd.DataFrame, covered: set, window: tuple[int, int], tz: str) -> pd.DataFrame:
    """Matching-free check: per covered route and local hour, scheduled trips starting against distinct live
    trip_ids starting, both inside the recorded range. Nothing is matched, so a gap here is a gap in the data
    or the timetable, not a matcher error. live_per_scheduled is NaN for hours with nothing scheduled."""
    lo, hi = window
    trips = trip_table(sched)
    trips = trips[trips["start_ts"].between(lo, hi) & trips["route_id"].isin(covered)]
    trips = trips.assign(hour=_local_hour(trips["start_ts"], tz))
    sc = trips.groupby(["route_id", "hour"]).size().rename("scheduled_starts")
    lv = live[live["ref_ts"].between(lo, hi) & live["route_id"].isin(covered)].copy()
    lv["key"] = lv["live_trip_id"].fillna(lv["vehicle_id"].astype(str) + "@" + lv["first_ts"].astype(str))
    lv["hour"] = _local_hour(lv["ref_ts"], tz)
    li = lv.groupby(["route_id", "hour"])["key"].nunique().rename("live_starts")
    out = pd.concat([sc, li], axis=1).fillna(0).astype(int).reset_index()
    out["live_per_scheduled"] = out["live_starts"] / out["scheduled_starts"].replace(0, np.nan)
    return out


def ghost_trips(sched: pd.DataFrame, live: pd.DataFrame, window: tuple[int, int],
                unobserved: list[tuple[int, int]] | None = None) -> pd.DataFrame:
    """Scheduled trips with no live trip starting near them. Nothing is matched: a trip is a ghost only if
      - its route is covered (at least MIN_LIVE_RUNS live runs in the recording),
      - it lies inside the recorded time range,
      - it does not start in a stretch the feed was not watched (degraded polls, gaps between polls), and
      - no live trip on its route starts within max(GHOST_MIN_TOL_S, half its scheduled headway) of its start.
    A live trip's start is its feed start_time (see live_runs). confidence is high when the headway is at most
    GHOST_HIGH_HEADWAY_S, since the window is then narrow compared with the gap a missing bus leaves, else medium;
    a route that runs once a day, with no headway, is medium. Runs of unknown start never suppress a ghost.
    """
    trips = trip_table(sched)
    lo, hi = window
    inside = trips[(trips["start_ts"] >= lo) & (trips["end_ts"] <= hi) & trips["route_id"].isin(covered_routes(live))]
    if unobserved:
        gaps = np.array(unobserved, dtype=float)
        start = inside["start_ts"].to_numpy(dtype=float)[:, None]
        inside = inside[~((start >= gaps[:, 0]) & (start <= gaps[:, 1])).any(axis=1)]
    by_route = {r: g for r, g in live.groupby("route_id")}
    rows = []
    for t in inside.itertuples():
        known = not np.isnan(t.headway_s)
        headway = t.headway_s if known else 2 * MAX_MATCH_S
        tol = max(GHOST_MIN_TOL_S, headway / 2)
        g = by_route.get(t.route_id)
        near = np.inf
        if g is not None:
            # a run snapped to the opposite direction of a route that has both directions does not count
            wrong_way = g["direction_id"].notna() & (g["direction_id"].astype(str) != str(t.direction_id))
            ref = g.loc[~wrong_way, "ref_ts"].dropna().to_numpy(dtype=float)
            near = float(np.abs(ref - t.start_ts).min()) if len(ref) else np.inf
        if near > tol:
            rows.append({"service_date": t.service_date, "trip_id": t.trip_id, "route_id": t.route_id, "shape_id": t.shape_id,
                         "sched_start_ts": t.start_ts, "sched_end_ts": t.end_ts, "headway_s": headway, "tolerance_s": tol,
                         "nearest_live_run_s": near,
                         "confidence": "high" if known and headway <= GHOST_HIGH_HEADWAY_S else "medium"})
    cols = ["service_date", "trip_id", "route_id", "shape_id", "sched_start_ts", "sched_end_ts", "headway_s", "tolerance_s",
            "nearest_live_run_s", "confidence"]
    return pd.DataFrame(rows, columns=cols).sort_values("sched_start_ts").reset_index(drop=True)


def bunching(arr: pd.DataFrame, sched: pd.DataFrame, settings: Settings) -> tuple[pd.DataFrame, pd.DataFrame]:
    tz = settings.timezone
    s = sched.copy()
    s["t"] = s["sched_dep_ts"]
    s = s.sort_values(["shape_id", "stop_id", "t"])
    s["sched_headway_s"] = s.groupby(["shape_id", "stop_id"])["t"].diff()
    s["hour"] = _local_hour(s["t"], tz)
    sched_hw = s.groupby(["shape_id", "stop_id", "hour"])["sched_headway_s"].median().rename("sched_headway_s")

    n_stops = sched.groupby(["shape_id", "service_date", "trip_id"]).size().groupby("shape_id").max()
    n_stops = n_stops.combine(arr.groupby("shape_id")["pattern_idx"].max() + 1, max, fill_value=0)
    inner = (arr["pattern_idx"] >= SKIP_END_STOPS) & (arr["pattern_idx"] < arr["shape_id"].map(n_stops) - SKIP_END_STOPS)
    a = arr[inner].sort_values(["shape_id", "stop_id", "obs_ts"]).copy()
    g = a.groupby(["shape_id", "stop_id"])
    a["obs_headway_s"] = g["obs_ts"].diff()
    a["leader_vehicle_id"] = g["vehicle_id"].shift()
    a["leader_trip_id"] = g["trip_id"].shift()
    a["leader_run_id"] = g["run_id"].shift()
    a["hour"] = _local_hour(a["obs_ts"], tz)
    a = a.join(sched_hw, on=["shape_id", "stop_id", "hour"])
    # Two buses closer than the feed's refresh time (same poll, or a duplicate vehicle) are not counted, and the
    # leader must be a different vehicle.
    ev = a[a["obs_headway_s"].notna() & a["sched_headway_s"].notna()
           & (a["sched_headway_s"] >= MIN_SCHED_HEADWAY_S)
           & (a["obs_headway_s"] >= FEED_RESOLUTION_S)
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


def run_breakdown(arr: pd.DataFrame, live: pd.DataFrame) -> dict:
    """Live trip_ids against runs, and how the runs were matched."""
    r = arr.groupby("run_id").agg(live_trip_id=("live_trip_id", "first") if "live_trip_id" in arr else ("run_id", "first"),
                                  confidence=("match_confidence", "first") if "match_confidence" in arr else ("matched", "first"),
                                  status=("match_status", "first") if "match_status" in arr else ("matched", "first"),
                                  basis=("match_basis", "first") if "match_basis" in arr else ("matched", "first"))
    out = {
        "live_runs": int(len(live)),
        "live_trip_ids": int(live["live_trip_id"].nunique()),
        "runs_built": int(len(r)),
        "runs_by_confidence": r["confidence"].fillna("unmatched").value_counts().to_dict(),
        "runs_by_status": r["status"].value_counts().to_dict(),
        "runs_by_basis": r["basis"].fillna("none").value_counts().to_dict(),
    }
    return {k: (v if not isinstance(v, dict) else {str(a): int(b) for a, b in v.items()}) for k, v in out.items()}


def run_metrics(settings: Settings, gtfs: StaticGTFS | None = None) -> dict:
    gtfs = gtfs or StaticGTFS.from_zip(settings.static_gtfs, tz=settings.timezone, cache_dir=settings.cache_dir)
    arr = pd.read_parquet(settings.gold_dir / "stop_arrivals.parquet")
    sched = gtfs.scheduled_stop_times(service_days(arr["obs_ts"], settings.timezone))
    gold = settings.gold_dir

    ontime = on_time_by_route_hour(arr, settings)
    window = recorded_window(settings)
    live = live_runs(settings, gtfs, arr=arr, sched=sched)
    covered = covered_routes(live)
    gaps = unobserved_windows(settings)
    ghosts = ghost_trips(sched, live, window, gaps)
    coverage = coverage_by_agency(sched, gtfs.routes, covered, window)
    supply = supply_vs_schedule(sched, live, covered, window, settings.timezone)
    events, incidents = bunching(arr, sched, settings)
    seg, trip_drift = segment_drift(arr, settings)
    health = feed_health(settings)
    positions = pd.read_parquet(settings.silver_dir / "positions.parquet", columns=["route_id", "ts"])

    for name, df in {
        "on_time_route_hour": ontime, "ghost_trips": ghosts, "coverage_by_agency": coverage, "supply_vs_schedule": supply, "bunching_events": events,
        "bunching_incidents": incidents, "segment_drift": seg, "trip_drift": trip_drift, "feed_health": health,
    }.items():
        df.to_parquet(gold / f"{name}.parquet", index=False)

    m = high_confidence(arr)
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
        "runs_matched": int(arr.loc[arr["matched"], "run_id"].nunique()),
        "runs_high_confidence": int(m["run_id"].nunique()),
        **run_breakdown(arr, live),
        "routes_covered": len(covered),
        "scheduled_starts": int(supply["scheduled_starts"].sum()),
        "live_starts": int(supply["live_starts"].sum()),
        "live_per_scheduled": round(float(supply["live_starts"].sum() / max(supply["scheduled_starts"].sum(), 1)), 2),
        "coverage_by_agency": coverage.to_dict("records"),
        "ghosts_by_confidence": ghosts["confidence"].value_counts().to_dict(),
        "ghosts_with_vehicle_on_route_30min": int(vehicle_seen_near(ghosts, positions).sum()),
        "unobserved_windows": len(gaps),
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
