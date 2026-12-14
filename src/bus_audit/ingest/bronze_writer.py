"""Buffer decoded rows and write them as Parquet, split by date and hour (Hive style)."""

from __future__ import annotations

import uuid
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from .decode import BRONZE_COLUMNS


class BronzeWriter:
    def __init__(self, root: Path, tz: str = "Asia/Kolkata", flush_rows: int = 50_000):
        self.root = Path(root)
        self.tz = ZoneInfo(tz)
        self.flush_rows = flush_rows
        self._buffer: list[dict] = []
        self.files_written: list[Path] = []
        self.rows_written = 0

    def add(self, rows: list[dict]) -> None:
        self._buffer.extend(rows)
        if len(self._buffer) >= self.flush_rows:
            self.flush()

    def flush(self) -> None:
        if not self._buffer:
            return
        df = pd.DataFrame(self._buffer, columns=BRONZE_COLUMNS)
        self._buffer = []
        df["feed_ts"] = df["feed_ts"].astype("int64")
        df["ts"] = df["ts"].astype("int64")
        local = pd.to_datetime(df["feed_ts"], unit="s", utc=True).dt.tz_convert(self.tz)
        df["_dt"] = local.dt.strftime("%Y-%m-%d")
        df["_hour"] = local.dt.strftime("%H")
        for (dt, hour), part in df.groupby(["_dt", "_hour"]):
            out_dir = self.root / f"dt={dt}" / f"hour={hour}"
            out_dir.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
            path = out_dir / f"part-{stamp}-{uuid.uuid4().hex[:8]}.parquet"
            part.drop(columns=["_dt", "_hour"]).to_parquet(path, index=False)
            self.files_written.append(path)
            self.rows_written += len(part)

    def __enter__(self) -> BronzeWriter:
        return self

    def __exit__(self, *exc) -> None:
        self.flush()
