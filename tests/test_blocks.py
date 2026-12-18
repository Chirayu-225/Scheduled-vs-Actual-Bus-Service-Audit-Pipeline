"""Blocks of positions per live (vehicle, trip_id), and the merging of reissued trip_ids."""

import pandas as pd

from bus_audit.transform.blocks import block_ids

T0 = 1_800_000_000


def _pos(rows):
    return pd.DataFrame(rows, columns=["vehicle_id", "trip_id", "route_id", "ts", "lat", "lon"]).sort_values(["vehicle_id", "ts"])


def _runs(rows, **kw):
    pos = _pos(rows)
    ids, stats = block_ids(pos, **kw)
    return ids.tolist(), stats


def test_a_reissued_trip_id_that_continues_from_the_same_place_is_one_run():
    rows = [("V", "R_09_00_1", "R", T0 + 60 * i, 28.60 + 0.001 * i, 77.2) for i in range(5)]
    rows += [("V", "R_09_00_2", "R", T0 + 60 * i, 28.60 + 0.001 * i, 77.2) for i in range(5, 9)]  # next minute, 100 m on
    ids, stats = _runs(rows)
    assert len(set(ids)) == 1 and stats["keys"] == 2 and stats["blocks"] == 2 and stats["runs"] == 1


def test_a_successor_that_starts_far_away_or_much_later_or_on_another_route_stays_separate():
    first = [("V", "A", "R", T0 + 60 * i, 28.60, 77.2) for i in range(4)]
    far = first + [("V", "B", "R", T0 + 300 + 60 * i, 28.70, 77.2) for i in range(3)]  # 11 km away
    late = first + [("V", "B", "R", T0 + 180 + 1200 + 60 * i, 28.60, 77.2) for i in range(3)]  # 20 min later
    other = first + [("V", "B", "Q", T0 + 300 + 60 * i, 28.60, 77.2) for i in range(3)]
    for rows in (far, late, other):
        ids, stats = _runs(rows)
        assert len(set(ids)) == 2 and stats["runs"] == 2


def test_a_different_vehicle_is_never_merged_and_merging_can_be_turned_off():
    rows = [("V1", "A", "R", T0 + 60 * i, 28.6, 77.2) for i in range(3)] + [("V2", "B", "R", T0 + 200 + 60 * i, 28.6, 77.2) for i in range(3)]
    assert _runs(rows)[1]["runs"] == 2
    both = [("V", "A", "R", T0 + 60 * i, 28.6, 77.2) for i in range(3)] + [("V", "B", "R", T0 + 200 + 60 * i, 28.6, 77.2) for i in range(3)]
    assert _runs(both)[1]["runs"] == 1 and _runs(both, merge=False)[1]["runs"] == 2


def test_a_key_silent_for_more_than_10_min_is_cut_in_two():
    rows = [("V", "A", "R", T0 + 60 * i, 28.6, 77.2) for i in range(3)] + [("V", "A", "R", T0 + 1500 + 60 * i, 28.6, 77.2) for i in range(3)]
    ids, stats = _runs(rows)
    assert stats["keys"] == 1 and stats["blocks"] == 2 and stats["runs"] == 2  # the same key is not merged across the gap
