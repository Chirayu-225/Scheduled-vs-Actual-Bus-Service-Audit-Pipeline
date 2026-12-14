"""Central settings. All values can be changed with environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default)


@dataclass(frozen=True)
class Settings:
    data_dir: Path = field(default_factory=lambda: Path(_env("BUS_AUDIT_DATA_DIR", "data")))
    timezone: str = field(default_factory=lambda: _env("BUS_AUDIT_TZ", "Asia/Kolkata"))

    # Live feed (Delhi Open Transit Data). Register at https://otd.delhi.gov.in to get a key.
    realtime_url: str = field(
        default_factory=lambda: _env(
            "BUS_AUDIT_RT_URL", "https://otd.delhi.gov.in/api/realtime/VehiclePositions.pb"
        )
    )
    api_key: str = field(default_factory=lambda: _env("BUS_AUDIT_API_KEY", ""))
    poll_seconds: float = field(default_factory=lambda: float(_env("BUS_AUDIT_POLL_SECONDS", "10")))

    # Optional Redpanda / Kafka. Empty value = write straight to Parquet.
    kafka_bootstrap: str = field(default_factory=lambda: _env("BUS_AUDIT_KAFKA_BOOTSTRAP", ""))
    kafka_topic: str = field(default_factory=lambda: _env("BUS_AUDIT_KAFKA_TOPIC", "vehicle_positions"))

    # Cleaning rules
    bbox: tuple[float, float, float, float] = (76.80, 28.38, 77.40, 28.90)  # min_lon, min_lat, max_lon, max_lat (Delhi NCT)
    max_speed_kmh: float = 90.0
    max_snap_offset_m: float = 100.0

    # Metrics rules
    bunching_ratio: float = 0.25  # observed headway < 25% of scheduled headway = bunching
    on_time_early_s: int = -60
    on_time_late_s: int = 300
    min_samples_for_correction: int = 3

    @property
    def static_gtfs(self) -> Path:
        return self.data_dir / "static" / "gtfs.zip"

    @property
    def raw_dir(self) -> Path:
        return self.data_dir / "raw"

    @property
    def bronze_dir(self) -> Path:
        return self.data_dir / "bronze" / "vehicle_positions"

    @property
    def silver_dir(self) -> Path:
        return self.data_dir / "silver"

    @property
    def gold_dir(self) -> Path:
        return self.data_dir / "gold"

    @property
    def output_dir(self) -> Path:
        return self.data_dir / "output"


def get_settings() -> Settings:
    return Settings()
