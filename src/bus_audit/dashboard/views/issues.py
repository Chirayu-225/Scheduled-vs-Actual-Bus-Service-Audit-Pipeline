"""Issues: missing trip leads and clumped buses, each a top-10 table with a show-all expander."""

from __future__ import annotations

import pandas as pd
import streamlit as st

from bus_audit.dashboard import ui

ROUTE_COL = {"Route": st.column_config.TextColumn("Route", width="large", help="Full route name; hover a cell to read it all.")}

@ui.safe
def render() -> None:
    ui.page_title("Issues")
    tab_leads, tab_clump = st.tabs(["Missing trip leads", "Clumped buses"])
    with tab_leads:
        leads_tab()
    with tab_clump:
        clumped_tab()


def leads_tab() -> None:
    s = ui.load_summary() or {}
    g = ui.table("ghost_trips")
    if len(g):
        ui.takeaway("A lead is not a cancelled trip: the feed does not carry every bus, so many of these buses may simply be missing from it.")
    ui.kpi_row([
        dict(label="Missing trip leads", value=ui.fmt_count(len(g)), caption="scheduled trips with no live trip nearby",
             help=ui.HELP["leads"], kind="experimental"),
        dict(label="On busy routes", value=ui.fmt_count(int((g["confidence"] == "high").sum()) if len(g) else 0),
             caption="on routes with a short gap between buses", help=ui.HELP["gap"], kind="experimental"),
        dict(label="Bus seen nearby", value=ui.fmt_pct(100 * s.get("ghosts_with_vehicle_on_route_30min", 0) / max(len(g), 1)),
             caption="of leads have a bus on the route within 30 min", kind="experimental"),
    ])
    if g.empty:
        ui.empty_state("missing trip leads")
        return
    t = g.assign(
        Route=g["route_id"].map(ui.route_label),
        Scheduled=ui.local(g["sched_start_ts"]).dt.strftime("%H:%M"),
        **{"Gap between buses (min)": (g["headway_s"] / 60).round(0).astype(int),
           "Nearest live trip (min)": (g["nearest_live_run_s"] / 60).round(0).astype(int)},
        _key=g["nearest_live_run_s"], _high=(g["confidence"] == "high"))
    t = t.sort_values(["_high", "_key"], ascending=[False, False])
    cols = ["Route", "Scheduled", "Gap between buses (min)", "Nearest live trip (min)"]
    # One row per route for the top 10: a route with 30 missing trips should not fill the whole table.
    top = (t.groupby("Route", sort=False).agg(**{
        "Leads": ("Scheduled", "size"), "Strongest": ("_high", "max"),
        "First scheduled": ("Scheduled", "min"), "Gap between buses (min)": ("Gap between buses (min)", "median")})
        .reset_index())
    top = top.sort_values(["Strongest", "Leads"], ascending=[False, False]).head(10)
    st.markdown("**Top 10 routes by missing trips**")
    st.caption("Strongest leads first, then by number of trips.")
    st.dataframe(top[["Route", "Leads", "First scheduled", "Gap between buses (min)"]], hide_index=True, width="stretch",
                 column_config={"Route": st.column_config.TextColumn("Route", width="large", help="Full route name; hover a cell to read it all.")})
    with st.expander(f"Show all {len(t):,} missing trips"):
        st.dataframe(t[cols], hide_index=True, width="stretch", column_config=ROUTE_COL)


def clumped_tab() -> None:
    inc = ui.table("bunching_incidents")
    ui.kpi_row([
        dict(label="Clumped bus incidents", value=ui.fmt_count(len(inc)), caption="pairs of buses too close together",
             help=ui.HELP["clumped"], kind="experimental"),
        dict(label="Routes affected", value=ui.fmt_count(inc["route_id"].nunique() if len(inc) else 0),
             caption="with at least one incident", kind="experimental"),
        dict(label="Closest pair", value=_gap(inc["min_headway_s"].min()) if len(inc) else "-",
             caption="shortest time between two buses", kind="experimental"),
    ])
    if inc.empty:
        ui.empty_state("clumped bus incidents")
        return
    ui.takeaway("Read these as places to look, not a count of events: most involve a bus whose trip match is uncertain.")
    t = inc.assign(Route=inc["route_id"].map(ui.route_label), Time=ui.local(inc["start_ts"]).dt.strftime("%H:%M"),
                   **{"Stops affected": inc["stops"], "Closest gap": inc["min_headway_s"].map(_gap)},
                   _gap=inc["min_headway_s"])
    t = t.sort_values(["Stops affected", "_gap"], ascending=[False, True])
    cols = ["Route", "Time", "Stops affected", "Closest gap"]
    st.markdown("**Top 10 incidents**")
    st.caption("Most stops affected first, then the closest gap.")
    st.dataframe(t[cols].head(10), hide_index=True, width="stretch", column_config=ROUTE_COL)
    with st.expander(f"Show all {len(t):,} incidents"):
        st.dataframe(t[cols], hide_index=True, width="stretch")


def _gap(sec) -> str:
    if sec is None or pd.isna(sec):
        return "-"
    sec = int(round(sec))
    return f"{sec // 60} min {sec % 60:02d} s"
