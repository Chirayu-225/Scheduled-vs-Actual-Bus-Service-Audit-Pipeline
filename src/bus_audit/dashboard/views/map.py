"""Map: replay where the buses were, minute by minute."""

from __future__ import annotations

import pandas as pd
import pydeck as pdk
import streamlit as st

from bus_audit.dashboard import ui

BLUE, AMBER = [29, 78, 216], [217, 119, 6]


@st.cache_data(show_spinner="Loading bus positions...")
def positions(path: str, _stamp: float) -> pd.DataFrame:
    cols = ["vehicle_id", "route_id", "ts", "lat", "lon"]
    return pd.read_parquet(path, columns=cols).sort_values("ts")


@ui.safe
def render() -> None:
    ui.page_title("Map")
    path = ui.settings().silver_dir / "snapped_positions.parquet"
    if not path.exists():
        ui.empty_state("map data")
        return
    pos = positions(str(path), path.stat().st_mtime)
    lo, hi = int(pos["ts"].min()), int(pos["ts"].max())
    ui.takeaway("Drag the time to replay where the buses were. Orange buses were in a clumped-buses incident in the last 5 minutes.")
    c1, c2 = st.columns([3, 1])
    steps = list(range(lo, hi + 1, 30))
    t = c1.select_slider("Time", options=steps, value=steps[len(steps) // 2],
                         format_func=lambda x: ui.local(pd.Series([x])).iloc[0].strftime("%H:%M:%S"))
    routes = sorted(pos["route_id"].dropna().unique())
    route = c2.selectbox("Route", ["All routes"] + routes, format_func=lambda r: r if r == "All routes" else ui.route_label(r))
    when = ui.local(pd.Series([t])).iloc[0]
    near = pos[(pos["ts"] <= t) & (pos["ts"] > t - 60)].groupby("vehicle_id").tail(1)
    if route != "All routes":
        near = near[near["route_id"] == route]
    events = ui.table("bunching_events")
    clumped: set = set()
    if not events.empty:
        live = events[(events["obs_ts"] <= t) & (events["obs_ts"] > t - 300)]
        clumped = set(live["vehicle_id"]) | set(live["leader_vehicle_id"])
    near = near.assign(color=[AMBER if v in clumped else BLUE for v in near["vehicle_id"]],
                       route=near["route_id"].map(ui.route_label))
    ui.kpi_row([
        dict(label="Time", value=when.strftime("%H:%M:%S"), caption=when.strftime("%d %b %Y %Z")),
        dict(label="Buses on the map", value=f"{len(near):,}", caption="reporting in the last minute", kind="high"),
        dict(label="In a clumped incident", value=f"{int(near['vehicle_id'].isin(clumped).sum()):,}",
             caption="in the last 5 minutes", kind="experimental"),
    ])
    layer = pdk.Layer("ScatterplotLayer", near, get_position="[lon, lat]", get_fill_color="color", get_radius=90,
                      radius_min_pixels=3, pickable=True)
    view = pdk.ViewState(latitude=float(pos["lat"].mean()), longitude=float(pos["lon"].mean()), zoom=10.5)
    dark = ui.palette()["bg"] != "#FFFFFF"
    st.pydeck_chart(pdk.Deck(layers=[layer], initial_view_state=view, map_style="dark" if dark else "light",
                             tooltip={"text": "{vehicle_id}\nroute {route}"}), height=520)
    st.caption("Only buses that matched a route line are drawn, so this is a subset of all buses.")
