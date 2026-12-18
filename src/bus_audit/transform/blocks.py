"""Cut a vehicle's positions into blocks, one per live (vehicle, trip_id) key, and merge reissued trip_ids.

The Delhi feed re-issues a trip_id (new random suffix) while the same bus keeps driving the same route, so one real
trip can show up as several keys. A key is merged into the previous block of the same vehicle when
  - both have a trip_id and the same route_id,
  - it first appears within MERGE_GAP_S of the previous block's last sighting, and
  - it first appears within MERGE_DIST_M of where the previous block was last seen.
A key that is silent for more than BLOCK_GAP_S is cut in two, as before, and is not merged by the time rule.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

BLOCK_GAP_S = 600
MERGE_GAP_S = 600
MERGE_DIST_M = 300.0


def _metres(lat0, lon0, lat1, lon1) -> np.ndarray:
    dy = (lat1 - lat0) * 111_195.0
    dx = (lon1 - lon0) * 111_195.0 * np.cos(np.radians((lat0 + lat1) / 2))
    return np.hypot(dx, dy)


def block_ids(pos: pd.DataFrame, merge: bool = True) -> tuple[pd.Series, dict]:
    """Block number of every row of pos (sorted by vehicle_id, ts), and counts before and after merging."""
    key = pos["trip_id"].fillna("")
    veh = pos["vehicle_id"]
    new = (key != key.groupby(veh).shift()) | (pos["ts"].groupby(veh).diff() > BLOCK_GAP_S) | (veh != veh.shift())
    raw = new.cumsum()
    stats = {"keys": int(pos["trip_id"].nunique()), "blocks": int(raw.max()) if len(raw) else 0}
    if not merge or not len(pos):
        stats["runs"] = stats["blocks"]
        return raw, stats
    g = pos.assign(raw=raw).groupby("raw", sort=True)
    b = g.agg(vehicle=("vehicle_id", "first"), route=("route_id", "first"), trip=("trip_id", "first"),
              t0=("ts", "min"), t1=("ts", "max"), lat0=("lat", "first"), lon0=("lon", "first"),
              lat1=("lat", "last"), lon1=("lon", "last"))
    p = b.shift()
    dist = _metres(p["lat1"].to_numpy(dtype=float), p["lon1"].to_numpy(dtype=float),
                   b["lat0"].to_numpy(dtype=float), b["lon0"].to_numpy(dtype=float))
    link = ((b["vehicle"] == p["vehicle"]) & b["route"].notna() & (b["route"] == p["route"])
            & b["trip"].notna() & p["trip"].notna() & (b["trip"] != "") & (p["trip"] != "")
            & ((b["t0"] - p["t1"]) <= MERGE_GAP_S) & (dist <= MERGE_DIST_M)).to_numpy()
    merged = pd.Series(np.cumsum(~link), index=b.index)
    stats["runs"] = int(merged.max())
    return raw.map(merged), stats
