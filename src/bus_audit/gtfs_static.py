"""Read a static GTFS zip and pre-compute route geometry.

The model keeps one "pattern" per shape: an ordered list of stops with the distance of each
stop along the shape. Snapping GPS points and finding stop arrivals use these patterns.
"""

from __future__ import annotations

import io
import zipfile
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
from shapely import STRtree
from shapely.geometry import LineString, Point

from .geo import LocalProjection

REQUIRED = ("routes", "trips", "stops", "stop_times")
OPTIONAL = ("shapes", "calendar", "calendar_dates", "agency", "feed_info", "frequencies")


def parse_gtfs_time(value) -> float:
    """'25:10:05' -> 90605 seconds. GTFS allows hours >= 24 for trips after midnight."""
    if value is None or (isinstance(value, float) and np.isnan(value)) or value == "":
        return np.nan
    h, m, s = str(value).strip().split(":")
    return int(h) * 3600 + int(m) * 60 + int(s)


def parse_gtfs_times(values: pd.Series) -> np.ndarray:
    """parse_gtfs_time for a whole column. Times repeat a lot, so each distinct value is parsed once."""
    codes, uniques = pd.factorize(values)  # missing values get code -1
    parsed = np.array([parse_gtfs_time(u) for u in uniques] + [np.nan], dtype=float)
    return parsed[codes]  # index -1 is the last element: NaN


def format_gtfs_time(seconds: float) -> str:
    seconds = int(round(seconds))
    return f"{seconds // 3600:02d}:{(seconds % 3600) // 60:02d}:{seconds % 60:02d}"


def read_gtfs_zip(path: str | Path) -> dict[str, pd.DataFrame]:
    tables: dict[str, pd.DataFrame] = {}
    with zipfile.ZipFile(path) as zf:
        names = {Path(n).name: n for n in zf.namelist()}
        for table in REQUIRED + OPTIONAL:
            member = names.get(f"{table}.txt")
            if member is None:
                if table in REQUIRED:
                    raise ValueError(f"GTFS zip is missing required file {table}.txt")
                continue
            with zf.open(member) as fh:
                tables[table] = pd.read_csv(io.TextIOWrapper(fh, encoding="utf-8-sig"), dtype=str)
    return tables


@dataclass
class Pattern:
    shape_id: str
    route_id: str
    line: LineString  # projected, metres
    stop_ids: list[str]
    stop_dist: np.ndarray  # distance along line, metres, same order as stop_ids


class StaticGTFS:
    def __init__(self, tables: dict[str, pd.DataFrame], tz: str = "Asia/Kolkata"):
        self.tables = tables
        self.tz = ZoneInfo(tz)
        self.routes = tables["routes"]
        self.stops = tables["stops"].copy()
        self.stops["stop_lat"] = self.stops["stop_lat"].astype(float)
        self.stops["stop_lon"] = self.stops["stop_lon"].astype(float)
        self.trips = tables["trips"].copy()
        if "direction_id" not in self.trips:
            self.trips["direction_id"] = "0"
        self.trips["direction_id"] = self.trips["direction_id"].fillna("0")

        st = tables["stop_times"].copy()
        st["stop_sequence"] = st["stop_sequence"].astype(int)
        st["arrival_s"] = parse_gtfs_times(st["arrival_time"])
        st["departure_s"] = parse_gtfs_times(st["departure_time"])
        st["arrival_s"] = st["arrival_s"].fillna(st["departure_s"])
        st["departure_s"] = st["departure_s"].fillna(st["arrival_s"])
        self.stop_times = st.sort_values(["trip_id", "stop_sequence"]).reset_index(drop=True)

        self.proj = LocalProjection(self.stops["stop_lat"].mean(), self.stops["stop_lon"].mean())
        self._ensure_shape_ids()
        self.patterns = self._build_patterns()
        self._route_patterns: dict[str, list[Pattern]] = {}
        for p in self.patterns.values():
            self._route_patterns.setdefault(p.route_id, []).append(p)
        self._tree = STRtree([p.line for p in self.patterns.values()])
        self._tree_ids = list(self.patterns.keys())

    @classmethod
    def from_zip(cls, path: str | Path, tz: str = "Asia/Kolkata") -> StaticGTFS:
        return cls(read_gtfs_zip(path), tz=tz)

    # ------------------------------------------------------------------ geometry
    def _ensure_shape_ids(self) -> None:
        """Feeds without shapes.txt get one synthetic shape per unique stop pattern."""
        if "shape_id" in self.trips and self.trips["shape_id"].notna().all() and "shapes" in self.tables:
            return
        seq = self.stop_times.groupby("trip_id")["stop_id"].agg(tuple)
        pattern_ids = {pat: f"pat_{i}" for i, pat in enumerate(sorted(set(seq.values)))}
        self.trips["shape_id"] = self.trips["trip_id"].map(lambda t: pattern_ids.get(seq.get(t)))
        self.tables.pop("shapes", None)

    def _build_patterns(self) -> dict[str, Pattern]:
        stops_xy = self.stops.set_index("stop_id")
        x, y = self.proj.to_xy(stops_xy["stop_lat"], stops_xy["stop_lon"])
        stop_pts = dict(zip(stops_xy.index, zip(x, y, strict=True), strict=True))

        shape_lines: dict[str, LineString] = {}
        if "shapes" in self.tables:
            sh = self.tables["shapes"].copy()
            sh["shape_pt_sequence"] = sh["shape_pt_sequence"].astype(int)
            sh = sh.sort_values(["shape_id", "shape_pt_sequence"])
            for sid, g in sh.groupby("shape_id"):
                sx, sy = self.proj.to_xy(g["shape_pt_lat"].astype(float), g["shape_pt_lon"].astype(float))
                if len(g) >= 2:
                    shape_lines[sid] = LineString(np.column_stack([sx, sy]))

        # one representative trip per shape gives the stop order
        rep = self.trips.dropna(subset=["shape_id"]).drop_duplicates("shape_id")
        patterns: dict[str, Pattern] = {}
        st_by_trip = self.stop_times.groupby("trip_id")
        for _, trip in rep.iterrows():
            if trip["trip_id"] not in st_by_trip.groups:
                continue
            stop_ids = st_by_trip.get_group(trip["trip_id"])["stop_id"].tolist()
            pts = [stop_pts[s] for s in stop_ids if s in stop_pts]
            if len(pts) < 2:
                continue
            line = shape_lines.get(trip["shape_id"])
            if line is None:
                line = LineString(pts)
            dist = np.array([line.project(Point(stop_pts[s])) for s in stop_ids], dtype=float)
            # loops or bad shapes can make distances go backwards; force them to be monotonic
            dist = np.maximum.accumulate(dist)
            patterns[trip["shape_id"]] = Pattern(trip["shape_id"], trip["route_id"], line, stop_ids, dist)
        return patterns

    def patterns_for_route(self, route_id: str) -> list[Pattern]:
        return self._route_patterns.get(route_id, [])

    def nearby_patterns(self, x: float, y: float, radius_m: float) -> list[Pattern]:
        idx = self._tree.query(Point(x, y).buffer(radius_m))
        return [self.patterns[self._tree_ids[i]] for i in idx]

    # ------------------------------------------------------------------ schedule
    def active_service_ids(self, day: date) -> set[str]:
        """Service IDs that run on a date. If the feed has no calendar, all services run."""
        all_ids = set(self.trips["service_id"].dropna())
        cal = self.tables.get("calendar")
        cal_dates = self.tables.get("calendar_dates")
        if cal is None and cal_dates is None:
            return all_ids
        active: set[str] = set()
        ymd = day.strftime("%Y%m%d")
        if cal is not None:
            wd = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"][day.weekday()]
            ok = (cal[wd] == "1") & (cal["start_date"] <= ymd) & (cal["end_date"] >= ymd)
            active |= set(cal.loc[ok, "service_id"])
        if cal_dates is not None:
            today = cal_dates[cal_dates["date"] == ymd]
            active |= set(today.loc[today["exception_type"] == "1", "service_id"])
            active -= set(today.loc[today["exception_type"] == "2", "service_id"])
        return active

    def service_midnight_epoch(self, day: date) -> int:
        """GTFS times count from 'noon minus 12h' of the service day; this equals midnight except on DST days."""
        noon = datetime(day.year, day.month, day.day, 12, tzinfo=self.tz)
        return int((noon - timedelta(hours=12)).timestamp())

    def scheduled_stop_times(self, days: list[date]) -> pd.DataFrame:
        """Expand the timetable into absolute epoch times for the given service days."""
        frames = []
        base = self.stop_times.merge(
            self.trips[["trip_id", "route_id", "service_id", "shape_id", "direction_id"]], on="trip_id"
        )
        for day in days:
            active = self.active_service_ids(day)
            df = base[base["service_id"].isin(active)].copy()
            midnight = self.service_midnight_epoch(day)
            df["service_date"] = day.isoformat()
            df["sched_arr_ts"] = midnight + df["arrival_s"]
            df["sched_dep_ts"] = midnight + df["departure_s"]
            frames.append(df)
        if not frames:
            return base.iloc[0:0]
        out = pd.concat(frames, ignore_index=True)
        return out[
            [
                "service_date", "trip_id", "route_id", "shape_id", "direction_id", "stop_id",
                "stop_sequence", "arrival_s", "departure_s", "sched_arr_ts", "sched_dep_ts",
            ]
        ]
