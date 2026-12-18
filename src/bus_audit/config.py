"""Central settings. All values can be changed with environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default)


def load_dotenv(path: str | Path = ".env") -> None:
    """Read KEY=VALUE lines from a .env file into os.environ. Real environment variables win."""
    path = Path(path)
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, _, value = line.removeprefix("export ").partition("=")
        name, value = name.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if name:
            os.environ.setdefault(name, value)


@dataclass(frozen=True)
class Settings:
    data_dir: Path = field(default_factory=lambda: Path(_env("BUS_AUDIT_DATA_DIR", "data")))
    timezone: str = field(default_factory=lambda: _env("BUS_AUDIT_TZ", "Asia/Kolkata"))

    # Live feed: Delhi Transport Stack, vehicle positions of the Delhi buses. The URL carries no key; the key goes
    # in the x-api-key header (BUS_AUDIT_API_KEY). Register at https://delhi.transportstack.in to get one.
    realtime_url: str = field(
        default_factory=lambda: _env(
            "BUS_AUDIT_RT_URL",
            "https://dts-backend.transportstack.in/api/dataset/otd/get-file?agency=delhi-buses&category=realtime_gtfs&filename=VehiclePositions.pb",
        )
    )
    api_key: str = field(default_factory=lambda: _env("BUS_AUDIT_API_KEY", ""))
    api_key_header: str = field(default_factory=lambda: _env("BUS_AUDIT_API_KEY_HEADER", "x-api-key"))
    poll_seconds: float = field(default_factory=lambda: float(_env("BUS_AUDIT_POLL_SECONDS", "30")))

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
    def cache_dir(self) -> Path:
        return self.data_dir / "cache"

    @property
    def log_dir(self) -> Path:
        return self.data_dir / "logs"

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
    load_dotenv()
    return Settings()
