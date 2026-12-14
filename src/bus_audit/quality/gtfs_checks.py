"""Fast built-in checks for a GTFS zip. For a full check, also run the MobilityData validator
(see scripts/validate_gtfs.sh)."""

from __future__ import annotations

from pathlib import Path

from ..gtfs_static import read_gtfs_zip


def check_gtfs(path: str | Path) -> list[str]:
    errors: list[str] = []
    t = read_gtfs_zip(path)
    stop_ids = set(t["stops"]["stop_id"])
    trip_ids = set(t["trips"]["trip_id"])
    route_ids = set(t["routes"]["route_id"])
    st = t["stop_times"]

    if missing := set(st["stop_id"]) - stop_ids:
        errors.append(f"stop_times references {len(missing)} unknown stop_id values")
    if missing := set(st["trip_id"]) - trip_ids:
        errors.append(f"stop_times references {len(missing)} unknown trip_id values")
    if missing := set(t["trips"]["route_id"]) - route_ids:
        errors.append(f"trips references {len(missing)} unknown route_id values")
    if "shapes" in t and "shape_id" in t["trips"]:
        if missing := set(t["trips"]["shape_id"].dropna()) - set(t["shapes"]["shape_id"]):
            errors.append(f"trips references {len(missing)} unknown shape_id values")

    def secs(v: str) -> int:
        h, m, s = v.split(":")
        return int(h) * 3600 + int(m) * 60 + int(s)

    st = st.dropna(subset=["arrival_time", "departure_time"]).copy()
    st["seq"] = st["stop_sequence"].astype(int)
    st["arr"] = st["arrival_time"].map(secs)
    st["dep"] = st["departure_time"].map(secs)
    st = st.sort_values(["trip_id", "seq"])
    if (st["dep"] < st["arr"]).any():
        errors.append(f"{int((st['dep'] < st['arr']).sum())} stop times depart before they arrive")
    back = st.groupby("trip_id")["arr"].diff() < 0
    if back.any():
        errors.append(f"{int(back.sum())} stop times go backwards in time inside a trip")
    return errors
