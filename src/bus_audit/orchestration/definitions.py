"""Dagster assets for the nightly batch. Start the UI with: dagster dev -m bus_audit.orchestration.definitions"""


import dagster as dg

from ..analytics.metrics import run_metrics
from ..config import get_settings
from ..gtfs_static import StaticGTFS
from ..output.corrected_gtfs import write_corrected_gtfs
from ..quality.gtfs_checks import check_gtfs
from ..transform.arrivals import run_arrivals
from ..transform.clean import run_silver


@dg.asset(group_name="silver", description="Deduplicated and cleaned GPS positions.")
def silver_positions(context: dg.AssetExecutionContext) -> dg.MaterializeResult:
    path, stats = run_silver(get_settings())
    context.log.info(f"silver stats: {stats}")
    return dg.MaterializeResult(metadata={"path": str(path), **{k: dg.MetadataValue.int(v) for k, v in stats.items()}})


@dg.asset(deps=[silver_positions], group_name="gold", description="Observed time at each stop, matched to scheduled trips.")
def stop_arrivals() -> dg.MaterializeResult:
    s = get_settings()
    path, n = run_arrivals(s, StaticGTFS.from_zip(s.static_gtfs, tz=s.timezone, cache_dir=s.cache_dir))
    return dg.MaterializeResult(metadata={"path": str(path), "rows": n})


@dg.asset(deps=[stop_arrivals], group_name="gold", description="Ghost trips, bunching, on-time %, drift, feed health.")
def audit_metrics() -> dg.MaterializeResult:
    summary = run_metrics(get_settings())
    meta = {k: v for k, v in summary.items() if isinstance(v, int | float) and not isinstance(v, bool)}
    if summary.get("headline"):
        meta["headline"] = summary["headline"]["text"]
    return dg.MaterializeResult(metadata=meta)


@dg.asset(deps=[audit_metrics], group_name="output", description="GTFS zip re-timed with observed segment times.")
def corrected_gtfs() -> dg.MaterializeResult:
    out, report = write_corrected_gtfs(get_settings())
    errors = check_gtfs(out)
    if errors:
        raise dg.Failure(description=f"corrected GTFS failed checks: {errors}")
    return dg.MaterializeResult(metadata={"path": str(out), "trips_retimed": int((report["segments_changed"] > 0).sum())})


nightly_job = dg.define_asset_job("nightly_audit", selection=dg.AssetSelection.all())
nightly_schedule = dg.ScheduleDefinition(job=nightly_job, cron_schedule="30 2 * * *", execution_timezone="Asia/Kolkata")

defs = dg.Definitions(
    assets=[silver_positions, stop_arrivals, audit_metrics, corrected_gtfs],
    jobs=[nightly_job],
    schedules=[nightly_schedule],
)
