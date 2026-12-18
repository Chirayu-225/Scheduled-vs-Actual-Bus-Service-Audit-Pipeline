"""Write a corrected static GTFS feed.

For each trip, the first departure stays the same. Each later stop time is rebuilt from the
observed median segment time for that segment and hour, when there are enough samples.
Segments without enough samples keep the published time. Dwell times stay the same.
"""

from __future__ import annotations

import io
import zipfile
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from ..config import Settings
from ..gtfs_static import StaticGTFS, format_gtfs_time


def correct_stop_times(gtfs: StaticGTFS, seg: pd.DataFrame, min_samples: int) -> tuple[pd.DataFrame, pd.DataFrame]:
    st = gtfs.stop_times.merge(gtfs.trips[["trip_id", "shape_id"]], on="trip_id", how="left")
    # An observed segment time of 0 or less is impossible (it comes from stops snapped to the same point,
    # or an origin stop that the bus left late). Using it would make times go backwards, so keep the published time.
    good = seg[(seg["samples"] >= min_samples) & (seg["obs_median_s"] > 0)]
    lookup = {(r.shape_id, r.from_stop_id, r.to_stop_id, int(r.hour)): float(r.obs_median_s) for r in good.itertuples()}
    if not lookup:
        report = pd.DataFrame(columns=["trip_id", "shape_id", "old_end", "new_end", "change_s", "segments_changed"])
        return gtfs.tables["stop_times"].copy(), report

    new_arr = np.empty(len(st))
    new_dep = np.empty(len(st))
    changed = np.zeros(len(st), dtype=bool)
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
    })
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
