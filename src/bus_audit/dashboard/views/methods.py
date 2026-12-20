"""Data and Methods: everything behind the numbers, inside expanders."""

from __future__ import annotations

import re

import pandas as pd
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

    with st.expander("Cleaning counts"):
        st.json({k: v for k, v in s.get("quality", {}).items() if k != "degraded_poll_ts"})

    with st.expander("Full results (RESULTS.md)"):
        if ui.RESULTS_MD.exists():
            st.markdown(ui.RESULTS_MD.read_text(encoding="utf-8"))
        else:
            ui.empty_state("results file")
