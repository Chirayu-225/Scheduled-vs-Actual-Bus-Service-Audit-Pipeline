"""Load recorded feed files (.pbstream) into the bronze layer.

Use this for the demo: record the live feed for 2-3 days before the event, then replay it.
"""

from __future__ import annotations

import logging
from pathlib import Path

from ..config import Settings
from .bronze_writer import BronzeWriter
from .decode import feed_to_rows, read_pbstream

log = logging.getLogger(__name__)


def replay_files(settings: Settings, files: list[Path] | None = None) -> int:
    files = files or sorted(settings.raw_dir.glob("*.pbstream"))
    if not files:
        raise FileNotFoundError(f"No .pbstream files in {settings.raw_dir}. Run `bus-audit simulate` or `bus-audit poll --record` first.")
    total = 0
    with BronzeWriter(settings.bronze_dir, tz=settings.timezone) as writer:
        for path in files:
            n_msgs = 0
            for payload in read_pbstream(path):
                writer.add(feed_to_rows(payload))
                n_msgs += 1
            log.info("replayed %s messages from %s", n_msgs, path.name)
        writer.flush()
        total = writer.rows_written
    return total
