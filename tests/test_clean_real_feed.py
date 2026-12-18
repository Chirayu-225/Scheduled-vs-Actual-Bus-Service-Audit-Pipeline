"""Silver cleaning rules found on the real Delhi recording: partial polls and GPS clocks in the future."""

import pandas as pd

from bus_audit.config import Settings
from bus_audit.transform.clean import clean_positions, degraded_polls

T0 = 1_800_000_000


def _raw(polls: int = 20, vehicles: int = 50, partial: dict[int, int] | None = None) -> pd.DataFrame:
    """polls x vehicles positions. partial = {poll_number: how many vehicles that poll carries}."""
    rows = []
    for p in range(polls):
        feed_ts = T0 + 30 * p
        for v in range(partial.get(p, vehicles) if partial else vehicles):
            rows.append({"feed_ts": feed_ts, "vehicle_id": f"V{v}", "trip_id": None, "route_id": "R1",
                         "lat": 28.6 + 0.0005 * p, "lon": 77.2 + 0.001 * v, "ts": feed_ts - 5})
    return pd.DataFrame(rows)


def test_a_poll_with_far_fewer_vehicles_is_degraded():
    raw = _raw(partial={7: 15, 12: 40})
    assert list(degraded_polls(raw)) == [T0 + 30 * 7, T0 + 30 * 12]


def test_normal_polls_are_not_degraded_even_when_the_fleet_shrinks_slowly():
    raw = _raw(partial={p: 50 - p for p in range(20)})  # 50 -> 31 vehicles over 20 polls, one fewer each time
    assert len(degraded_polls(raw)) == 0


def test_degraded_polls_are_excluded_and_counted():
    df, stats = clean_positions(_raw(partial={7: 15}), Settings())
    assert stats["polls"] == 20
    assert stats["degraded_polls_excluded"] == 1
    assert stats["degraded_rows_excluded"] == 15
    assert (T0 + 30 * 7) not in set(df["feed_ts"])


def test_gps_clock_in_the_future_is_removed():
    raw = _raw(polls=5, vehicles=3)
    raw.loc[raw.index[-1], "ts"] = raw["feed_ts"].iloc[-1] + 90  # 90 s ahead of the feed's own clock
    df, stats = clean_positions(raw, Settings())
    assert stats["future_removed"] == 1
    assert (df["feed_ts"] - df["ts"]).min() >= -60  # the silver schema accepts what is left
