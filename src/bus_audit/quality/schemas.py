"""Pandera schemas. Each pipeline layer is checked before it is written."""

from __future__ import annotations

import pandera.pandas as pa
from pandera.pandas import Check, Column, DataFrameSchema

bronze_schema = DataFrameSchema(
    {
        "feed_ts": Column("int64"),
        "vehicle_id": Column(str),
        "trip_id": Column(str, nullable=True),
        "route_id": Column(str, nullable=True),
        "lat": Column(float, Check.in_range(-90, 90)),
        "lon": Column(float, Check.in_range(-180, 180)),
        "ts": Column("int64"),
    },
    strict=False,
    coerce=True,
)

silver_schema = DataFrameSchema(
    {
        "vehicle_id": Column(str),
        "trip_id": Column(str, nullable=True),
        "lat": Column(float, Check.in_range(-90, 90)),
        "lon": Column(float, Check.in_range(-180, 180)),
        "ts": Column("int64"),
        "feed_ts": Column("int64"),
    },
    checks=[
        Check(lambda df: ~df.duplicated(["vehicle_id", "ts"]), error="duplicate (vehicle_id, ts) rows"),
        Check(lambda df: (df["feed_ts"] - df["ts"]) >= -60, error="GPS timestamp is in the future"),
    ],
    strict=False,
    coerce=True,
)

arrivals_schema = DataFrameSchema(
    {
        "run_id": Column(str),
        "vehicle_id": Column(str),
        "shape_id": Column(str),
        "route_id": Column(str),
        "stop_id": Column(str),
        "obs_ts": Column("int64"),
        "trip_id": Column(str, nullable=True),
        "delay_s": Column(float, nullable=True, checks=Check.in_range(-7200, 7200)),
        "matched": Column(bool),
        "trip_id_source": Column(str, Check.isin(["feed", "inferred", "none"])),
    },
    checks=[Check(lambda df: ~df.duplicated(["run_id", "pattern_idx"]), error="a run passes the same pattern position twice")],
    strict=False,
    coerce=True,
)


def validate(df, schema: DataFrameSchema, name: str):
    try:
        return schema.validate(df, lazy=True)
    except pa.errors.SchemaErrors as exc:
        raise ValueError(f"{name} failed data quality checks:\n{exc.failure_cases.head(20)}") from exc
