import numpy as np
import pandas as pd
from google.transit import gtfs_realtime_pb2

from bus_audit.config import Settings
from bus_audit.gtfs_static import format_gtfs_time, parse_gtfs_time
from bus_audit.ingest.decode import feed_to_rows, read_pbstream, write_pbstream
from bus_audit.transform.arrivals import _split_by_direction
from bus_audit.transform.clean import clean_positions


def test_gtfs_time_round_trip():
    assert parse_gtfs_time("25:10:05") == 90605
    assert format_gtfs_time(90605) == "25:10:05"
    assert np.isnan(parse_gtfs_time(""))


def _feed(ts=1_700_000_000):
    feed = gtfs_realtime_pb2.FeedMessage()
    feed.header.gtfs_realtime_version = "2.0"
    feed.header.timestamp = ts
    ent = feed.entity.add()
    ent.id = "e1"
    ent.vehicle.vehicle.id = "DL1PC0001"
    ent.vehicle.trip.trip_id = "T1"
    ent.vehicle.trip.route_id = "R1"
    ent.vehicle.position.latitude = 28.61
    ent.vehicle.position.longitude = 77.21
    ent.vehicle.timestamp = ts - 5
    return feed.SerializeToString()


def test_decode_and_pbstream(tmp_path):
    rows = feed_to_rows(_feed())
    assert rows[0]["vehicle_id"] == "DL1PC0001"
    assert rows[0]["trip_id"] == "T1"
    assert rows[0]["ts"] == 1_700_000_000 - 5
    path = tmp_path / "x.pbstream"
    write_pbstream(path, [_feed(100), _feed(110)])
    assert len(list(read_pbstream(path))) == 2


def test_clean_removes_duplicates_jumps_and_bbox():
    base = 1_700_000_000
    rows = []
    for i in range(10):
        rows.append({"feed_ts": base + 10 * i, "vehicle_id": "V", "trip_id": "T", "route_id": "R",
                     "lat": 28.60 + 0.0003 * i, "lon": 77.20, "ts": base + 10 * i})
    rows.append(dict(rows[3]))                                    # duplicate
    rows[5] = {**rows[5], "lat": 28.70}                           # GPS jump of ~10 km
    rows.append({**rows[0], "vehicle_id": "W", "lat": 19.07, "lon": 72.87})  # outside Delhi
    df, stats = clean_positions(pd.DataFrame(rows), Settings())
    assert stats["duplicates_removed"] == 1
    assert stats["gps_jumps_removed"] == 1
    assert stats["out_of_bbox_removed"] == 1
    assert len(df) == 9


def test_direction_split_ignores_dwell_noise():
    out = np.linspace(0, 5000, 60)
    dwell = 5000 + np.random.default_rng(0).normal(0, 8, 20)
    back = np.linspace(5000, 0, 60)
    pieces = _split_by_direction(np.concatenate([out, dwell, back]))
    assert len(pieces) == 2


def test_feed_without_shapes_builds_patterns(sim_settings):
    """Many real feeds (Delhi included) ship no shapes.txt. Patterns then come from the stop order."""
    from bus_audit.gtfs_static import StaticGTFS, read_gtfs_zip

    settings, _, _ = sim_settings
    tables = read_gtfs_zip(settings.static_gtfs)
    tables.pop("shapes")
    tables["trips"] = tables["trips"].drop(columns=["shape_id"])
    g = StaticGTFS(tables)
    assert len(g.patterns) == 6
    assert g.trips["shape_id"].notna().all()
