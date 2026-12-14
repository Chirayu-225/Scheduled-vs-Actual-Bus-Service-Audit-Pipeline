"""Poll a GTFS-RT VehiclePositions URL.

Each payload goes to Redpanda/Kafka when BUS_AUDIT_KAFKA_BOOTSTRAP is set. If it is not set,
the payload is decoded and written straight to the bronze Parquet layer.
With --record, the raw payloads are also kept in a .pbstream file for replay later.
"""

from __future__ import annotations

import logging
import struct
import time
from datetime import datetime
from pathlib import Path

import requests

from ..config import Settings
from .bronze_writer import BronzeWriter
from .decode import feed_to_rows

log = logging.getLogger(__name__)


def _build_url(settings: Settings, url: str | None) -> str:
    url = url or settings.realtime_url
    if settings.api_key and "key=" not in url:
        url += ("&" if "?" in url else "?") + f"key={settings.api_key}"
    return url


def _kafka_producer(settings: Settings):
    if not settings.kafka_bootstrap:
        return None
    from confluent_kafka import Producer  # optional dependency

    return Producer({"bootstrap.servers": settings.kafka_bootstrap, "linger.ms": 50})


def poll(settings: Settings, url: str | None = None, max_polls: int | None = None, record: bool = False) -> int:
    target = _build_url(settings, url)
    producer = _kafka_producer(settings)
    session = requests.Session()
    last_header_ts = None
    polls = 0
    rows_total = 0
    record_fh = None
    if record:
        settings.raw_dir.mkdir(parents=True, exist_ok=True)
        rec_path: Path = settings.raw_dir / f"feed_{datetime.now():%Y%m%dT%H%M%S}.pbstream"
        record_fh = open(rec_path, "ab")
        log.info("recording raw feed to %s", rec_path)

    writer = None if producer else BronzeWriter(settings.bronze_dir, tz=settings.timezone, flush_rows=5_000)
    try:
        while max_polls is None or polls < max_polls:
            started = time.monotonic()
            polls += 1
            try:
                resp = session.get(target, timeout=15)
                resp.raise_for_status()
                payload = resp.content
                rows = feed_to_rows(payload)
                header_ts = rows[0]["feed_ts"] if rows else None
                if header_ts is not None and header_ts == last_header_ts:
                    log.debug("feed not updated since last poll; skipping")
                else:
                    last_header_ts = header_ts
                    if record_fh:
                        record_fh.write(struct.pack(">I", len(payload)))
                        record_fh.write(payload)
                        record_fh.flush()
                    if producer:
                        producer.produce(settings.kafka_topic, value=payload)
                        producer.poll(0)
                    else:
                        writer.add(rows)
                    rows_total += len(rows)
                    log.info("poll %d: %d vehicles", polls, len(rows))
            except (requests.RequestException, ValueError) as exc:
                log.warning("poll %d failed: %s", polls, exc)
            if max_polls is not None and polls >= max_polls:
                break
            time.sleep(max(0.0, settings.poll_seconds - (time.monotonic() - started)))
    finally:
        if writer:
            writer.flush()
        if producer:
            producer.flush(10)
        if record_fh:
            record_fh.close()
    return rows_total
