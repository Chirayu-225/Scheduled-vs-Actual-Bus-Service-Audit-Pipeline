"""Poll a GTFS-RT VehiclePositions URL. Built to run unattended for days.

Each payload goes to Redpanda/Kafka when BUS_AUDIT_KAFKA_BOOTSTRAP is set. If it is not set,
the payload is decoded and written straight to the bronze Parquet layer.
With --record, the raw payloads are also kept in a .pbstream file for replay later.

The API key is sent in a request header (default x-api-key), never in the URL, and it is
removed from every log line.

One poll never stops the loop: network errors and HTTP errors are retried with exponential
backoff, and an undecodable payload is logged and skipped.
"""

from __future__ import annotations

import logging
import random
import struct
import time
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from urllib.parse import urlsplit

import requests

from ..config import Settings
from .bronze_writer import BronzeWriter
from .decode import feed_to_rows

log = logging.getLogger(__name__)

BACKOFF_CAP_S = 300.0
REQUEST_TIMEOUT_S = 20
FLUSH_EVERY_S = 300.0  # bronze files are written about every 5 minutes, not once per poll
LOG_MAX_BYTES = 5_000_000
LOG_BACKUPS = 10


def backoff_delay(failures: int, base_s: float, cap_s: float = BACKOFF_CAP_S) -> float:
    """Wait before the next try after `failures` failed polls in a row: base, 2x, 4x ... up to the cap."""
    return min(cap_s, base_s * 2 ** max(failures - 1, 0))


class SecretFilter(logging.Filter):
    """Replace a secret with *** in every log record that passes through a handler."""

    def __init__(self, secret: str):
        super().__init__()
        self.secret = secret

    def filter(self, record: logging.LogRecord) -> bool:
        if self.secret:
            record.msg = str(record.msg).replace(self.secret, "***")
            if record.args:
                args = record.args if isinstance(record.args, tuple) else (record.args,)
                record.args = tuple(a.replace(self.secret, "***") if isinstance(a, str) else a for a in args)
        return True


def setup_poll_logging(settings: Settings, log_file: Path | None = None) -> Path:
    """Log to the console and to a rotating file. The API key is removed from both."""
    log_file = Path(log_file or settings.log_dir / "poll.log")
    log_file.parent.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    file_handler = RotatingFileHandler(log_file, maxBytes=LOG_MAX_BYTES, backupCount=LOG_BACKUPS, encoding="utf-8")
    file_handler.setFormatter(fmt)
    root = logging.getLogger()
    root.addHandler(file_handler)
    if root.level == logging.NOTSET or root.level > logging.INFO:
        root.setLevel(logging.INFO)
    for handler in root.handlers:
        handler.addFilter(SecretFilter(settings.api_key))
    return log_file


def _kafka_producer(settings: Settings):
    if not settings.kafka_bootstrap:
        return None
    from confluent_kafka import Producer  # optional dependency

    return Producer({"bootstrap.servers": settings.kafka_bootstrap, "linger.ms": 50})


def poll(
    settings: Settings,
    url: str | None = None,
    max_polls: int | None = None,
    record: bool = False,
    *,
    sleep=time.sleep,
    clock=time.time,
) -> int:
    target = url or settings.realtime_url
    parts = urlsplit(target)
    shown = f"{parts.scheme}://{parts.netloc.rpartition('@')[2]}{parts.path}"  # no query string, no credentials
    headers = {settings.api_key_header: settings.api_key} if settings.api_key else {}
    secret = settings.api_key

    def clean(text) -> str:  # defence in depth: the key is not in the URL, but never log it anyway
        return str(text).replace(secret, "***") if secret else str(text)

    producer = _kafka_producer(settings)
    session = requests.Session()
    last_header_ts = None
    polls = 0
    failures = 0
    rows_total = 0
    record_fh = None
    if record:
        settings.raw_dir.mkdir(parents=True, exist_ok=True)
        rec_path: Path = settings.raw_dir / f"feed_{datetime.now():%Y%m%dT%H%M%S}.pbstream"
        record_fh = open(rec_path, "ab")
        log.info("recording raw feed to %s", rec_path)

    writer = None if producer else BronzeWriter(settings.bronze_dir, tz=settings.timezone, flush_rows=100_000)
    last_flush = time.monotonic()
    log.info("polling %s every %.0f s (key header: %s)", shown, settings.poll_seconds,
             settings.api_key_header if secret else "none")
    try:
        while max_polls is None or polls < max_polls:
            started = time.monotonic()
            polls += 1
            wait = settings.poll_seconds
            try:
                try:
                    resp = session.get(target, headers=headers, timeout=REQUEST_TIMEOUT_S)
                    resp.raise_for_status()
                except requests.RequestException as exc:
                    failures += 1
                    wait = backoff_delay(failures, settings.poll_seconds) * random.uniform(0.9, 1.1)
                    log.warning("poll %d: request failed (%d in a row), retrying in %.0f s: %s",
                                polls, failures, wait, clean(exc))
                else:
                    if failures:
                        log.info("poll %d: feed is back after %d failed polls", polls, failures)
                    failures = 0
                    payload = resp.content
                    try:
                        rows = feed_to_rows(payload)
                    except Exception as exc:  # noqa: BLE001 - one bad payload must not stop a multi-day recording
                        log.warning("poll %d: could not decode %d bytes, skipped: %s", polls, len(payload), clean(exc))
                    else:
                        stamps = [r["ts"] for r in rows if r["ts"] is not None]
                        age = f"{clock() - max(stamps):.0f}" if stamps else "n/a"
                        header_ts = rows[0]["feed_ts"] if rows else None
                        unchanged = header_ts is not None and header_ts == last_header_ts
                        log.info("poll %d: entities=%d bytes=%d newest_age_s=%s%s",
                                 polls, len(rows), len(payload), age, " (feed unchanged, skipped)" if unchanged else "")
                        if not unchanged:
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
                if writer and time.monotonic() - last_flush >= FLUSH_EVERY_S:
                    writer.flush()
                    last_flush = time.monotonic()
            except Exception as exc:  # noqa: BLE001 - disk full, Kafka down, anything else: log it and keep polling
                log.error("poll %d: unexpected error, continuing: %s: %s", polls, type(exc).__name__, clean(exc))
            if max_polls is not None and polls >= max_polls:
                break
            sleep(max(0.0, wait - (time.monotonic() - started)))
    except KeyboardInterrupt:  # Ctrl+C is a normal way to stop a recording, not an error
        log.info("Ctrl+C received after %d polls, flushing buffered rows to bronze", polls)
    finally:
        if writer:
            writer.flush()
        if producer:
            producer.flush(10)
        if record_fh:
            record_fh.close()
    log.info("stopped after %d polls, %d rows ingested", polls, rows_total)
    return rows_total
