"""Streamlit dashboard. Run: streamlit run src/bus_audit/dashboard/app.py"""

from __future__ import annotations

import json
from zoneinfo import ZoneInfo

import pandas as pd
import pydeck as pdk
import streamlit as st

from bus_audit.analytics.metrics import load_gold
from bus_audit.config import get_settings

settings = get_settings()
TZ = ZoneInfo(settings.timezone)
st.set_page_config(page_title="Bus Schedule vs Reality Audit", layout="wide")


def local(ts) -> pd.Series:
    return pd.to_datetime(ts, unit="s", utc=True).dt.tz_convert(TZ)


summary_path = settings.gold_dir / "summary.json"
if not summary_path.exists():
    st.error("No results yet. Run `bus-audit simulate && bus-audit replay && bus-audit run` first.")
    st.stop()
summary = json.loads(summary_path.read_text())

st.title("Bus Schedule vs Reality Audit")
if summary.get("headline"):
    st.subheader(summary["headline"]["text"])

c1, c2, c3, c4, c5 = st.columns(5)
c1.metric("On-time arrivals (high-confidence runs)", f"{summary['on_time_pct']}%")
c2.metric("Ghost trips (experimental)", summary["ghost_trips"])
c3.metric("Bunching incidents (experimental)", summary["bunching_incidents"])
c4.metric("Runs matched", f"{summary['runs_matched']}/{summary['runs']}")
c5.metric("Trips re-timed", summary.get("trips_retimed", "-"))

tab_map, tab_route, tab_ghost, tab_bunch, tab_health = st.tabs(
    ["Live replay map", "Route scorecard", "Ghost trips", "Bunching", "Feed health"]
)

with tab_map:
    snapped_path = settings.silver_dir / "snapped_positions.parquet"
    if snapped_path.exists():
        pos = pd.read_parquet(snapped_path)
        lo, hi = int(pos["ts"].min()), int(pos["ts"].max())
        t = st.slider("Time", min_value=lo, max_value=hi, value=lo + (hi - lo) // 2, step=30,
                      format="", help="Move the slider to replay the bus positions")
        st.caption(local(pd.Series([t])).iloc[0].strftime("%Y-%m-%d %H:%M:%S %Z"))
        near = pos[(pos["ts"] <= t) & (pos["ts"] > t - 60)].sort_values("ts").groupby("vehicle_id").tail(1)
        events = load_gold(settings, "bunching_events")
        bunched = set()
        if not events.empty:
            live = events[(events["obs_ts"] <= t) & (events["obs_ts"] > t - 300)]
            bunched = set(live["vehicle_id"]) | set(live["leader_vehicle_id"])
        near = near.assign(color=[[220, 40, 40] if v in bunched else [30, 110, 220] for v in near["vehicle_id"]])
        layer = pdk.Layer("ScatterplotLayer", near, get_position="[lon, lat]", get_fill_color="color",
                          get_radius=90, pickable=True)
        view = pdk.ViewState(latitude=float(pos["lat"].mean()), longitude=float(pos["lon"].mean()), zoom=11.5)
        st.pydeck_chart(pdk.Deck(layers=[layer], initial_view_state=view,
                                 tooltip={"text": "{vehicle_id}\nroute {route_id}\ntrip {trip_id}"}))
        st.caption("Red = bus in a bunching incident during the last 5 minutes.")

with tab_route:
    card = load_gold(settings, "route_scorecard")
    st.dataframe(card, width="stretch")
    drift = load_gold(settings, "trip_drift")
    if not drift.empty:
        drift = drift.assign(drift_min=(drift["drift_median_s"] / 60).round(1))
        st.markdown("**Median end-to-end drift (minutes) by hour.** Positive = buses take longer than the timetable.")
        st.dataframe(drift.pivot_table(index="shape_id", columns="hour", values="drift_min"), width="stretch")
    ontime = load_gold(settings, "on_time_route_hour")
    if not ontime.empty:
        st.markdown("**On-time % by hour**")
        st.line_chart(ontime.pivot_table(index="hour", columns="route_id", values="on_time_pct"))

with tab_ghost:
    g = load_gold(settings, "ghost_trips")
    if not g.empty:
        g = g.assign(scheduled_start=local(g["sched_start_ts"]).dt.strftime("%H:%M"))
        st.dataframe(g[["route_id", "trip_id", "scheduled_start", "confidence"]], width="stretch")
    else:
        st.info("No ghost trips found.")

with tab_bunch:
    inc = load_gold(settings, "bunching_incidents")
    if not inc.empty:
        inc = inc.assign(start=local(inc["start_ts"]).dt.strftime("%H:%M"))
        st.dataframe(inc[["route_id", "start", "leader_trip_id", "trip_id", "stops", "min_headway_s"]],
                     width="stretch")
    else:
        st.info("No bunching found.")

with tab_health:
    h = load_gold(settings, "feed_health")
    if not h.empty:
        h = h.assign(time=local(h["bucket"])).set_index("time")
        st.line_chart(h[["vehicles", "silent_vehicles"]])
        st.line_chart(h[["median_lag_s", "p95_lag_s"]])
    st.json(summary.get("quality", {}))
