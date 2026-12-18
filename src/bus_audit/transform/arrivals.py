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

import logging
from collections import Counter
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import shapely
from scipy.optimize import linear_sum_assignment
from scipy.stats import theilslopes

from ..config import Settings
from ..gtfs_static import Pattern, StaticGTFS, parse_gtfs_time
from ..quality.schemas import arrivals_schema, validate
from .blocks import block_ids

log = logging.getLogger(__name__)

MERGE_REISSUED = True
# Share of a block's points that must lie within the snap tolerance of a pattern. 0.5 is the median-distance rule:
# the median point is on the shape, and the points that are not (detours, depot legs) are dropped from the run.
# Chosen on the real recording by comparing 0.8, 0.6 and 0.5: the extra runs fit their trips as well as the
# rest (see RESULTS.md), so a stricter rule only throws away usable buses.
MIN_SNAP_FRACTION = 0.5
REVERSAL_M = 200.0
ORIGIN_TOL_M = 25.0
START_TOL_M = 60.0
END_TOL_M = 40.0
MAX_MATCH_S = 1800  # a run and a trip more than 30 min apart in start time are not the same trip
MAX_RESIDUAL_S = 300  # p90 of |residual| around the line of (observed - scheduled) against time: scatter is not a fit
MIN_COMMON_STOPS = 3
MAX_ENTRY_OFFSET_S = 120  # for high confidence the run must be seen within 2 min (of schedule) of the trip's start
MAX_DELAY_S = 7200  # no stop of a pair may be observed more than 2 h from its schedule (the arrivals schema limit)
MATCH_COLUMNS = ["run_id", "trip_id", "service_date", "match_score_s", "start_gap_s", "spread_s", "drift_slope",
                 "fit_residual_s", "entry_offset_s", "match_confidence", "match_basis", "match_status"]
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
    skipped: Counter = Counter()  # why a block of positions did not become a run (logged at the end)
    pos = pos.sort_values(["vehicle_id", "ts"])
    pos["block"], stats = block_ids(pos, merge=MERGE_REISSUED)
    log.info("live keys %d, blocks %d, runs after merging reissued trip_ids %d", stats["keys"], stats["blocks"], stats["runs"])
    for vehicle_id, v in pos.groupby("vehicle_id", sort=False):
        for _, blk in v.groupby(v["block"]):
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
                    skipped["no shape for the route or nearby"] += 1
                    continue
                d0, _ = _project(gtfs, cands[0], lat, lon)
                pieces = []
                # A live (vehicle, trip_id) is one trip: do not cut it where the direction seems to change.
                # Without a trip_id the vehicle's track is cut at reversals, as before.
                for idx in ([np.arange(len(blk))] if keyed else _split_by_direction(d0)):
                    if len(idx) < 3:
                        skipped["fewer than 3 points"] += 1
                        continue
                    best, best_prog, any_fit = None, 0.0, False
                    for p in cands:
                        d, off = _project(gtfs, p, lat[idx], lon[idx])
                        ok = off <= max_off
                        if ok.mean() < MIN_SNAP_FRACTION:
                            continue
                        any_fit = True
                        prog = d[ok][-1] - d[ok][0]
                        if prog > best_prog:
                            best, best_prog = p, prog
                    if best is not None and best_prog >= min(1000.0, 0.3 * best.line.length):
                        pieces.append((idx, best))
                    else:
                        skipped["moves too little along a shape" if any_fit else "off every shape of its route"] += 1
            for idx, pattern in pieces:
                d, off = _project(gtfs, pattern, lat[idx], lon[idx])
                ok = off <= max_off
                if ok.sum() < 3:
                    skipped["fewer than 3 points near the shape"] += 1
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
    log.info("built %d runs; blocks not turned into runs: %s", len(runs), dict(skipped))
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


def trip_table(sched: pd.DataFrame) -> pd.DataFrame:
    """One row per scheduled trip: route, first departure (seconds and epoch) and the headway around it."""
    if "direction_id" not in sched:
        sched = sched.assign(direction_id="0")
    t = sched.groupby(["service_date", "trip_id"], sort=False).agg(
        route_id=("route_id", "first"), shape_id=("shape_id", "first"), direction_id=("direction_id", "first"),
        first_dep_s=("departure_s", "min"), start_ts=("sched_dep_ts", "min"), end_ts=("sched_arr_ts", "max"),
    ).reset_index()
    t["headway_s"] = trip_headways(t)
    return t


def trip_headways(trips: pd.DataFrame) -> np.ndarray:
    """Scheduled headway of each trip = mean gap to the previous and next departure on the same route and
    day (distinct departure times only). NaN when the route runs once that day."""
    out = np.full(len(trips), np.nan)
    for _, idx in trips.groupby(["route_id", "service_date"], sort=False).indices.items():
        starts = trips["start_ts"].to_numpy()[idx]
        u = np.unique(starts)
        if len(u) < 2:
            continue
        pos = np.searchsorted(u, starts)
        prev_gap = np.where(pos > 0, starts - u[np.maximum(pos - 1, 0)], np.nan)
        next_gap = np.where(pos < len(u) - 1, u[np.minimum(pos + 1, len(u) - 1)] - starts, np.nan)
        with np.errstate(all="ignore"):
            out[idx] = np.nanmean(np.vstack([prev_gap, next_gap]), axis=0)
    return out


def _pair_stats(pairs: pd.DataFrame, passages: pd.DataFrame, sched_ts: pd.DataFrame) -> pd.DataFrame:
    """For each (run_id, service_date, trip_id): how many stops the two share and how (observed - scheduled) varies."""
    cols = ["run_id", "service_date", "trip_id", "n_common", "med_abs_s", "spread_s", "max_abs_s", "drift_slope", "fit_residual_s",
            "first_sched_ts"]
    if pairs.empty:
        return pd.DataFrame(columns=cols)
    need = pairs[["service_date", "trip_id"]].drop_duplicates()
    s = sched_ts.merge(need, on=["service_date", "trip_id"])
    m = pairs.merge(passages[["run_id", "stop_key", "obs_ts"]], on="run_id").merge(
        s, on=["service_date", "trip_id", "stop_key"])
    m["delta"] = m["obs_ts"] - m["sched_ts"]
    rows = []
    for (run_id, day, trip_id), d in m.groupby(["run_id", "service_date", "trip_id"], sort=False):
        v = d["delta"].to_numpy()
        spread = slope = resid = np.nan
        if len(v) >= MIN_COMMON_STOPS:
            spread = float(np.percentile(v, 90) - np.percentile(v, 10))  # kept for comparison with the old rule
            x = d["sched_ts"].to_numpy() - d["sched_ts"].min()
            if np.ptp(x) > 0:
                slope, icpt, _, _ = theilslopes(v, x)  # robust line: constant offset plus drift
                resid = float(np.percentile(np.abs(v - (icpt + slope * x)), 90))
            else:  # every shared stop at one scheduled instant: only the offset can be judged
                slope, resid = 0.0, float(np.percentile(np.abs(v - np.median(v)), 90))
        rows.append((run_id, day, trip_id, len(v), float(np.median(np.abs(v))), spread, float(np.abs(v).max()), float(slope), resid,
                     float(d["sched_ts"].min())))
    out = pd.DataFrame(rows, columns=cols)
    return pairs[["run_id", "service_date", "trip_id"]].merge(out, how="left", on=["run_id", "service_date", "trip_id"]).fillna({"n_common": 0})


def match_runs(passages: pd.DataFrame, sched: pd.DataFrame) -> pd.DataFrame:
    """Return one row per run: run_id, trip_id (NaN when unmatched), service_date, match_score_s,
    start_gap_s, spread_s, match_confidence, match_basis, match_status.

    A run is matched in one of three ways:
      feed_trip_id  the feed's trip_id is a static trip (forced; confidence high);
      start_time    the feed gives route_id and start_time (the Delhi feed): per route and service day,
                    one-to-one minimum-cost assignment of runs to scheduled trips on the start-time
                    difference, at most MAX_MATCH_S. A pair is then checked: a robust (Theil-Sen) line through
                    (observed - scheduled) against scheduled time over the stops they share may have any offset and
                    any drift (a slow or fast bus is the timetable error this project measures, not a wrong pair),
                    but the p90 of the residuals around it must be at most MAX_RESIDUAL_S, otherwise the run stays
                    unmatched ("poor_fit"). So does one with a stop more than MAX_DELAY_S (2 h) from
                    its schedule (a stale start_time). Confidence is high only when the start gap is under half the
                    scheduled headway, the fit was checked, and the run was first seen within MAX_ENTRY_OFFSET_S of the
                    trip's scheduled start (the feed's start_time is about when the bus was first seen, so for a bus
                    first seen mid-route it says nothing about punctuality); medium otherwise;
      observed_times the feed gives no start_time: the trip whose times best fit the observed ones
                    (older feeds and the simulator; confidence medium).
    """
    sched = sched.copy()
    first_seq = sched.groupby(["service_date", "trip_id"])["stop_sequence"].transform("min")
    sched["sched_ts"] = np.where(sched["stop_sequence"] == first_seq, sched["sched_dep_ts"], sched["sched_arr_ts"])
    if "stop_key" not in sched:
        sched["stop_key"] = sched["stop_id"]
    if "stop_key" not in passages:
        passages = passages.assign(stop_key=passages["stop_id"])
    for col in ("live_route_id", "live_start_s", "live_start_date", "tagged_trip_id"):
        if col not in passages:
            passages = passages.assign(**{col: None})
    sched_ts = sched[["service_date", "trip_id", "stop_key", "sched_ts"]]
    trips = trip_table(sched)

    runs = passages.groupby("run_id", sort=False).agg(
        shape_id=("shape_id", "first"), tagged=("tagged_trip_id", "first"), live_route=("live_route_id", "first"),
        live_start_s=("live_start_s", "first"), live_start_date=("live_start_date", "first"),
        first_obs=("obs_ts", "min"))
    static_trip_ids = set(trips["trip_id"])
    static_routes = set(trips["route_id"])
    result: dict[str, dict] = {}
    used_trips: set[tuple] = set()

    def done(run_id, trip_id=None, day=None, score=np.nan, gap=np.nan, spread=np.nan, conf=None, basis=None, status="unmatched",
             slope=np.nan, resid=np.nan, entry=np.nan):
        result[run_id] = {"run_id": run_id, "trip_id": trip_id, "service_date": day, "match_score_s": score,
                          "start_gap_s": gap, "spread_s": spread, "drift_slope": slope, "fit_residual_s": resid,
                          "entry_offset_s": entry, "match_confidence": conf, "match_basis": basis, "match_status": status}

    # 1) trip_id given by the feed and known to the static GTFS: forced
    tagged = runs[runs["tagged"].map(lambda t: isinstance(t, str) and t in static_trip_ids)]
    if len(tagged):
        pairs = tagged.reset_index()[["run_id", "tagged"]].rename(columns={"tagged": "trip_id"}).merge(
            trips[["service_date", "trip_id"]], on="trip_id")
        st = _pair_stats(pairs, passages, sched_ts)
        st = st[st["n_common"] > 0].sort_values("med_abs_s").drop_duplicates("run_id")
        for r in st.itertuples():
            done(r.run_id, r.trip_id, r.service_date, r.med_abs_s, np.nan, r.spread_s, "high", "feed_trip_id", "matched",
                 slope=r.drift_slope, resid=r.fit_residual_s)
            used_trips.add((r.service_date, r.trip_id))

    # 2) route_id + start_time from the feed: assignment per route and service day
    has_live = runs["live_route"].map(lambda r: isinstance(r, str)) & runs["live_start_s"].notna() & ~runs.index.isin(result)
    live = runs[has_live]
    # midnight of each service day (epoch) = a scheduled departure minus its seconds after midnight
    day_mid = (trips["start_ts"] - trips["first_dep_s"]).groupby(trips["service_date"]).first()
    iso = {d.replace("-", ""): d for d in day_mid.index}
    run_day: dict[str, str] = {}
    for run_id, r in live.iterrows():
        if isinstance(r["live_start_date"], str) and r["live_start_date"]:
            d = iso.get(r["live_start_date"].replace("-", ""))
        else:
            d = (day_mid + float(r["live_start_s"]) - r["first_obs"]).abs().idxmin() if len(day_mid) else None
        if d is None or r["live_route"] not in static_routes:
            done(run_id, status="no_static_route" if r["live_route"] not in static_routes else "no_trip_within_30min")
        else:
            run_day[run_id] = d
    assigned: list[tuple[str, str, str, float]] = []
    groups: dict[tuple[str, str], list[str]] = {}
    for run_id, d in run_day.items():
        groups.setdefault((live.at[run_id, "live_route"], d), []).append(run_id)
    for (route, day), run_ids in groups.items():
        tr = trips[(trips["route_id"] == route) & (trips["service_date"] == day)]
        if tr.empty:
            for rid in run_ids:
                done(rid, status="no_trip_within_30min")
            continue
        starts = live.loc[run_ids, "live_start_s"].to_numpy(dtype=float)
        gap = np.abs(tr["first_dep_s"].to_numpy(dtype=float)[None, :] - starts[:, None])
        feasible = gap <= MAX_MATCH_S
        cost = np.where(feasible, gap, 1e6)
        ri, ci = linear_sum_assignment(cost)
        got = {int(i): int(j) for i, j in zip(ri, ci, strict=True) if feasible[i, j]}
        for i, rid in enumerate(run_ids):
            if i in got:
                assigned.append((rid, day, tr["trip_id"].iloc[got[i]], float(gap[i, got[i]])))
            else:
                done(rid, status="lost_assignment" if feasible[i].any() else "no_trip_within_30min")
    if assigned:
        pairs = pd.DataFrame(assigned, columns=["run_id", "service_date", "trip_id", "gap_s"])
        st = _pair_stats(pairs[["run_id", "service_date", "trip_id"]], passages, sched_ts)
        pairs = pairs.merge(st, on=["run_id", "service_date", "trip_id"], how="left").merge(
            trips[["service_date", "trip_id", "headway_s", "start_ts"]], on=["service_date", "trip_id"], how="left")
        pairs["entry_offset_s"] = pairs["first_sched_ts"] - pairs["start_ts"]
        for r in pairs.itertuples():
            fit = dict(slope=r.drift_slope, resid=r.fit_residual_s, entry=r.entry_offset_s)
            if r.n_common == 0:
                done(r.run_id, gap=r.gap_s, status="no_common_stops")
                continue
            if r.max_abs_s > MAX_DELAY_S:  # the start_time is stale: the bus is hours away from this trip's schedule
                done(r.run_id, gap=r.gap_s, spread=r.spread_s, status="implausible_delay", **fit)
                continue
            if not np.isnan(r.fit_residual_s) and r.fit_residual_s > MAX_RESIDUAL_S:
                done(r.run_id, gap=r.gap_s, spread=r.spread_s, status="poor_fit", **fit)
                continue
            # The feed's start_time is about when the bus was first seen, not always when its trip began. A bus first
            # seen part-way along the route matches a trip that starts "now" and looks early by the running time
            # to where it is. Only a run seen near its origin can be graded high.
            high = ((not np.isnan(r.fit_residual_s)) and (not np.isnan(r.headway_s)) and r.gap_s < r.headway_s / 2
                    and r.entry_offset_s <= MAX_ENTRY_OFFSET_S)
            done(r.run_id, r.trip_id, r.service_date, r.gap_s, r.gap_s, r.spread_s, "high" if high else "medium",
                 "start_time", "matched", **fit)
            used_trips.add((r.service_date, r.trip_id))

    # 3) no route_id + start_time in the feed: best fit of the observed times
    rest = [rid for rid in runs.index if rid not in result]
    if rest:
        for r in _match_by_observed_times(passages[passages["run_id"].isin(rest)], sched, trips, used_trips).itertuples():
            done(r.run_id, r.trip_id, r.service_date, r.match_score_s, np.nan, np.nan, "medium", "observed_times", "matched")
        for rid in rest:
            if rid not in result:
                done(rid, status="no_start_time_no_fit")
    return pd.DataFrame(list(result.values()), columns=MATCH_COLUMNS)


def _match_by_observed_times(passages: pd.DataFrame, sched: pd.DataFrame, trips: pd.DataFrame, used: set) -> pd.DataFrame:
    """Greedy one-to-one matching on the median |observed - scheduled| (best score first)."""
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
        firsts = trips.set_index(["service_date", "trip_id"]).reindex(mat.index)
        trip_route = firsts["route_id"].to_numpy(dtype=object)
        trip_start_s = firsts["first_dep_s"].to_numpy(dtype=float)
        blocked = np.array([k in used for k in keys])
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
            allowed, penalty = _trip_prior(keys, trip_route, trip_start_s, pr)
            rank = np.where(allowed & ~blocked, diff + penalty, np.nan)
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
    used |= used_trips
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
