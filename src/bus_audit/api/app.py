"""FastAPI service: route scorecards, bunching alerts, ghost trips, drift, feed health,
the corrected GTFS download, and a mock GTFS-RT endpoint for offline demos."""

from __future__ import annotations

import json
import math
import time
from pathlib import Path

import pandas as pd
from fastapi import FastAPI, HTTPException, Query, Response
from fastapi.responses import FileResponse

from ..analytics.metrics import load_gold
from ..config import Settings, get_settings
from ..ingest.decode import read_pbstream


def _records(df: pd.DataFrame, limit: int | None = None) -> list[dict]:
    if limit is not None:
        df = df.head(limit)
    out = json.loads(df.to_json(orient="records"))
    return [{k: (None if isinstance(v, float) and math.isnan(v) else v) for k, v in r.items()} for r in out]


class MockFeed:
    """Serve recorded feed messages at a chosen speed, as if they came from the live API."""

    def __init__(self, files: list[Path], speed: float):
        self.messages = [m for f in files for m in read_pbstream(f)]
        self.speed = speed
        self.started = time.monotonic()

    def current(self) -> bytes:
        if not self.messages:
            raise HTTPException(404, "no recorded feed messages")
        elapsed = (time.monotonic() - self.started) * self.speed
        idx = int(elapsed // 10) % len(self.messages)  # messages are 10 s apart
        return self.messages[idx]


def create_app(settings: Settings | None = None, mock_speed: float = 10.0) -> FastAPI:
    settings = settings or get_settings()
    app = FastAPI(title="Scheduled vs Actual Bus Service Audit Pipeline API", version="0.1.0")
    state: dict = {}

    @app.get("/health")
    def health():
        return {"status": "ok", "gold_ready": (settings.gold_dir / "summary.json").exists()}

    @app.get("/summary")
    def summary():
        path = settings.gold_dir / "summary.json"
        if not path.exists():
            raise HTTPException(404, "Run the pipeline first: bus-audit run")
        return json.loads(path.read_text())

    @app.get("/routes")
    def routes():
        return _records(load_gold(settings, "route_scorecard"))

    @app.get("/routes/{route_id}/scorecard")
    def route_scorecard(route_id: str):
        card = load_gold(settings, "route_scorecard")
        row = card[card["route_id"] == route_id] if not card.empty else card
        if row.empty:
            raise HTTPException(404, f"route {route_id} not found")
        hourly = load_gold(settings, "on_time_route_hour")
        drift = load_gold(settings, "trip_drift")
        return {
            "scorecard": _records(row)[0],
            "on_time_by_hour": _records(hourly[hourly["route_id"] == route_id]),
            "drift_by_hour": _records(drift[drift["route_id"] == route_id]),
        }

    @app.get("/alerts/bunching")
    def bunching_alerts(route_id: str | None = None, limit: int = Query(100, le=1000)):
        df = load_gold(settings, "bunching_incidents")
        if route_id and not df.empty:
            df = df[df["route_id"] == route_id]
        return _records(df.sort_values("start_ts", ascending=False) if not df.empty else df, limit)

    @app.get("/ghost-trips")
    def ghost_trips(route_id: str | None = None, confidence: str | None = None):
        df = load_gold(settings, "ghost_trips")
        if route_id and not df.empty:
            df = df[df["route_id"] == route_id]
        if confidence and not df.empty:
            df = df[df["confidence"] == confidence]
        return _records(df)

    @app.get("/drift")
    def drift(route_id: str | None = None, level: str = Query("trip", pattern="^(trip|segment)$")):
        df = load_gold(settings, "trip_drift" if level == "trip" else "segment_drift")
        if route_id and not df.empty:
            df = df[df["route_id"] == route_id]
        return _records(df)

    @app.get("/feed-health")
    def feed_health():
        return _records(load_gold(settings, "feed_health"))

    @app.get("/corrected-gtfs")
    def corrected_gtfs():
        path = settings.output_dir / "corrected_gtfs_latest.zip"
        if not path.exists():
            raise HTTPException(404, "No corrected feed yet. Run the pipeline first.")
        return FileResponse(path, media_type="application/zip", filename="corrected_gtfs.zip")

    @app.get("/mock/VehiclePositions.pb")
    def mock_feed():
        if "mock" not in state:
            files = sorted(settings.raw_dir.glob("*.pbstream"))
            if not files:
                raise HTTPException(404, "No recorded feed. Run `bus-audit simulate` first.")
            state["mock"] = MockFeed(files, mock_speed)
        return Response(content=state["mock"].current(), media_type="application/x-protobuf")

    return app


app = create_app()
