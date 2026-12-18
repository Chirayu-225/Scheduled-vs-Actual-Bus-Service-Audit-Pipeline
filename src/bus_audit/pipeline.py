"""Run the batch pipeline: bronze -> silver -> gold -> corrected GTFS."""

from __future__ import annotations

import json
import logging
import time

from .analytics.metrics import run_metrics
from .config import Settings
from .gtfs_static import StaticGTFS
from .output.corrected_gtfs import write_corrected_gtfs
from .quality.gtfs_checks import check_gtfs
from .transform.arrivals import run_arrivals
from .transform.clean import run_silver

log = logging.getLogger(__name__)


def run_pipeline(settings: Settings, dates: list[str] | None = None) -> dict:
    timings: dict[str, float] = {}
    t0 = time.perf_counter()
    _, quality = run_silver(settings, dates)
    timings["silver_s"] = round(time.perf_counter() - t0, 2)
    log.info("silver: %s", quality)

    t0 = time.perf_counter()
    gtfs = StaticGTFS.from_zip(settings.static_gtfs, tz=settings.timezone, cache_dir=settings.cache_dir)
    _, n_arr = run_arrivals(settings, gtfs)
    timings["arrivals_s"] = round(time.perf_counter() - t0, 2)
    log.info("gold: %d stop arrivals", n_arr)

    t0 = time.perf_counter()
    summary = run_metrics(settings, gtfs)
    timings["metrics_s"] = round(time.perf_counter() - t0, 2)

    t0 = time.perf_counter()
    out, report = write_corrected_gtfs(settings, gtfs)
    errors = check_gtfs(out)
    timings["corrected_gtfs_s"] = round(time.perf_counter() - t0, 2)
    if errors:
        raise ValueError(f"Corrected GTFS failed checks: {errors}")

    summary["corrected_gtfs"] = str(out)
    summary["trips_retimed"] = int((report["segments_changed"] > 0).sum()) if len(report) else 0
    summary["timings"] = timings
    (settings.gold_dir / "summary.json").write_text(json.dumps(summary, indent=2, default=str))
    return summary
