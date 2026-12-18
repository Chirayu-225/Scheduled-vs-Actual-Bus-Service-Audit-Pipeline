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
        ui.headline(f"The live feed starts {ui.fmt_ratio(ratio)} as many trips as the timetable schedules.")
    else:
        ui.headline(f"The live feed starts only {ratio:.0%} as many trips as the timetable schedules.")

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
        dict(label="Polls usable", value=ui.fmt_pct(usable), caption=f"{bad} of {polls} polls dropped as incomplete",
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
        w0, w1 = ui.recorded_window(s)
        first = last = None
        if w0 is not None and w1 is not None:
            t0, t1 = ui.local(pd.Series([w0, w1]))
            first = t0.hour if t0.minute or t0.second else None
            last = t1.hour if t1.minute != 59 else None
        by["Hours"] = by["hour"].map(lambda h: "Partial hour" if h in (first, last) else "Full hour")
        by["label"] = by["hour"].map(lambda h: f"{int(h):02d}:00")
        order = list(by["label"])
        bars = alt.Chart(by).mark_bar(size=36).encode(
            x=alt.X("label:O", title="Hour of day", sort=order, axis=alt.Axis(labelAngle=0)),
            y=alt.Y("ratio:Q", title="Live per scheduled (x)"),
            color=alt.Color("Hours:N", scale=alt.Scale(domain=["Full hour", "Partial hour"], range=[p["accent"], p["accent"]]), legend=None),
            opacity=alt.Opacity("Hours:N", scale=alt.Scale(domain=["Full hour", "Partial hour"], range=[1.0, 0.45]), legend=None),
            tooltip=[alt.Tooltip("label:O", title="Hour"), alt.Tooltip("ratio:Q", title="Live per scheduled", format=".2f"),
                     alt.Tooltip("live_starts:Q", title="Live"), alt.Tooltip("scheduled_starts:Q", title="Scheduled"),
                     alt.Tooltip("Hours:N", title="Coverage")])
        one = alt.Chart(pd.DataFrame({"y": [1.0]})).mark_rule(color=p["grey"], strokeDash=[4, 4]).encode(y="y:Q")
        tag = alt.Chart(pd.DataFrame({"y": [1.0], "x": [order[-1]], "t": ["1.0 = timetable"]})).mark_text(
            align="left", baseline="bottom", dy=-4, dx=44, color=p["text"], font="Inter", fontSize=12).encode(
            x=alt.X("x:O", sort=order), y="y:Q", text="t:N")
        ui.chart(bars + one + tag)
        partial = by.loc[by["Hours"] == "Partial hour", "label"].tolist()
        note = ("Lighter bars (" + " and ".join(partial) + ") are partial hours: the recording started or ended inside them. "
                if partial else "")
        st.caption(note + "The ratio falls partly because fewer buses report as the recording goes on.")
    ui.takeaway("This counts trip ids. It does not prove extra service: a bus can get a new id mid-route.")

    with st.expander("Experimental trip-level results"):
        if len(cov):
            st.markdown("**Coverage by agency** (trips on routes with no live data are *not audited*, not missing)")
            st.dataframe(cov[["agency_id", "trips_in_window", "covered_trips", "uncovered_trips"]].rename(columns={
                "agency_id": "Agency", "trips_in_window": "Scheduled trips", "covered_trips": "On audited routes",
                "uncovered_trips": "Not audited"}), hide_index=True, width="stretch")
        st.markdown("**Trip-level results**")
        runs = s.get("runs_by_confidence", {})
        rows = [
            ("Missing trip leads", f"{s.get('ghost_trips', 0):,}", "Matched (experimental)"),
            ("Clumped buses (incidents)", f"{s.get('bunching_incidents', 0):,}", "Matched (experimental)"),
            ("On time (experimental)", ui.fmt_pct(s.get("on_time_pct")), "Matched (experimental)"),
            ("Trips retimed in the corrected timetable", f"{s.get('trips_retimed', 0):,}", "Matched (experimental)"),
        ]
        st.dataframe(pd.DataFrame(rows, columns=["Measure", "Value", "Confidence"]), hide_index=True, width="stretch")
        if runs:
            total = max(sum(runs.values()), 1)
            st.caption("Runs by how well they matched a scheduled trip: "
                       + ", ".join(f"{k} {v:,} ({100 * v / total:.0f}%)" for k, v in runs.items()) + ".")
        if s.get("headline"):
            st.caption(f"Illustration only, from very few trips: {s['headline']['text']}")
