"""Silver -> gold: snap GPS points to route shapes, split them into runs, find the time each run
passes each stop, and match each run to a scheduled trip.

Steps
  1. Split each vehicle's points into blocks (trip_id change or a gap > 10 min).
  2. Blocks with a trip_id use the trip's shape. Blocks without one are split again where the
     direction of travel changes, and each piece gets the shape with the most forward progress.
  3. Snap points to the shape (distance along + offset). Drop points too far from the shape.
  4. Stop passage time = first time the (monotonic) distance along the shape reaches the stop.
  5. Match runs to scheduled trips. Tagged runs keep their trip. Untagged runs are matched
     one-to-one by the smallest median time difference (greedy, best score first).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import shapely

from ..config import Settings
from ..gtfs_static import Pattern, StaticGTFS, parse_gtfs_time
from ..quality.schemas import arrivals_schema, validate

BLOCK_GAP_S = 600
REVERSAL_M = 200.0
ORIGIN_TOL_M = 25.0
START_TOL_M = 60.0
END_TOL_M = 40.0
MAX_MATCH_S = 1800
EARLY_LIMIT_S = 180
EARLY_WEIGHT = 2.5


@dataclass
class Run:
    run_id: str
    vehicle_id: str
    pattern: Pattern
    tagged_trip_id: str | None
    ts: np.ndarray
    dist: np.ndarray
    lat: np.ndarray
    lon: np.ndarray
    # what the feed says about the trip (may be wrong or missing); used to narrow trip matching
    live_route_id: str | None = None
    live_start_s: float | None = None  # trip start_time, seconds after midnight of the service day
    live_start_date: str | None = None  # YYYYMMDD
    live_trip_id: str | None = None  # the feed's own trip_id (unique per vehicle trip on the Delhi feed)


def _first_value(blk: pd.DataFrame, col: str):
    if col not in blk:
        return None
    vals = blk[col].dropna()
    return vals.iloc[0] if len(vals) else None


def _project(gtfs: StaticGTFS, pattern: Pattern, lat: np.ndarray, lon: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    x, y = gtfs.proj.to_xy(lat, lon)
    pts = shapely.points(x, y)
    return shapely.line_locate_point(pattern.line, pts), shapely.distance(pattern.line, pts)


def _split_by_direction(dist: np.ndarray, threshold_m: float = REVERSAL_M) -> list[np.ndarray]:
    """Split where the vehicle turns back by more than threshold_m (zig-zag pivots).

    A small threshold would cut a trip at every dwell because of GPS noise, so the split
    needs a real reversal of a few hundred metres, as at a terminal.
    """
    n = len(dist)
    if n < 2:
        return [np.arange(n)]
    cuts: list[int] = []
    pivot, extreme, direction = 0, 0, 0
    for i in range(1, n):
        if direction == 0:
            if dist[i] - dist[pivot] > threshold_m:
                direction, extreme = 1, i
            elif dist[pivot] - dist[i] > threshold_m:
                direction, extreme = -1, i
        elif direction == 1:
            if dist[i] >= dist[extreme]:
                extreme = i
            elif dist[extreme] - dist[i] > threshold_m:
                cuts.append(extreme + 1)
                pivot, extreme, direction = extreme, i, -1
        else:
            if dist[i] <= dist[extreme]:
                extreme = i
            elif dist[i] - dist[extreme] > threshold_m:
                cuts.append(extreme + 1)
                pivot, extreme, direction = extreme, i, 1
    return np.split(np.arange(n), cuts)


def build_runs(pos: pd.DataFrame, gtfs: StaticGTFS, settings: Settings) -> list[Run]:
    trip_shape = gtfs.trips.set_index("trip_id")["shape_id"].to_dict()
    max_off = settings.max_snap_offset_m
    runs: list[Run] = []
    pos = pos.sort_values(["vehicle_id", "ts"])
    for vehicle_id, v in pos.groupby("vehicle_id", sort=False):
        trip_key = v["trip_id"].fillna("")
        new_block = (trip_key != trip_key.shift()) | (v["ts"].diff() > BLOCK_GAP_S)
        for _, blk in v.groupby(new_block.cumsum()):
            lat, lon, ts = blk["lat"].to_numpy(), blk["lon"].to_numpy(), blk["ts"].to_numpy()
            tagged = blk["trip_id"].iloc[0]
            live_trip = tagged if isinstance(tagged, str) and tagged else None
            live_route = _first_value(blk, "route_id")
            live_start = _first_value(blk, "start_time")
            live_start_s = parse_gtfs_time(live_start) if live_start else None
            if live_start_s is not None and np.isnan(live_start_s):
                live_start_s = None
            live_start_date = _first_value(blk, "start_date")
            if isinstance(tagged, str) and tagged in trip_shape and trip_shape[tagged] in gtfs.patterns:
                pieces = [(np.arange(len(blk)), gtfs.patterns[trip_shape[tagged]])]
            else:
                tagged = None
                route_id = blk["route_id"].dropna()
                cands = gtfs.patterns_for_route(route_id.iloc[0]) if len(route_id) else []
                keyed = live_trip is not None
                if not cands:
                    x0, y0 = gtfs.proj.to_xy(lat[len(lat) // 2], lon[len(lon) // 2])
                    cands = gtfs.nearby_patterns(float(x0), float(y0), max_off)
                if not cands:
                    continue
                d0, _ = _project(gtfs, cands[0], lat, lon)
                pieces = []
                # A live (vehicle, trip_id) is one trip: do not cut it where the direction seems to change.
                # Without a trip_id the vehicle's track is cut at reversals, as before.
                for idx in ([np.arange(len(blk))] if keyed else _split_by_direction(d0)):
                    if len(idx) < 3:
                        continue
                    best, best_prog = None, 0.0
                    for p in cands:
                        d, off = _project(gtfs, p, lat[idx], lon[idx])
                        ok = off <= max_off
                        if ok.mean() < 0.8:
                            continue
                        prog = d[ok][-1] - d[ok][0]
                        if prog > best_prog:
                            best, best_prog = p, prog
                    if best is not None and best_prog >= min(1000.0, 0.3 * best.line.length):
                        pieces.append((idx, best))
            for idx, pattern in pieces:
                d, off = _project(gtfs, pattern, lat[idx], lon[idx])
                ok = off <= max_off
                if ok.sum() < 3:
                    continue
                runs.append(
                    Run(
                        run_id=f"{vehicle_id}:{int(ts[idx][ok][0])}",
                        vehicle_id=str(vehicle_id),
                        pattern=pattern,
                        tagged_trip_id=tagged,
                        ts=ts[idx][ok],
                        dist=d[ok],
                        lat=lat[idx][ok],
                        lon=lon[idx][ok],
                        live_route_id=live_route,
                        live_start_s=live_start_s,
                        live_start_date=live_start_date,
                        live_trip_id=live_trip,
                    )
                )
    return runs


def _visit_keys(stop_ids) -> list[str]:
    """stop_id for the first visit, stop_id#1, stop_id#2 ... for later visits (same rule as gtfs_static.stop_keys)."""
    seen: dict[str, int] = {}
    out = []
    for s in stop_ids:
        n = seen.get(s, 0)
        seen[s] = n + 1
        out.append(s if n == 0 else f"{s}#{n}")
    return out


def stop_passages(run: Run) -> pd.DataFrame:
    dist = np.maximum.accumulate(run.dist)  # GPS noise can move a bus backwards; buses do not
    xp, first = np.unique(dist, return_index=True)
    fp = run.ts[first].astype(float)
    rows = []
    keys = _visit_keys(run.pattern.stop_ids)
    for k, (stop_id, s) in enumerate(zip(run.pattern.stop_ids, run.pattern.stop_dist, strict=True)):
        if k == 0 and dist[0] <= s + ORIGIN_TOL_M:
            # origin: use the departure time = last time the bus is still at the first stop
            t = float(run.ts[np.flatnonzero(dist <= s + ORIGIN_TOL_M)[-1]])
        elif s < xp[0]:
            if xp[0] - s > START_TOL_M:
                continue
            t = fp[0]
        elif s > xp[-1]:
            if s - xp[-1] > END_TOL_M:
                continue
            t = fp[-1]
        else:
            t = float(np.interp(s, xp, fp))
        rows.append((run.run_id, run.vehicle_id, run.pattern.shape_id, run.pattern.route_id,
                     run.tagged_trip_id, run.live_route_id, run.live_start_s, run.live_start_date,
                     run.live_trip_id, stop_id, keys[k], k, t))
    return pd.DataFrame(rows, columns=["run_id", "vehicle_id", "shape_id", "route_id", "tagged_trip_id",
                                       "live_route_id", "live_start_s", "live_start_date",
                                       "live_trip_id", "stop_id", "stop_key", "pattern_idx", "obs_ts"])


def service_days(ts: pd.Series, tz: str) -> list[date]:
    local = pd.to_datetime(ts, unit="s", utc=True).dt.tz_convert(ZoneInfo(tz)).dt.date
    days = set(local.unique())
    days |= {d - timedelta(days=1) for d in days}  # trips that started before midnight
    return sorted(days)


def _trip_prior(keys: list, trip_route: np.ndarray, trip_start_s: np.ndarray, pr: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
    """Use the feed's own route_id and trip start_time to narrow the trips a run may match.

    Returns (allowed, penalty_s). Each step is skipped when it would leave no trip, so a wrong or
    missing value never blocks a match; the run then falls back to matching on observed times alone.
      1. same route_id as the feed says;
      2. scheduled first departure within MAX_MATCH_S of the feed's start_time (on the feed's
         start_date, when it gives one).
    penalty_s = |scheduled first departure - feed start_time|. It is added to the cost when ranking
    trips, so that between two trips that fit the observed times, the one that starts nearest to
    the feed's start_time wins. It is 0 when the feed gives no start_time.
    """
    allowed = np.ones(len(keys), dtype=bool)
    penalty = np.zeros(len(keys))
    live_route = pr["live_route_id"].iloc[0] if "live_route_id" in pr else None
    if isinstance(live_route, str):
        same_route = trip_route == live_route
        if same_route.any():
            allowed = same_route
    start_s = pr["live_start_s"].iloc[0] if "live_start_s" in pr else None
    if start_s is not None and not pd.isna(start_s):
        near = np.abs(trip_start_s - float(start_s)) <= MAX_MATCH_S
        start_date = pr["live_start_date"].iloc[0] if "live_start_date" in pr else None
        if isinstance(start_date, str):
            near &= np.array([k[0].replace("-", "") == start_date for k in keys])
        if (allowed & near).any():
            allowed = allowed & near
        penalty = np.nan_to_num(np.abs(trip_start_s - float(start_s)), nan=0.0)
    return allowed, penalty


def match_runs(passages: pd.DataFrame, sched: pd.DataFrame) -> pd.DataFrame:
    """Return run_id -> (trip_id, service_date, score_s)."""
    sched = sched.copy()
    first_seq = sched.groupby(["service_date", "trip_id"])["stop_sequence"].transform("min")
    is_first = sched["stop_sequence"] == first_seq
    sched["sched_ts"] = np.where(is_first, sched["sched_dep_ts"], sched["sched_arr_ts"])
    sched_by_shape = {k: g for k, g in sched.groupby("shape_id")}  # group once, not once per shape
    candidates = []
    for shape_id, p_shape in passages.groupby("shape_id"):
        s_shape = sched_by_shape.get(shape_id)
        if s_shape is None or s_shape.empty:
            continue
        mat = s_shape.pivot_table(index=["service_date", "trip_id"], columns="stop_key", values="sched_ts", aggfunc="first")
        keys = list(mat.index)
        cols = {c: i for i, c in enumerate(mat.columns)}
        values = mat.to_numpy(dtype=float)
        firsts = s_shape[s_shape["stop_sequence"] == s_shape.groupby(["service_date", "trip_id"])["stop_sequence"].transform("min")]
        firsts = firsts.drop_duplicates(["service_date", "trip_id"]).set_index(["service_date", "trip_id"]).reindex(mat.index)
        trip_route = firsts["route_id"].to_numpy(dtype=object) if "route_id" in firsts else np.full(len(keys), None, dtype=object)
        trip_start_s = firsts["departure_s"].to_numpy(dtype=float) if "departure_s" in firsts else np.full(len(keys), np.nan)
        for run_id, pr in p_shape.groupby("run_id"):
            col_idx = [cols[s] for s in pr["stop_key"] if s in cols]
            obs = np.array([t for s, t in zip(pr["stop_key"], pr["obs_ts"], strict=True) if s in cols])
            if not col_idx:
                continue
            with np.errstate(all="ignore"):
                raw = obs - values[:, col_idx]
                # buses are often very late but seldom very early, so early matches cost more
                cost = np.where(raw < -EARLY_LIMIT_S, EARLY_WEIGHT * np.abs(raw), np.abs(raw))
                diff = np.nanmedian(cost, axis=1)
            tagged = pr["tagged_trip_id"].iloc[0]
            if isinstance(tagged, str):
                opts = [i for i, k in enumerate(keys) if k[1] == tagged and not np.isnan(diff[i])]
                if opts:
                    i = min(opts, key=lambda j: diff[j])
                    candidates.append((-1.0, run_id, keys[i], float(diff[i])))  # forced: priority first
                continue
            allowed, penalty = _trip_prior(keys, trip_route, trip_start_s, pr)
            rank = np.where(allowed, diff + penalty, np.nan)
            for i in np.argsort(rank)[:4]:  # NaN sorts last
                if not np.isnan(rank[i]) and diff[i] <= MAX_MATCH_S:
                    candidates.append((float(rank[i]), run_id, keys[i], float(diff[i])))
    candidates.sort(key=lambda c: c[0])
    used_runs, used_trips, out = set(), set(), []
    for _, run_id, key, score in candidates:
        if run_id in used_runs or key in used_trips:
            continue
        used_runs.add(run_id)
        used_trips.add(key)
        out.append((run_id, key[1], key[0], score))
    return pd.DataFrame(out, columns=["run_id", "trip_id", "service_date", "match_score_s"])


def compute_arrivals(pos: pd.DataFrame, gtfs: StaticGTFS, settings: Settings) -> tuple[pd.DataFrame, pd.DataFrame]:
    runs = build_runs(pos, gtfs, settings)
    if not runs:
        raise ValueError("No vehicle runs could be snapped to the GTFS shapes. Check that the static GTFS matches the feed.")
    passages = pd.concat([stop_passages(r) for r in runs], ignore_index=True)
    days = service_days(pos["ts"], settings.timezone)
    sched = gtfs.scheduled_stop_times(days)
    matches = match_runs(passages, sched)
    passages = passages.drop(columns=["live_route_id", "live_start_s", "live_start_date"])
    arr = passages.merge(matches, on="run_id", how="left")
    sched_cols = sched[["service_date", "trip_id", "stop_key", "stop_sequence", "sched_arr_ts", "sched_dep_ts"]]
    arr = arr.merge(sched_cols, on=["service_date", "trip_id", "stop_key"], how="left")
    sched_min = sched.groupby(["service_date", "trip_id"])["stop_sequence"].min().rename("trip_first_seq")
    arr = arr.merge(sched_min, left_on=["service_date", "trip_id"], right_index=True, how="left")
    is_origin = arr["stop_sequence"] == arr["trip_first_seq"]
    arr["sched_ts"] = np.where(is_origin, arr["sched_dep_ts"], arr["sched_arr_ts"])
    arr["delay_s"] = arr["obs_ts"] - arr["sched_ts"]
    arr["matched"] = arr["trip_id"].notna()
    arr["trip_id_source"] = np.where(arr["tagged_trip_id"].notna(), "feed", np.where(arr["matched"], "inferred", "none"))
    arr = arr.drop(columns=["trip_first_seq", "sched_arr_ts", "sched_dep_ts"])
    arr["obs_ts"] = arr["obs_ts"].round().astype("int64")

    snapped = pd.concat(
        [pd.DataFrame({"run_id": r.run_id, "vehicle_id": r.vehicle_id, "shape_id": r.pattern.shape_id,
                       "route_id": r.pattern.route_id, "ts": r.ts, "lat": r.lat, "lon": r.lon, "dist_m": r.dist})
         for r in runs], ignore_index=True)
    snapped = snapped.merge(matches[["run_id", "trip_id"]], on="run_id", how="left")
    return arr.sort_values(["route_id", "shape_id", "stop_id", "obs_ts"]).reset_index(drop=True), snapped


def run_arrivals(settings: Settings, gtfs: StaticGTFS | None = None) -> tuple[Path, int]:
    gtfs = gtfs or StaticGTFS.from_zip(settings.static_gtfs, tz=settings.timezone, cache_dir=settings.cache_dir)
    pos = pd.read_parquet(settings.silver_dir / "positions.parquet")
    arr, snapped = compute_arrivals(pos, gtfs, settings)
    validate(arr, arrivals_schema, "stop_arrivals")
    settings.gold_dir.mkdir(parents=True, exist_ok=True)
    out = settings.gold_dir / "stop_arrivals.parquet"
    arr.to_parquet(out, index=False)
    snapped.to_parquet(settings.silver_dir / "snapped_positions.parquet", index=False)
    return out, len(arr)
