"""Data and Methods: everything behind the numbers, inside expanders."""

from __future__ import annotations

import re

import pandas as pd
import pydeck as pdk
import streamlit as st

from bus_audit.dashboard import ui

FALLBACK_LIMITS = ("The feed does not carry every bus. A bus is matched to a scheduled trip by route and start time, "
                   "which cannot be checked. Results come from one recording.")


def known_limits() -> str:
    if ui.RESULTS_MD.exists():
        m = re.search(r"## Known limits\n(.*?)(?=\n## |\Z)", ui.RESULTS_MD.read_text(encoding="utf-8"), re.S)
        if m:
            return m.group(1).strip()
    return FALLBACK_LIMITS


@ui.safe
def render() -> None:
    s = ui.load_summary() or {}
    ui.page_title("Data and Methods")
    ui.takeaway("Everything behind the numbers. Open a section to see it.")

    with st.expander("How to read the numbers", expanded=True):
        st.markdown(f"{ui.badge('high')} a direct count from the feed and the timetable, with no matching step. "
                    f"{ui.badge('experimental')} depends on matching a bus to a scheduled trip, which cannot be checked on this data.",
                    unsafe_allow_html=True)
        st.dataframe(pd.DataFrame([
            ("Live vs scheduled trips", ui.HELP["ratio"]),
            ("Missing trip leads", ui.HELP["leads"]),
            ("Clumped buses", ui.HELP["clumped"]),
            ("On time (experimental)", ui.HELP["on_time"]),
            ("Gap between buses", ui.HELP["gap"]),
        ], columns=["Term", "Meaning"]), hide_index=True, width="stretch")

    with st.expander("Feed health"):
        q = s.get("quality", {})
        h = ui.table("feed_health")
        c = st.columns(4)
        for col, (k, v) in zip(c, [("Polls", q.get("polls")), ("Degraded polls dropped", q.get("degraded_polls_excluded")),
                                   ("Vehicles seen", q.get("vehicles")), ("Unwatched stretches", s.get("unobserved_windows"))],
                               strict=True):
            col.metric(k, f"{v:,}" if isinstance(v, int) else "-")
        if h.empty:
            ui.empty_state("feed health")
        else:
            h = h.assign(time=ui.local(h["bucket"])).set_index("time")
            st.markdown("**Vehicles reporting per 5 minutes**")
            st.line_chart(h[["vehicles", "active_vehicles"]].rename(columns={"vehicles": "Reporting", "active_vehicles": "Active"}),
                          color=[ui.palette()["accent"], ui.palette()["grey"]])
            st.markdown("**Vehicles gone silent**")
            st.line_chart(h[["silent_vehicles"]].rename(columns={"silent_vehicles": "Silent"}), color=[ui.palette()["warm"]])

    with st.expander("Known limits"):
        st.markdown(known_limits())

    with st.expander("Replay map"):
        replay_map()

    with st.expander("Cleaning counts"):
        st.json({k: v for k, v in s.get("quality", {}).items() if k != "degraded_poll_ts"})

    with st.expander("Full results (RESULTS.md)"):
        if ui.RESULTS_MD.exists():
            st.markdown(ui.RESULTS_MD.read_text(encoding="utf-8"))
        else:
            ui.empty_state("results file")


def replay_map() -> None:
    path = ui.settings().silver_dir / "snapped_positions.parquet"
    if not path.exists():
        ui.empty_state("map data")
        return
    if not st.toggle("Load the map", help="Reads every snapped position, which can take a few seconds."):
        return
    pos = pd.read_parquet(path)
    lo, hi = int(pos["ts"].min()), int(pos["ts"].max())
    t = st.slider("Time", min_value=lo, max_value=hi, value=lo + (hi - lo) // 2, step=30, format="")
    st.caption(ui.local(pd.Series([t])).iloc[0].strftime("%d %b %Y %H:%M:%S %Z"))
    near = pos[(pos["ts"] <= t) & (pos["ts"] > t - 60)].sort_values("ts").groupby("vehicle_id").tail(1)
    events = ui.table("bunching_events")
    clumped = set()
    if not events.empty:
        live = events[(events["obs_ts"] <= t) & (events["obs_ts"] > t - 300)]
        clumped = set(live["vehicle_id"]) | set(live["leader_vehicle_id"])
    near = near.assign(color=[[217, 119, 6] if v in clumped else [29, 78, 216] for v in near["vehicle_id"]])
    layer = pdk.Layer("ScatterplotLayer", near, get_position="[lon, lat]", get_fill_color="color", get_radius=90, pickable=True)
    view = pdk.ViewState(latitude=float(pos["lat"].mean()), longitude=float(pos["lon"].mean()), zoom=11.5)
    st.pydeck_chart(pdk.Deck(layers=[layer], initial_view_state=view, tooltip={"text": "{vehicle_id}\nroute {route_id}"}))
    st.caption("Only buses that matched a route shape are drawn. Orange = in a clumped-buses incident in the last 5 minutes.")
