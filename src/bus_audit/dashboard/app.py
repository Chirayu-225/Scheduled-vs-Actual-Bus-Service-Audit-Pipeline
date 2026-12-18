"""Streamlit dashboard. Run: streamlit run src/bus_audit/dashboard/app.py"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import pydeck as pdk
import streamlit as st

from bus_audit.analytics.metrics import load_gold
from bus_audit.config import get_settings

settings = get_settings()
TZ = ZoneInfo(settings.timezone)
RESULTS_MD = Path(__file__).resolve().parents[3] / "RESULTS.md"
st.set_page_config(page_title="Bus Schedule vs Reality Audit", layout="wide")



def local(ts) -> pd.Series:
    return pd.to_datetime(ts, unit="s", utc=True).dt.tz_convert(TZ)


@st.cache_data
def gold(name: str) -> pd.DataFrame:
    return load_gold(settings, name)


@st.cache_data
def route_names() -> dict:
    """route_id -> short name, from the static feed (empty if the feed is not there)."""
    try:
        with zipfile.ZipFile(settings.static_gtfs) as z, z.open("routes.txt") as f:
            r = pd.read_csv(f, dtype=str, usecols=["route_id", "route_short_name"])
        return dict(zip(r["route_id"], r["route_short_name"].fillna(""), strict=True))
    except (OSError, KeyError, ValueError):
        return {}


def route_picker(routes: list, key: str, first=None):
    """Pick a route; `first` (the most informative one) is listed first and chosen by default."""
    names = route_names()
    routes = ([first] if first in routes else []) + [r for r in routes if r != first]
    return st.selectbox("Route", routes, key=key, format_func=lambda r: f"{names.get(r, '') or r}  (route_id {r})")


def hhmm(sec: float) -> str:
    return f"{int(sec // 60)} min {int(sec % 60):02d} s"


summary_path = settings.gold_dir / "summary.json"
if not summary_path.exists():
    st.error("No results yet. Run `bus-audit simulate && bus-audit replay && bus-audit run` first.")
    st.stop()
summary = json.loads(summary_path.read_text())

PAGES = ["Overview", "Supply by route and hour", "Feed health", "Ghost candidates", "Before and after timetable",
         "Bunching (experimental)", "Replay map", "Methods and limits"]
wanted = st.query_params.get("page", PAGES[0])  # a page can be opened directly: ?page=Feed%20health
page = st.sidebar.radio("Page", PAGES, index=PAGES.index(wanted) if wanted in PAGES else 0)
st.sidebar.caption("Trip-level numbers are labelled **high-confidence** (matched to a trip and checked) or **experimental**.")

st.title("Bus Schedule vs Reality Audit")

if page == "Overview":
    ratio = summary.get("live_per_scheduled")
    st.subheader("Supply: scheduled trips against trips that actually appeared")
    a, b, c = st.columns(3)
    a.metric("Live trip starts per scheduled start", f"{ratio:.2f}" if ratio is not None else "-")
    b.metric("Scheduled trip starts", f"{summary.get('scheduled_starts', 0):,}")
    c.metric("Live trip starts", f"{summary.get('live_starts', 0):,}")
    st.caption("Matching-free: it counts trip starts on audited routes inside the recorded range and matches nothing. "
               "A ratio above 1 means the feed issues more trip_ids than the timetable has trips, so live counts alone "
               "cannot say a timetable is met.")

    st.subheader("Trip-level results")
    m = summary.get("runs_by_confidence", {})
    total = max(sum(m.values()), 1) if m else max(summary.get("runs", 1), 1)
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("On-time (high-confidence)", f"{summary['on_time_pct']}%" if summary.get("on_time_pct") is not None else "-",
              help=f"Only {summary.get('runs_high_confidence', 0):,} of {summary['runs']:,} runs qualify.")
    c2.metric("Ghost leads (experimental)", f"{summary['ghost_trips']:,}",
              help="Scheduled trips with no live trip start nearby. A lead to check, not a cancelled trip.")
    c3.metric("Bunching (experimental)", f"{summary['bunching_incidents']:,}")
    c4.metric("Trips re-timed (experimental)", f"{summary.get('trips_retimed', 0):,}")
    if m:
        st.caption("Runs by match confidence: " + ", ".join(f"{k} {v:,} ({100 * v / total:.0f}%)" for k, v in m.items()))
    cov = summary.get("coverage_by_agency")
    if cov:
        st.markdown("**Coverage inside the recorded range** (uncovered trips are *no coverage*, not ghosts)")
        st.dataframe(pd.DataFrame(cov)[["agency_id", "trips_in_window", "covered_trips", "uncovered_trips"]],
                     width="stretch", hide_index=True)
    if summary.get("headline"):
        st.info(f"Illustration, not a finding: {summary['headline']['text']} It rests on very few trips.")

elif page == "Supply by route and hour":
    sup = gold("supply_vs_schedule")
    if sup.empty:
        st.info("No supply table in this run.")
    else:
        st.write("Scheduled trip starts against distinct live trip_id starts, per audited route and local hour. Nothing is matched.")
        busiest = sup.groupby("route_id")["scheduled_starts"].sum().idxmax()
        r = route_picker(sorted(sup["route_id"].unique()), "supply_route", busiest)
        d = sup[sup["route_id"] == r].set_index("hour")[["scheduled_starts", "live_starts"]]
        st.bar_chart(d)
        d = d.assign(live_per_scheduled=(d["live_starts"] / d["scheduled_starts"].replace(0, float("nan"))).round(2))
        st.dataframe(d, width="stretch")
        tot = sup.groupby("route_id")[["scheduled_starts", "live_starts"]].sum()
        tot["live_per_scheduled"] = (tot["live_starts"] / tot["scheduled_starts"].replace(0, float("nan"))).round(2)
        st.markdown("**All audited routes** (sorted by the largest gap; routes with 6+ scheduled starts)")
        big = tot[tot["scheduled_starts"] >= 6].sort_values("live_per_scheduled")
        lo_col, hi_col = st.columns(2)
        lo_col.markdown("Live far below schedule")
        lo_col.dataframe(big.head(10), width="stretch")
        hi_col.markdown("Live far above schedule")
        hi_col.dataframe(big.tail(10).iloc[::-1], width="stretch")

elif page == "Feed health":
    q = summary.get("quality", {})
    a, b, c, d = st.columns(4)
    a.metric("Polls used", f"{q.get('polls', '-')}")
    b.metric("Degraded polls excluded", f"{q.get('degraded_polls_excluded', 0)}")
    c.metric("Vehicles seen", f"{q.get('vehicles', '-')}")
    d.metric("Unwatched stretches", f"{summary.get('unobserved_windows', 0)}")
    h = gold("feed_health")
    if not h.empty:
        h = h.assign(time=local(h["bucket"])).set_index("time")
        st.markdown("**Vehicles reporting per 5-minute bucket**")
        st.line_chart(h[["vehicles", "active_vehicles"]])
        st.markdown("**Vehicles gone silent**")
        st.line_chart(h[["silent_vehicles"]])
        st.markdown("**Feed lag (seconds)**")
        st.line_chart(h[["median_lag_s", "p95_lag_s"]])
    with st.expander("Cleaning counts"):
        st.json({k: v for k, v in q.items() if k != "degraded_poll_ts"})

elif page == "Ghost candidates":
    g = gold("ghost_trips")
    st.write("**Leads, not cancelled trips.** Each is a scheduled trip on an audited route with no live trip start nearby. "
             "The feed may not carry every bus, and a start_time can be late or stale.")
    if "ghosts_with_vehicle_on_route_30min" in summary and summary.get("ghost_trips"):
        share = 100 * summary["ghosts_with_vehicle_on_route_30min"] / summary["ghost_trips"]
        st.caption(f"{share:.0f}% of these leads sit on a route where some vehicle was seen within 30 minutes of the slot.")
    if g.empty:
        st.info("No ghost leads found.")
    else:
        conf = st.multiselect("Confidence", ["high", "medium"], default=["high", "medium"])
        names = route_names()
        g = g[g["confidence"].isin(conf)].assign(
            route=lambda x: x["route_id"].map(lambda r: names.get(r, "") or r),
            scheduled_start=lambda x: local(x["sched_start_ts"]).dt.strftime("%H:%M"),
            headway_min=lambda x: (x["headway_s"] / 60).round(0),
            nearest_live_start_min=lambda x: (x["nearest_live_run_s"] / 60).round(0))
        st.dataframe(g[["route", "trip_id", "scheduled_start", "headway_min", "nearest_live_start_min", "confidence"]],
                     width="stretch", hide_index=True)
        st.caption("high = headway of 30 min or less; medium = longer headway, so a wider window. "
                   "Experimental.")

elif page == "Before and after timetable":
    td = gold("trip_drift")
    changes_path = settings.output_dir / "timetable_changes.csv"
    if td.empty or not changes_path.exists():
        st.info("No drift table or corrected timetable in this run.")
    else:
        st.write("Published running time against observed running time, and the running time in the corrected GTFS, "
                 "by hour of day, for one route. Built from high-confidence and medium matches that cover the whole pattern. Experimental.")
        best = td.groupby("route_id")["trips"].sum().idxmax()
        r = route_picker(sorted(td["route_id"].unique()), "ba_route", best)
        d = td[td["route_id"] == r]
        shape = st.selectbox("Pattern", sorted(d["shape_id"].unique()))
        d = d[d["shape_id"] == shape].set_index("hour").sort_index()
        ch = pd.read_csv(changes_path)
        ch = ch[ch["shape_id"] == shape].assign(hour=lambda x: x["trip_id"].str.extract(r"_(\d{2})_\d{2}$")[0].astype(float))
        corr = ch.groupby("hour")["change_s"].median()
        out = pd.DataFrame({
            "published (min)": d["sched_median_s"] / 60,
            "observed (min)": d["obs_median_s"] / 60,
        })
        out["corrected (min)"] = (d["sched_median_s"] + corr.reindex(d.index).fillna(0)) / 60
        out["trips observed"] = d["trips"]
        out["gap, observed - published (min)"] = out["observed (min)"] - out["published (min)"]
        out = out.round(1)
        st.line_chart(out[["published (min)", "observed (min)", "corrected (min)"]])
        st.dataframe(out, width="stretch")
        worst = out["gap, observed - published (min)"].abs().idxmax()
        row = out.loc[worst]
        st.info(f"On this pattern the published running time is off by {row['gap, observed - published (min)']:+.1f} min "
                f"at {int(worst):02d}:00 (observed on {int(row['trips observed'])} trip(s)). "
                "One or two trips are an anecdote; read the 'trips observed' column.")

elif page == "Bunching (experimental)":
    inc = gold("bunching_incidents")
    if not inc.empty:
        inc = inc.assign(start=local(inc["start_ts"]).dt.strftime("%H:%M"))
        st.dataframe(inc[["route_id", "start", "leader_trip_id", "trip_id", "stops", "min_headway_s"]],
                     width="stretch", hide_index=True)
        st.caption("Interior stops only, scheduled headway of 8 min or more, gaps under 60 s ignored, distinct vehicles only.")
    else:
        st.info("No bunching found.")

elif page == "Replay map":
    snapped_path = settings.silver_dir / "snapped_positions.parquet"
    if snapped_path.exists():
        pos = pd.read_parquet(snapped_path)
        lo, hi = int(pos["ts"].min()), int(pos["ts"].max())
        t = st.slider("Time", min_value=lo, max_value=hi, value=lo + (hi - lo) // 2, step=30,
                      format="", help="Move the slider to replay the bus positions")
        st.caption(local(pd.Series([t])).iloc[0].strftime("%Y-%m-%d %H:%M:%S %Z"))
        near = pos[(pos["ts"] <= t) & (pos["ts"] > t - 60)].sort_values("ts").groupby("vehicle_id").tail(1)
        events = gold("bunching_events")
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
        st.caption("Only buses that snapped to a route are drawn. Red = bus in a bunching incident during the last 5 minutes.")
    else:
        st.info("No snapped positions in this run.")

else:
    if RESULTS_MD.exists():
        st.markdown(RESULTS_MD.read_text(encoding="utf-8"))
    else:
        st.info("RESULTS.md is not next to the installed package. See the repository.")
