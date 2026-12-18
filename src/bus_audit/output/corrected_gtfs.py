"""Write a corrected static GTFS feed.

For each trip, the first departure stays the same. Each later stop time is rebuilt from the
observed median segment time for that segment and hour, when there are enough samples.
Segments without enough samples keep the published time. Dwell times stay the same.
"""

from __future__ import annotations

import io
import logging
import zipfile
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from ..config import Settings
from ..geo import haversine_m
from ..gtfs_static import StaticGTFS, format_gtfs_time

log = logging.getLogger(__name__)

MAX_SPEED_KMH = 60.0  # no corrected segment may imply a faster bus than this ...
MAX_SPEED_VS_SCHEDULE = 1.5  # ... nor one more than this many times the fastest scheduled speed on the same segment


def _drop_implausible_speeds(gtfs: StaticGTFS, st: pd.DataFrame, good: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Split observed segments into plausible ones and those whose speed (straight-line distance between the two stops
    over the observed time, the measure the GTFS validator uses) is above MAX_SPEED_KMH or above MAX_SPEED_VS_SCHEDULE
    times the fastest scheduled speed on that segment. A rejected segment keeps its scheduled time."""
    xy = gtfs.stops.set_index("stop_id")[["stop_lat", "stop_lon"]]

    def dist(a, b):
        pa, pb = xy.reindex(a), xy.reindex(b)
        return haversine_m(pa["stop_lat"].to_numpy(), pa["stop_lon"].to_numpy(), pb["stop_lat"].to_numpy(), pb["stop_lon"].to_numpy())

    s = st[["trip_id", "shape_id", "stop_id", "arrival_s"]].copy()
    g = s.groupby("trip_id", sort=False)
    s["from_stop_id"] = g["stop_id"].shift()
    s["sched_s"] = s["arrival_s"] - g["arrival_s"].shift()
    s = s.dropna(subset=["from_stop_id"])
    s = s[s["sched_s"] > 0]
    s["d"] = dist(s["from_stop_id"], s["stop_id"])
    s["v"] = s["d"] / s["sched_s"]
    fastest = s.groupby(["shape_id", "from_stop_id", "stop_id"])["v"].max().rename("fastest_sched_ms").reset_index()
    fastest = fastest.rename(columns={"stop_id": "to_stop_id"})
    out = good.copy()
    out["d"] = dist(out["from_stop_id"], out["to_stop_id"])
    out = out.merge(fastest, on=["shape_id", "from_stop_id", "to_stop_id"], how="left")
    v = out["d"] / out["obs_median_s"]
    limit = np.where(out["fastest_sched_ms"].notna(),
                     np.minimum(MAX_SPEED_KMH / 3.6, MAX_SPEED_VS_SCHEDULE * out["fastest_sched_ms"]), MAX_SPEED_KMH / 3.6)
    too_fast = v > limit
    return out[~too_fast].drop(columns=["d", "fastest_sched_ms"]), out[too_fast]


def correct_stop_times(gtfs: StaticGTFS, seg: pd.DataFrame, min_samples: int) -> tuple[pd.DataFrame, pd.DataFrame]:
    st = gtfs.stop_times.merge(gtfs.trips[["trip_id", "shape_id"]], on="trip_id", how="left")
    # An observed segment time of 0 or less is impossible (it comes from stops snapped to the same point,
    # or an origin stop that the bus left late). Using it would make times go backwards, so keep the published time.
    good = seg[(seg["samples"] >= min_samples) & (seg["obs_median_s"] > 0)]
    good, too_fast = _drop_implausible_speeds(gtfs, st, good)
    rejected = {(r.shape_id, r.from_stop_id, r.to_stop_id, int(r.hour)) for r in too_fast.itertuples()}
    lookup = {(r.shape_id, r.from_stop_id, r.to_stop_id, int(r.hour)): float(r.obs_median_s) for r in good.itertuples()}
    if not lookup:
        report = pd.DataFrame(columns=["trip_id", "shape_id", "old_end", "new_end", "change_s", "segments_changed",
                                       "segments_kept_too_fast"])
        report.attrs["too_fast_segment_hours"] = len(rejected)
        report.attrs["too_fast_segment_instances"] = 0
        return gtfs.tables["stop_times"].copy(), report

    new_arr = np.empty(len(st))
    new_dep = np.empty(len(st))
    changed = np.zeros(len(st), dtype=bool)
    kept = np.zeros(len(st), dtype=bool)  # observed time rejected as too fast: the scheduled time stays
    arr0 = st["arrival_s"].to_numpy(dtype=float)
    dep0 = st["departure_s"].to_numpy(dtype=float)
    stop_ids = st["stop_id"].to_numpy()
    shapes = st["shape_id"].to_numpy()
    starts = np.flatnonzero(st["trip_id"].to_numpy() != np.roll(st["trip_id"].to_numpy(), 1))
    if len(st) and (len(starts) == 0 or starts[0] != 0):
        starts = np.insert(starts, 0, 0)
    bounds = list(starts) + [len(st)]
    for a, b in zip(bounds[:-1], bounds[1:], strict=True):
        hour = int(dep0[a] // 3600) % 24
        new_arr[a], new_dep[a] = arr0[a], dep0[a]
        for k in range(a + 1, b):
            key = (shapes[k], stop_ids[k - 1], stop_ids[k], hour)
            sched_seg = arr0[k] - arr0[k - 1]
            seg_time = lookup.get(key, sched_seg)
            changed[k] = key in lookup
            kept[k] = key in rejected
            new_arr[k] = new_arr[k - 1] + seg_time
            new_dep[k] = new_arr[k] + (dep0[k] - arr0[k])
    out = gtfs.tables["stop_times"].copy()
    order = st.set_index(["trip_id", "stop_sequence"]).index
    idx = pd.MultiIndex.from_arrays([out["trip_id"], out["stop_sequence"].astype(int)])
    pos = order.get_indexer(idx)
    out["arrival_time"] = [format_gtfs_time(v) for v in new_arr[pos]]
    out["departure_time"] = [format_gtfs_time(v) for v in new_dep[pos]]

    end_idx = np.array(bounds[1:]) - 1
    report = pd.DataFrame({
        "trip_id": st["trip_id"].to_numpy()[end_idx],
        "shape_id": shapes[end_idx],
        "old_end": [format_gtfs_time(v) for v in arr0[end_idx]],
        "new_end": [format_gtfs_time(v) for v in new_arr[end_idx]],
        "change_s": np.round(new_arr[end_idx] - arr0[end_idx]).astype(int),
        "segments_changed": [int(changed[a:b].sum()) for a, b in zip(bounds[:-1], bounds[1:], strict=True)],
        "segments_kept_too_fast": [int(kept[a:b].sum()) for a, b in zip(bounds[:-1], bounds[1:], strict=True)],
    })
    report.attrs["too_fast_segment_hours"] = len(rejected)
    report.attrs["too_fast_segment_instances"] = int(kept.sum())
    log.info("observed segment times rejected as too fast (kept scheduled): %d segment-hours, %d stop pairs in trips",
             len(rejected), int(kept.sum()))
    return out, report


def write_corrected_gtfs(settings: Settings, gtfs: StaticGTFS | None = None) -> tuple[Path, pd.DataFrame]:
    gtfs = gtfs or StaticGTFS.from_zip(settings.static_gtfs, tz=settings.timezone, cache_dir=settings.cache_dir)
    seg = pd.read_parquet(settings.gold_dir / "segment_drift.parquet")
    new_st, report = correct_stop_times(gtfs, seg, settings.min_samples_for_correction)
    settings.output_dir.mkdir(parents=True, exist_ok=True)
    out = settings.output_dir / f"corrected_gtfs_{datetime.now():%Y%m%d}.zip"
    with zipfile.ZipFile(settings.static_gtfs) as src, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for item in src.namelist():
            if Path(item).name == "stop_times.txt":
                continue
            dst.writestr(Path(item).name, src.read(item))
        buf = io.StringIO()
        new_st.to_csv(buf, index=False)
        dst.writestr("stop_times.txt", buf.getvalue())
    latest = settings.output_dir / "corrected_gtfs_latest.zip"
    latest.write_bytes(out.read_bytes())
    report.to_csv(settings.output_dir / "timetable_changes.csv", index=False)
    return out, report
