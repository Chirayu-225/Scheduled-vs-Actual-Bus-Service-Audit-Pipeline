"""Decode GTFS-RT VehiclePositions protobuf messages into flat rows."""

from __future__ import annotations

import struct
from collections.abc import Iterator
from pathlib import Path

from google.transit import gtfs_realtime_pb2

BRONZE_COLUMNS = [
    "feed_ts", "entity_id", "vehicle_id", "trip_id", "route_id", "start_date", "start_time",
    "lat", "lon", "bearing", "speed", "ts",
]


def feed_to_rows(payload: bytes) -> list[dict]:
    feed = gtfs_realtime_pb2.FeedMessage()
    feed.ParseFromString(payload)
    feed_ts = int(feed.header.timestamp) if feed.header.HasField("timestamp") else None
    rows = []
    for ent in feed.entity:
        if not ent.HasField("vehicle"):
            continue
        vp = ent.vehicle
        if not vp.HasField("position"):
            continue
        vehicle_id = vp.vehicle.id or vp.vehicle.label or ent.id
        ts = int(vp.timestamp) if vp.HasField("timestamp") else feed_ts
        rows.append(
            {
                "feed_ts": feed_ts if feed_ts is not None else ts,
                "entity_id": ent.id,
                "vehicle_id": vehicle_id,
                "trip_id": vp.trip.trip_id or None,
                "route_id": vp.trip.route_id or None,
                "start_date": vp.trip.start_date or None,
                "start_time": vp.trip.start_time or None,
                "lat": float(vp.position.latitude),
                "lon": float(vp.position.longitude),
                "bearing": float(vp.position.bearing) if vp.position.HasField("bearing") else None,
                "speed": float(vp.position.speed) if vp.position.HasField("speed") else None,
                "ts": ts,
            }
        )
    return rows


# ---------------------------------------------------------------- .pbstream files
# A simple length-prefixed container: [4-byte big-endian length][FeedMessage bytes] ...
def write_pbstream(path: Path, messages: list[bytes]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as fh:
        for msg in messages:
            fh.write(struct.pack(">I", len(msg)))
            fh.write(msg)


def read_pbstream(path: Path) -> Iterator[bytes]:
    with open(path, "rb") as fh:
        while True:
            head = fh.read(4)
            if len(head) < 4:
                return
            (n,) = struct.unpack(">I", head)
            yield fh.read(n)
