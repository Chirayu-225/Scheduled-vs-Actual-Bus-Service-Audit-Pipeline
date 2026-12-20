"""Streamlit dashboard. Run: streamlit run src/bus_audit/dashboard/app.py

Five pages (Overview, Routes, Map, Issues, Data and Methods). A page can be opened directly: ?page=Routes
(the names of the earlier pages, such as "Ghost candidates", still work).
"""

from __future__ import annotations

import streamlit as st

from bus_audit.dashboard import ui
from bus_audit.dashboard.views import issues, methods, overview, routes
from bus_audit.dashboard.views import map as map_view

st.set_page_config(page_title="Scheduled vs Actual Bus Service Audit Pipeline", page_icon=":material/directions_bus:", layout="wide",
                   initial_sidebar_state="auto")
ui.inject_css()

PAGES = {"overview": "Overview", "routes": "Routes", "map": "Map", "issues": "Issues", "data and methods": "Data and Methods"}
ALIASES = {
    "methods": "Data and Methods", "methods and limits": "Data and Methods", "feed health": "Data and Methods",
    "replay map": "Map", "supply by route and hour": "Routes", "before and after timetable": "Routes",
    "ghost candidates": "Issues", "bunching (experimental)": "Issues", "bunching": "Issues",
}
wanted = str(st.query_params.get("page", "Overview")).strip().lower()
start = PAGES.get(wanted) or ALIASES.get(wanted) or "Overview"

summary = ui.load_summary()
if summary is None:
    ui.no_results_state()
    st.stop()

ui.brand()
nav = st.navigation([
    st.Page(overview.render, title="Overview", icon=":material/dashboard:", url_path="overview", default=start == "Overview"),
    st.Page(routes.render, title="Routes", icon=":material/route:", url_path="routes", default=start == "Routes"),
    st.Page(map_view.render, title="Map", icon=":material/map:", url_path="map", default=start == "Map"),
    st.Page(issues.render, title="Issues", icon=":material/flag:", url_path="issues", default=start == "Issues"),
    st.Page(methods.render, title="Data and Methods", icon=":material/menu_book:", url_path="methods",
            default=start == "Data and Methods"),
], position="sidebar")
st.sidebar.markdown('<div class="bus bus-source">Source: Delhi Transport Stack</div>', unsafe_allow_html=True)
ui.status_strip(summary)
nav.run()
