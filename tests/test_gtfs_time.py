"""GTFS loading: vectorised time parsing."""

import numpy as np
import pandas as pd

from bus_audit.gtfs_static import parse_gtfs_time, parse_gtfs_times


def test_parse_gtfs_times_matches_the_scalar_parser():
    values = pd.Series(["06:05:00", "25:10:05", "6:05:00", "06:05:00", None, "", np.nan, "100:00:00"])
    got = parse_gtfs_times(values)
    want = np.array([parse_gtfs_time(v) for v in values])
    assert np.array_equal(got, want, equal_nan=True)
    assert got[1] == 90605 and np.isnan(got[4]) and np.isnan(got[5])
