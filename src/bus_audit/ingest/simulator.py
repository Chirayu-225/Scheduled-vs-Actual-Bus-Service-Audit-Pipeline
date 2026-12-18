"""Synthetic city generator for development, tests and the offline demo.

It writes:
  * a static GTFS zip (routes, stops, shapes, timetable),
  * a recorded GTFS-RT feed (.pbstream) with realistic faults, and
  * a truth file that lists the faults it injected, so tests can check the pipeline finds them.

Injected faults:
  * ghost trips (scheduled, never run),
  * late starts that cause bunching,
  * a route whose timetable is too fast in the evening peak (schedule drift),
  * a route whose timetable is too slow (buses early),
  * GPS noise, GPS jumps, stale repeats, silent vehicles, missing trip IDs.
"""

from __future__ import annotations

import io
import json
import math
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import shapely
from google.transit import gtfs_realtime_pb2
from shapely.geometry import LineString

from ..geo import LocalProjection
from ..gtfs_static import format_gtfs_time
from .decode import write_pbstream

CENTER = (28.6139, 77.2090)  # Connaught Place, New Delhi
RUN_SPEED_MS = 5.0  # 18 km/h scheduled running speed
DWELL_S = 20
HEADWAY_S = 600
SERVICE_START_S = 5 * 3600 + 30 * 60
SERVICE_END_S = 23 * 3600
LAYOVER_S = 240
GHOST_TOL_S = 600  # the analytics ignore a ghost when a live trip starts within 10 min of it


@dataclass
class RouteSpec:
    route_id: str
    short_name: str
    start_offset_m: tuple[float, float]
    heading_deg: float
    # (from_hour, to_hour, factor): real running time = scheduled * factor
    factors: list[tuple[int, int, float]] = field(default_factory=list)
    base_factor: float = 1.0
    headway_s: int = HEADWAY_S  # a ghost can only be seen on a route whose headway exceeds the 10 min ghost tolerance

    def factor_at(self, hour: int) -> float:
        for lo, hi, f in self.factors:
            if lo <= hour < hi:
                return f
        return self.base_factor


DEFAULT_ROUTES = [
    RouteSpec("R1", "101", (-3000, -2500), 35, factors=[(17, 20, 1.5)], base_factor=1.05),
    RouteSpec("R2", "202", (2500, -3000), 110, base_factor=1.0, headway_s=1200),
    RouteSpec("R3", "303", (-2000, 2500), -20, base_factor=0.85, headway_s=1200),
]


def _route_line(spec: RouteSpec, rng: np.random.Generator) -> LineString:
    x, y = spec.start_offset_m
    heading = math.radians(spec.heading_deg)
    pts = [(x, y)]
    for _ in range(20):
        heading += math.radians(rng.uniform(-25, 25))
        x += 400 * math.cos(heading)
        y += 400 * math.sin(heading)
        pts.append((x, y))
    return LineString(pts)


def _stop_distances(length: float) -> np.ndarray:
    d = np.arange(0, length, 700.0)
    if length - d[-1] > 300:
        d = np.append(d, length)
    else:
        d[-1] = length
    return d


def _schedule(stop_d: np.ndarray, start_s: int) -> tuple[np.ndarray, np.ndarray]:
    run = np.diff(stop_d) / RUN_SPEED_MS
    arr = np.zeros(len(stop_d))
    dep = np.zeros(len(stop_d))
    arr[0] = dep[0] = start_s
    for k in range(1, len(stop_d)):
        arr[k] = round(dep[k - 1] + run[k - 1])
        dep[k] = arr[k] + (DWELL_S if k < len(stop_d) - 1 else 0)
    return arr, dep


def simulate(
    out_dir: str | Path,
    service_date: date | None = None,
    start_hour: int = 16,
    end_hour: int = 21,
    seed: int = 7,
    tz: str = "Asia/Kolkata",
    routes: list[RouteSpec] | None = None,
    ghost_rate: float = 0.06,
    late_rate: float = 0.05,
    trip_id_rate: float = 0.6,
) -> dict:
    out_dir = Path(out_dir)
    routes = routes or DEFAULT_ROUTES
    service_date = service_date or (datetime.now(ZoneInfo(tz)).date() - timedelta(days=1))
    rng = np.random.default_rng(seed)
    proj = LocalProjection(*CENTER)
    zone = ZoneInfo(tz)
    midnight = int(datetime(service_date.year, service_date.month, service_date.day, tzinfo=zone).timestamp())
    win_lo, win_hi = start_hour * 3600, end_hour * 3600

    stops_rows, shapes_rows, trips_rows, st_rows, routes_rows = [], [], [], [], []
    patterns: dict[str, dict] = {}
    for spec in routes:
        base = _route_line(spec, rng)
        routes_rows.append(
            {"route_id": spec.route_id, "agency_id": "SIM", "route_short_name": spec.short_name,
             "route_long_name": f"Simulated route {spec.short_name}", "route_type": 3}
        )
        for direction in (0, 1):
            line = base if direction == 0 else LineString(list(base.coords)[::-1])
            shape_id = f"{spec.route_id}_{direction}"
            stop_d = _stop_distances(line.length)
            stop_ids = [f"{shape_id}_S{k:02d}" for k in range(len(stop_d))]
            sx, sy = zip(*[(p.x, p.y) for p in shapely.line_interpolate_point(line, stop_d)], strict=True)
            slat, slon = proj.to_latlon(sx, sy)
            for k, sid in enumerate(stop_ids):
                stops_rows.append({"stop_id": sid, "stop_name": f"{spec.short_name} stop {k + 1} ({'up' if direction == 0 else 'down'})",
                                   "stop_lat": round(float(slat[k]), 6), "stop_lon": round(float(slon[k]), 6)})
            lx, ly = zip(*line.coords, strict=True)
            llat, llon = proj.to_latlon(lx, ly)
            for i, (a, b) in enumerate(zip(llat, llon, strict=True)):
                shapes_rows.append({"shape_id": shape_id, "shape_pt_lat": round(float(a), 6),
                                    "shape_pt_lon": round(float(b), 6), "shape_pt_sequence": i})
            patterns[shape_id] = {"line": line, "stop_d": stop_d, "stop_ids": stop_ids, "spec": spec, "direction": direction}
            for start in range(SERVICE_START_S, SERVICE_END_S + 1, spec.headway_s):
                trip_id = f"{shape_id}_{format_gtfs_time(start).replace(':', '')[:4]}"
                trips_rows.append({"route_id": spec.route_id, "service_id": "DAILY", "trip_id": trip_id,
                                   "direction_id": direction, "shape_id": shape_id})
                arr, dep = _schedule(stop_d, start)
                for k, sid in enumerate(stop_ids):
                    st_rows.append({"trip_id": trip_id, "arrival_time": format_gtfs_time(arr[k]),
                                    "departure_time": format_gtfs_time(dep[k]), "stop_id": sid, "stop_sequence": k + 1})

    trips = pd.DataFrame(trips_rows)
    stop_times = pd.DataFrame(st_rows)
    _write_static_zip(out_dir / "static" / "gtfs.zip", routes_rows, stops_rows, shapes_rows, trips, stop_times, service_date)

    # ------------------------------------------------------------------ reality
    first_dep = stop_times.groupby("trip_id")["departure_time"].first().map(
        lambda v: int(v[:2]) * 3600 + int(v[3:5]) * 60 + int(v[6:8]))
    trips["start_s"] = trips["trip_id"].map(first_dep)
    trips = trips.sort_values(["start_s", "trip_id"]).reset_index(drop=True)
    in_window = trips["start_s"].between(win_lo - 3600, win_hi)
    sim_trips = trips[in_window].copy()

    full_window = trips["start_s"].between(win_lo + 900, win_hi - 3600)
    ghostable = sim_trips["shape_id"].map(lambda sh: patterns[sh]["spec"].headway_s > GHOST_TOL_S)
    ghost = set(sim_trips.loc[full_window[in_window] & ghostable & (rng.random(len(sim_trips)) < ghost_rate), "trip_id"])
    # a late trip only bunches when the next trip of the same pattern runs
    late: set[str] = set()
    for _, grp in sim_trips[full_window[in_window]].groupby("shape_id"):
        ids = grp.sort_values("start_s")["trip_id"].tolist()
        for i, t in enumerate(ids[:-1]):
            if t not in ghost and ids[i + 1] not in ghost and rng.random() < late_rate:
                late.add(t)

    vehicles: list[dict] = []  # {id, at_shape_start, free_at, trips: [...], tagged}
    trip_runs = []
    for _, trip in sim_trips.iterrows():
        if trip["trip_id"] in ghost:
            continue
        pat = patterns[trip["shape_id"]]
        spec: RouteSpec = pat["spec"]
        sched_start = int(trip["start_s"])
        candidates = [v for v in vehicles if v["next_shape"] == trip["shape_id"] and v["free_at"] + LAYOVER_S <= sched_start]
        if candidates:
            veh = min(candidates, key=lambda v: v["free_at"])
        else:
            veh = {"id": f"DL1PC{1000 + len(vehicles)}", "next_shape": trip["shape_id"], "free_at": -1, "trips": [],
                   "tagged": bool(rng.random() < trip_id_rate)}
            vehicles.append(veh)
        start = sched_start + (spec.headway_s - 90 if trip["trip_id"] in late else int(rng.integers(-30, 60)))
        start = max(start, int(veh["free_at"]) + 60)
        t_knots, d_knots = [start], [0.0]
        t = start
        for k in range(1, len(pat["stop_d"])):
            hour = int((t // 3600) % 24)
            run = (pat["stop_d"][k] - pat["stop_d"][k - 1]) / RUN_SPEED_MS
            t += run * spec.factor_at(hour) * float(rng.lognormal(0, 0.08))
            t_knots.append(t)
            d_knots.append(pat["stop_d"][k])
            if k < len(pat["stop_d"]) - 1:
                t += DWELL_S * float(rng.uniform(0.5, 2.0))
                t_knots.append(t)
                d_knots.append(pat["stop_d"][k])
        run_rec = {"trip_id": trip["trip_id"], "shape_id": trip["shape_id"], "route_id": trip["route_id"],
                   "t": np.array(t_knots), "d": np.array(d_knots)}
        veh["trips"].append(run_rec)
        veh["free_at"] = t
        veh["next_shape"] = f"{spec.route_id}_{1 - pat['direction']}"
        trip_runs.append(run_rec)

    # ------------------------------------------------------------------ GPS samples
    snap_t = np.arange(win_lo, win_hi, 10)
    per_snapshot: dict[int, list[tuple]] = {int(t): [] for t in snap_t}
    for veh in vehicles:
        silent_until = -1
        last_report = None
        for t in snap_t:
            t = int(t)
            state = _vehicle_state(veh, t, patterns)
            if state is None:
                continue
            if t < silent_until:
                continue
            if rng.random() < 0.002:
                silent_until = t + 120
                continue
            x, y, trip_id, route_id, speed = state
            x += rng.normal(0, 6)
            y += rng.normal(0, 6)
            if rng.random() < 0.01:  # GPS jump
                x += 3000
                y -= 2000
            ts = t - int(rng.integers(0, 8))
            if last_report is not None and rng.random() < 0.02:  # stale repeat
                per_snapshot[t].append(last_report)
                continue
            lat, lon = proj.to_latlon(x, y)
            rec = (veh["id"], trip_id if veh["tagged"] else "", route_id, float(lat), float(lon), float(speed), midnight + ts)
            per_snapshot[t].append(rec)
            last_report = rec

    messages = []
    for t in snap_t:
        feed = gtfs_realtime_pb2.FeedMessage()
        feed.header.gtfs_realtime_version = "2.0"
        feed.header.incrementality = gtfs_realtime_pb2.FeedHeader.FULL_DATASET
        feed.header.timestamp = midnight + int(t)
        for vid, trip_id, route_id, lat, lon, speed, ts in per_snapshot[int(t)]:
            ent = feed.entity.add()
            ent.id = vid
            vp = ent.vehicle
            vp.vehicle.id = vid
            vp.vehicle.label = vid
            if trip_id:
                vp.trip.trip_id = trip_id
            vp.trip.route_id = route_id
            vp.position.latitude = lat
            vp.position.longitude = lon
            vp.position.speed = speed
            vp.timestamp = ts
        messages.append(feed.SerializeToString())
    raw_path = out_dir / "raw" / f"sim_{service_date.isoformat()}.pbstream"
    write_pbstream(raw_path, messages)

    truth = {
        "service_date": service_date.isoformat(),
        "window": [start_hour, end_hour],
        "ghost_trips": sorted(ghost),
        "late_trips": sorted(late),
        "drift": {s.route_id: {"factors": s.factors, "base_factor": s.base_factor} for s in routes},
        "vehicles": len(vehicles),
        "vehicle_trips": {v["id"]: [r["trip_id"] for r in v["trips"]] for v in vehicles},
        "messages": len(messages),
        "raw_file": str(raw_path),
    }
    (out_dir / "sim_truth.json").write_text(json.dumps(truth, indent=2))
    return truth


def _vehicle_state(veh: dict, t: int, patterns: dict):
    """Return (x, y, trip_id, route_id, speed) for the vehicle at time t, or None if off duty."""
    runs = veh["trips"]
    if not runs or t < runs[0]["t"][0] - 600 or t > runs[-1]["t"][-1] + 600:
        return None
    for i, run in enumerate(runs):
        if run["t"][0] <= t <= run["t"][-1]:
            d = float(np.interp(t, run["t"], run["d"]))
            p = patterns[run["shape_id"]]["line"].interpolate(d)
            d2 = float(np.interp(t + 5, run["t"], run["d"]))
            return p.x, p.y, run["trip_id"], run["route_id"], (d2 - d) / 5
        if t < run["t"][0]:  # waiting at the start terminal of this run
            p = patterns[run["shape_id"]]["line"].interpolate(0)
            return p.x, p.y, "", run["route_id"], 0.0
        if i == len(runs) - 1:  # after the last run, at the end terminal
            line = patterns[run["shape_id"]]["line"]
            p = line.interpolate(line.length)
            return p.x, p.y, "", run["route_id"], 0.0
    return None


def _write_static_zip(path: Path, routes, stops, shapes, trips: pd.DataFrame, stop_times: pd.DataFrame, service_date: date) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    start = (service_date - timedelta(days=30)).strftime("%Y%m%d")
    end = (service_date + timedelta(days=365)).strftime("%Y%m%d")
    tables = {
        "agency": pd.DataFrame([{"agency_id": "SIM", "agency_name": "Simulated City Transit",
                                 "agency_url": "https://example.org", "agency_timezone": "Asia/Kolkata"}]),
        "routes": pd.DataFrame(routes),
        "stops": pd.DataFrame(stops),
        "shapes": pd.DataFrame(shapes),
        "trips": trips,
        "stop_times": stop_times,
        "calendar": pd.DataFrame([{"service_id": "DAILY", "monday": 1, "tuesday": 1, "wednesday": 1, "thursday": 1,
                                   "friday": 1, "saturday": 1, "sunday": 1, "start_date": start, "end_date": end}]),
        "feed_info": pd.DataFrame([{"feed_publisher_name": "bus-audit simulator", "feed_publisher_url": "https://example.org",
                                    "feed_lang": "en", "feed_version": "sim-1"}]),
    }
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, df in tables.items():
            buf = io.StringIO()
            df.to_csv(buf, index=False)
            zf.writestr(f"{name}.txt", buf.getvalue())
