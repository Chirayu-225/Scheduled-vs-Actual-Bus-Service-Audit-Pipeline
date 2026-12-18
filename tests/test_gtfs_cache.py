"""The Parquet pattern cache for static GTFS."""

import zipfile
from pathlib import Path

import numpy as np
import pandas as pd

from bus_audit.gtfs_static import StaticGTFS, zip_sha256


def _copy_zip(src: Path, dst: Path, drop: tuple[str, ...] = (), edit=None) -> Path:
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.namelist():
            if item in drop:
                continue
            data = zin.read(item)
            zout.writestr(item, edit(item, data) if edit else data)
    return dst


def _same_patterns(a: StaticGTFS, b: StaticGTFS) -> None:
    assert a.patterns.keys() == b.patterns.keys()
    for sid, p in a.patterns.items():
        q = b.patterns[sid]
        assert (p.route_id, p.stop_ids) == (q.route_id, q.stop_ids)
        assert np.array_equal(p.stop_dist, q.stop_dist)
        assert np.array_equal(np.asarray(p.line.coords), np.asarray(q.line.coords))
    assert (a.proj.lat0, a.proj.lon0) == (b.proj.lat0, b.proj.lon0)


def test_cache_is_written_then_used_and_gives_identical_patterns(sim_settings, tmp_path):
    settings, _, _ = sim_settings
    cache = tmp_path / "cache"
    cold = StaticGTFS.from_zip(settings.static_gtfs, cache_dir=cache)
    files = list(cache.glob("patterns-*.parquet"))
    assert len(files) == 1 and "shapes" in cold.tables
    warm = StaticGTFS.from_zip(settings.static_gtfs, cache_dir=cache)
    assert "shapes" not in warm.tables  # shapes.txt was not read: the cache was used
    _same_patterns(cold, warm)
    assert warm.trips["shape_id"].equals(cold.trips["shape_id"])
    # the cache does not change the schedule either
    day = [pd.Timestamp("2026-12-14").date()]
    pd.testing.assert_frame_equal(cold.scheduled_stop_times(day), warm.scheduled_stop_times(day))


def test_cache_is_keyed_by_the_zip_content(sim_settings, tmp_path):
    settings, _, _ = sim_settings
    cache = tmp_path / "cache"
    StaticGTFS.from_zip(settings.static_gtfs, cache_dir=cache)
    first = next(cache.glob("patterns-*.parquet"))

    def shift_stops(name, data):  # change the content, so the hash changes
        return data.replace(b"28.6", b"28.7") if name == "stops.txt" else data

    changed = _copy_zip(settings.static_gtfs, tmp_path / "changed.zip", edit=shift_stops)
    assert zip_sha256(changed) != zip_sha256(settings.static_gtfs)
    g = StaticGTFS.from_zip(changed, cache_dir=cache)
    assert "shapes" in g.tables  # no cache hit for the new zip: patterns were rebuilt
    files = list(cache.glob("patterns-*.parquet"))
    assert len(files) == 1 and files[0] != first  # the stale cache of the old zip was removed


def test_damaged_cache_is_rebuilt(sim_settings, tmp_path):
    settings, _, _ = sim_settings
    cache = tmp_path / "cache"
    good = StaticGTFS.from_zip(settings.static_gtfs, cache_dir=cache)
    next(cache.glob("patterns-*.parquet")).write_bytes(b"not parquet")
    again = StaticGTFS.from_zip(settings.static_gtfs, cache_dir=cache)
    _same_patterns(good, again)
    assert "shapes" in again.tables  # rebuilt from shapes.txt
    assert StaticGTFS.from_zip(settings.static_gtfs, cache_dir=cache).tables.get("shapes") is None  # and cached again


def test_feed_without_shapes_is_loaded_but_not_cached(sim_settings, tmp_path):
    settings, _, _ = sim_settings
    no_shapes = _copy_zip(settings.static_gtfs, tmp_path / "no_shapes.zip", drop=("shapes.txt",))
    cache = tmp_path / "cache"
    g = StaticGTFS.from_zip(no_shapes, cache_dir=cache)
    assert g.synthetic_shapes and len(g.patterns) > 0
    assert not list(cache.glob("patterns-*.parquet"))
