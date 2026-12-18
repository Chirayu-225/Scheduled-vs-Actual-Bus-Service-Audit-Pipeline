"""Bronze -> silver: remove duplicates, stale points, points outside the city and GPS jumps."""

from __future__ import annotations

import json
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from ..config import Settings
from ..geo import haversine_m
from ..quality.schemas import bronze_schema, silver_schema, validate

STALE_LAG_S = 180
FUTURE_TOLERANCE_S = 60  # same limit as the silver schema check
DEGRADED_RATIO = 0.9  # a poll with fewer than this share of the usual entity count is degraded
DEGRADED_WINDOW = 11  # "usual" = median entity count of this many neighbouring polls


def read_bronze(bronze_dir: Path, dates: list[str] | None = None) -> pd.DataFrame:
    pattern = str(Path(bronze_dir) / "dt=*" / "hour=*" / "*.parquet")
    where = ""
    if dates:
        quoted = ", ".join(f"'{d}'" for d in dates)
        where = f"WHERE CAST(dt AS VARCHAR) IN ({quoted})"
    con = duckdb.connect()
    try:
        return con.execute(
            f"SELECT * EXCLUDE (dt, hour) FROM read_parquet('{pattern}', hive_partitioning = true, union_by_name = true) {where}"
        ).df()
    finally:
        con.close()


def degraded_polls(raw: pd.DataFrame) -> pd.Series:
    """feed_ts values of polls that carry far fewer vehicles than the polls around them.

    A partial payload is not a real fall in the fleet: neighbouring polls differ by about 1%, a
    degraded one by 20% or more. Such a poll is dropped as a whole.
    """
    per_poll = raw.groupby("feed_ts")["vehicle_id"].nunique().sort_index()
    usual = per_poll.rolling(DEGRADED_WINDOW, center=True, min_periods=3).median()
    return per_poll.index[(per_poll < DEGRADED_RATIO * usual).to_numpy()].to_series()


def clean_positions(raw: pd.DataFrame, settings: Settings) -> tuple[pd.DataFrame, dict]:
    stats: dict[str, int] = {"bronze_rows": int(len(raw))}
    stats["polls"] = int(raw["feed_ts"].nunique())
    bad_polls = degraded_polls(raw)
    stats["degraded_polls_excluded"] = int(len(bad_polls))
    stats["degraded_poll_ts"] = [int(t) for t in bad_polls]
    stats["degraded_rows_excluded"] = int(raw["feed_ts"].isin(bad_polls).sum())
    raw = raw[~raw["feed_ts"].isin(bad_polls)]
    con = duckdb.connect()
    con.register("raw", raw)
    min_lon, min_lat, max_lon, max_lat = settings.bbox
    # 1) one row per (vehicle, GPS timestamp); 2) remove nulls
    dedup = con.execute(
        """
        SELECT * FROM raw
        WHERE lat IS NOT NULL AND lon IS NOT NULL AND ts IS NOT NULL AND vehicle_id IS NOT NULL
        QUALIFY row_number() OVER (PARTITION BY vehicle_id, ts ORDER BY feed_ts) = 1
        """
    ).df()
    con.close()
    stats["duplicates_removed"] = int(len(raw) - len(dedup))

    lag = dedup["feed_ts"] - dedup["ts"]
    future = lag < -FUTURE_TOLERANCE_S  # a GPS clock ahead of the feed's own clock
    stats["future_removed"] = int(future.sum())
    dedup = dedup[~future]
    lag = lag[~future]
    stale = lag > STALE_LAG_S
    stats["stale_removed"] = int(stale.sum())
    df = dedup[~stale]

    in_box = df["lon"].between(min_lon, max_lon) & df["lat"].between(min_lat, max_lat)
    stats["out_of_bbox_removed"] = int((~in_box).sum())
    df = df[in_box].sort_values(["vehicle_id", "ts"]).reset_index(drop=True)

    df, n_jumps = _remove_jumps(df, settings.max_speed_kmh)
    stats["gps_jumps_removed"] = n_jumps
    for col in ("start_date", "start_time"):  # older bronze files have no start_time
        if col not in df:
            df[col] = None
    for col in ("trip_id", "route_id", "start_date", "start_time"):
        df[col] = df[col].replace("", None)
    stats["silver_rows"] = int(len(df))
    stats["vehicles"] = int(df["vehicle_id"].nunique())
    return df, stats


def _remove_jumps(df: pd.DataFrame, max_speed_kmh: float, passes: int = 3) -> tuple[pd.DataFrame, int]:
    """A point is a jump if the speed to BOTH neighbours is impossible. Repeat for clusters."""
    removed = 0
    max_ms = max_speed_kmh / 3.6
    for _ in range(passes):
        g = df.groupby("vehicle_id", sort=False)
        plat, plon, pts = g["lat"].shift(1), g["lon"].shift(1), g["ts"].shift(1)
        nlat, nlon, nts = g["lat"].shift(-1), g["lon"].shift(-1), g["ts"].shift(-1)
        v_prev = haversine_m(df["lat"], df["lon"], plat, plon) / np.maximum(df["ts"] - pts, 1)
        v_next = haversine_m(df["lat"], df["lon"], nlat, nlon) / np.maximum(nts - df["ts"], 1)
        v_prev = pd.Series(v_prev, index=df.index).fillna(0)
        v_next = pd.Series(v_next, index=df.index).fillna(0)
        first_or_last = pts.isna() | nts.isna()
        bad = ((v_prev > max_ms) & (v_next > max_ms)) | (first_or_last & ((v_prev > max_ms) | (v_next > max_ms)))
        if not bad.any():
            break
        removed += int(bad.sum())
        df = df[~bad].reset_index(drop=True)
    return df, removed


def run_silver(settings: Settings, dates: list[str] | None = None) -> tuple[Path, dict]:
    raw = read_bronze(settings.bronze_dir, dates)
    if raw.empty:
        raise ValueError(f"No bronze data found in {settings.bronze_dir}")
    validate(raw, bronze_schema, "bronze")
    df, stats = clean_positions(raw, settings)
    validate(df, silver_schema, "silver")
    settings.silver_dir.mkdir(parents=True, exist_ok=True)
    out = settings.silver_dir / "positions.parquet"
    df.to_parquet(out, index=False)
    (settings.silver_dir / "quality.json").write_text(json.dumps(stats, indent=2))
    return out, stats
