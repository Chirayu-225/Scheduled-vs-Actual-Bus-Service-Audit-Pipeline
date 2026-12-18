"""Overview: one sentence, three KPI cards, one chart, one note. Everything else is in the expander."""

from __future__ import annotations

import altair as alt
import pandas as pd
import streamlit as st

from bus_audit.dashboard import ui


@ui.safe
def render() -> None:
    s = ui.load_summary()
    if s is None:
        ui.no_results_state()
        return
    ui.page_title("Overview")
    ratio = s.get("live_per_scheduled")
    if ratio is None:
        ui.headline("The timetable and the live feed have not been compared yet.")
    elif ratio >= 1:
        ui.headline(f"The live feed shows {ui.fmt_ratio(ratio)} as many trip starts as the timetable schedules.")
    else:
        ui.headline(f"The live feed shows only {ratio:.0%} of the trip starts the timetable schedules.")

    cov = pd.DataFrame(s.get("coverage_by_agency") or [])
    q = s.get("quality", {})
    polls, bad = q.get("polls"), q.get("degraded_polls_excluded", 0)
    covered = cov["covered_trips"].sum() / cov["trips_in_window"].sum() * 100 if len(cov) and cov["trips_in_window"].sum() else None
    usable = (polls - bad) / polls * 100 if polls else None
    ui.kpi_row([
        dict(label="Live vs scheduled trips", value=ui.fmt_ratio(ratio),
             caption=f"{ui.fmt_count(s.get('live_starts'))} live, {ui.fmt_count(s.get('scheduled_starts'))} scheduled",
             help=ui.HELP["ratio"], kind="high"),
        dict(label="Feed coverage", value=ui.fmt_pct(covered), caption="of scheduled trips are on routes seen in the feed",
             help=ui.HELP["coverage"], kind="high"),
        dict(label="Data quality", value=ui.fmt_pct(usable), caption=f"{bad} of {polls} polls dropped as incomplete",
             help=ui.HELP["quality"]),
    ])

    sup = ui.table("supply_vs_schedule")
    if sup.empty:
        ui.empty_state("supply chart")
    else:
        st.markdown("### Live trips per scheduled trip, by hour")
        by = sup.groupby("hour")[["scheduled_starts", "live_starts"]].sum()
        by = by[by["scheduled_starts"] > 0].assign(ratio=lambda d: d["live_starts"] / d["scheduled_starts"]).reset_index()
        p = ui.palette()
        bars = alt.Chart(by).mark_bar(color=p["accent"], size=36).encode(
            x=alt.X("hour:O", title="Hour of day", axis=alt.Axis(labelAngle=0)), y=alt.Y("ratio:Q", title="Live per scheduled (x)"),
            tooltip=[alt.Tooltip("hour:O", title="Hour"), alt.Tooltip("ratio:Q", title="Live per scheduled", format=".2f"),
                     alt.Tooltip("live_starts:Q", title="Live"), alt.Tooltip("scheduled_starts:Q", title="Scheduled")])
        one = alt.Chart(pd.DataFrame({"y": [1.0]})).mark_rule(color=p["grey"], strokeDash=[4, 4]).encode(y="y:Q")
        ui.chart(bars + one)
    ui.takeaway("More live trip ids than scheduled trips is not extra service; the feed issues ids freely. "
                "Pick a route under Routes to compare it with its timetable.")

    with st.expander("Details and other results"):
        if len(cov):
            st.markdown("**Coverage by agency** (trips on routes with no live data are *not audited*, not missing)")
            st.dataframe(cov[["agency_id", "trips_in_window", "covered_trips", "uncovered_trips"]].rename(columns={
                "agency_id": "Agency", "trips_in_window": "Scheduled trips", "covered_trips": "On audited routes",
                "uncovered_trips": "Not audited"}), hide_index=True, width="stretch")
        st.markdown("**Trip-level results**")
        runs = s.get("runs_by_confidence", {})
        rows = [
            ("Missing trip leads", f"{s.get('ghost_trips', 0):,}", "Experimental"),
            ("Clumped buses (incidents)", f"{s.get('bunching_incidents', 0):,}", "Experimental"),
            ("On time (experimental)", ui.fmt_pct(s.get("on_time_pct")), "Experimental"),
            ("Trips retimed in the corrected timetable", f"{s.get('trips_retimed', 0):,}", "Experimental"),
        ]
        st.dataframe(pd.DataFrame(rows, columns=["Measure", "Value", "Confidence"]), hide_index=True, width="stretch")
        if runs:
            total = max(sum(runs.values()), 1)
            st.caption("Runs by how well they matched a scheduled trip: "
                       + ", ".join(f"{k} {v:,} ({100 * v / total:.0f}%)" for k, v in runs.items()) + ".")
        if s.get("headline"):
            st.caption(f"Illustration only, from very few trips: {s['headline']['text']}")
