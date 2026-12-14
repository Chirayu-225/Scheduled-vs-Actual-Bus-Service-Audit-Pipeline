"""Consume raw GTFS-RT payloads from Redpanda/Kafka and write them to the bronze layer."""

from __future__ import annotations

import logging

from ..config import Settings
from .bronze_writer import BronzeWriter
from .decode import feed_to_rows

log = logging.getLogger(__name__)


def consume(settings: Settings, max_messages: int | None = None, idle_timeout_s: float | None = None) -> int:
    if not settings.kafka_bootstrap:
        raise RuntimeError("Set BUS_AUDIT_KAFKA_BOOTSTRAP (for example localhost:19092) to use the consumer.")
    from confluent_kafka import Consumer  # optional dependency

    consumer = Consumer(
        {
            "bootstrap.servers": settings.kafka_bootstrap,
            "group.id": "bus-audit-bronze",
            "auto.offset.reset": "earliest",
            "enable.auto.commit": False,
        }
    )
    consumer.subscribe([settings.kafka_topic])
    n = 0
    idle = 0.0
    writer = BronzeWriter(settings.bronze_dir, tz=settings.timezone, flush_rows=5_000)
    try:
        while max_messages is None or n < max_messages:
            msg = consumer.poll(1.0)
            if msg is None:
                idle += 1.0
                if idle_timeout_s is not None and idle >= idle_timeout_s:
                    break
                continue
            idle = 0.0
            if msg.error():
                log.warning("kafka error: %s", msg.error())
                continue
            writer.add(feed_to_rows(msg.value()))
            n += 1
            if n % 30 == 0:  # about every 5 minutes of a 10 s feed
                writer.flush()
                consumer.commit(asynchronous=False)
    finally:
        writer.flush()
        try:
            consumer.commit(asynchronous=False)
        except Exception:  # noqa: BLE001 - nothing to commit
            pass
        consumer.close()
    return n
