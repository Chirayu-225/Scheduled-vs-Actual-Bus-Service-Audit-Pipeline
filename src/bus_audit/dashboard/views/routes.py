"""Routes: pick one route, then compare it with its timetable (Supply) or its running times (Timetable)."""

from __future__ import annotations

import altair as alt
import numpy as np
import pandas as pd
import streamlit as st

from bus_audit.dashboard import ui

MIN_TRIPS = 3  # a timetable point or sentence needs at least this many observed trips
MIN_SCHEDULED = 20  # the default route needs at least this many scheduled trips


def hh(h) -> str:
    return f"{int(h):02d}:00"


def default_route(sup: pd.DataFrame, drift: pd.DataFrame | None = None) -> tuple:
    """Pick the default route. Returns (route_id, rule), rule being "full", "supply" or "fallback".

    full: at least 20 scheduled trips and an hour with 3+ observed trips (both tabs show a chart);
    supply: at least 20 scheduled trips only; fallback: the route with the most live trips.
    Within a rule the live/scheduled ratio closest to the overall ratio wins.
    """
    overall = sup["live_starts"].sum() / max(sup["scheduled_starts"].sum(), 1)
    g = sup.groupby("route_id")[["scheduled_starts", "live_starts"]].sum()
    big = g[g["scheduled_starts"] >= MIN_SCHEDULED]
    if drift is not None and len(drift):
        seen = drift[drift["trips"] >= MIN_TRIPS]["route_id"].unique()
        both = big[big.index.isin(seen)]
        if len(both):
            return ((both["live_starts"] / both["scheduled_starts"]) - overall).abs().idxmin(), "full"
    if len(big):
        return ((big["live_starts"] / big["scheduled_starts"]) - overall).abs().idxmin(), "supply"
    return g["live_starts"].idxmax(), "fallback"


@ui.safe
def render() -> None:
    sup = ui.table("supply_vs_schedule")
    ui.page_title("Routes")
    if sup.empty:
        ui.empty_state("route data")
        return
    td = ui.table("trip_drift")
    routes = sorted(sup["route_id"].unique())
    first, rule = default_route(sup, td)
    routes = [first] + [r for r in routes if r != first]
    route = st.selectbox("Route", routes, format_func=lambda r: f"{ui.route_label(r)}  (id {r})")
    if route == first:
        st.caption({
            "full": f"Showing a route with at least {MIN_SCHEDULED} scheduled trips and an hour with {MIN_TRIPS}+ observed trips "
                    "(so both tabs have a chart), whose live-to-scheduled ratio is closest to the overall ratio. Pick another to compare.",
            "supply": f"Showing a route with at least {MIN_SCHEDULED} scheduled trips whose live-to-scheduled ratio is closest to the "
                      "overall ratio. No such route has timetable data, so the Timetable tab may be empty.",
            "fallback": "No route has enough scheduled trips for a typical pick, so this is the route with the most live trips.",
        }[rule])
    tab_supply, tab_time = st.tabs(["Supply", "Timetable"])
    with tab_supply:
        supply_tab(sup[sup["route_id"] == route])
    with tab_time:
        timetable_tab(td[td["route_id"] == route] if not td.empty else td)


def supply_tab(d: pd.DataFrame) -> None:
    sched, live = int(d["scheduled_starts"].sum()), int(d["live_starts"].sum())
    ratio = live / sched if sched else float("nan")
    ui.kpi_row([
        dict(label="Scheduled trips", value=ui.fmt_count(sched), caption="starting in the recorded period", kind="high"),
        dict(label="Live trips", value=ui.fmt_count(live), caption="distinct trips that started in the feed", kind="high"),
        dict(label="Live vs scheduled", value=ui.fmt_ratio(ratio), caption="live trips per scheduled trip",
             help=ui.HELP["ratio"], kind="high"),
    ])
    p = ui.palette()
    long = d.melt(id_vars="hour", value_vars=["scheduled_starts", "live_starts"], var_name="series", value_name="trips")
    long["label"] = long["hour"].map(hh)
    long["series"] = long["series"].map({"scheduled_starts": "Scheduled", "live_starts": "Live"})
    c = alt.Chart(long).mark_bar().encode(
        x=alt.X("label:O", title="Hour of day", axis=alt.Axis(labelAngle=0)), xOffset="series:N", y=alt.Y("trips:Q", title="Trips starting"),
        color=alt.Color("series:N", scale=alt.Scale(domain=["Scheduled", "Live"], range=[p["grey"], p["accent"]])),
        tooltip=["label:O", "series:N", "trips:Q"])
    ui.chart(c)
    if np.isfinite(ratio):
        verb = "more" if ratio >= 1 else "fewer"
        ui.takeaway(f"On this route {live} trips started against {sched} scheduled, {abs(ratio - 1) * 100:.0f}% {verb} than the timetable.",
                    "high")
    with st.expander("Table by hour"):
        t = d.assign(**{"Live vs scheduled": (d["live_starts"] / d["scheduled_starts"].replace(0, np.nan)).round(2)})
        st.dataframe(t.assign(hour=t["hour"].map(hh)).rename(columns={"hour": "Hour", "scheduled_starts": "Scheduled", "live_starts": "Live"})
                     [["Hour", "Scheduled", "Live", "Live vs scheduled"]], hide_index=True, width="stretch")


def timetable_tab(d: pd.DataFrame) -> None:
    changes_path = ui.settings().output_dir / "timetable_changes.csv"
    if d.empty or not changes_path.exists():
        ui.empty_state("running times for this route")
        st.caption("A route appears here once whole trips of it were observed from start to end.")
        return
    shapes = sorted(d["shape_id"].unique())
    shape = shapes[0] if len(shapes) == 1 else st.selectbox("Direction or pattern", shapes)
    d = d[d["shape_id"] == shape].set_index("hour").sort_index()
    ch = pd.read_csv(changes_path)
    ch = ch[ch["shape_id"] == shape].assign(hour=lambda x: x["trip_id"].str.extract(r"_(\d{2})_\d{2}$")[0].astype(float))
    corr = ch.groupby("hour")["change_s"].median()
    out = pd.DataFrame({"Published": d["sched_median_s"] / 60, "Observed": d["obs_median_s"] / 60})
    out["Corrected"] = (d["sched_median_s"] + corr.reindex(d.index).fillna(0)) / 60
    out["Trips seen"] = d["trips"]
    w = out["Trips seen"].clip(lower=1)
    pub, obs = np.average(out["Published"], weights=w), np.average(out["Observed"], weights=w)
    ui.kpi_row([
        dict(label="Published time", value=ui.fmt_min(pub), caption="end to end, as scheduled", help=ui.HELP["timetable"],
             kind="experimental"),
        dict(label="Observed time", value=ui.fmt_min(obs), caption=f"from {int(out['Trips seen'].sum())} trips",
             kind="experimental"),
        dict(label="Difference", value=ui.fmt_signed_min(obs - pub), caption="observed minus published", kind="experimental"),
    ])
    p = ui.palette()
    shown = out[out["Trips seen"] >= MIN_TRIPS]  # points backed by fewer trips are hidden
    long = shown.reset_index().melt(id_vars="hour", value_vars=["Published", "Observed", "Corrected"], var_name="Series", value_name="min")
    long["label"] = long["hour"].map(hh)
    c = alt.Chart(long).mark_line(point=True, strokeWidth=2).encode(
        x=alt.X("label:O", title="Hour of day", axis=alt.Axis(labelAngle=0)), y=alt.Y("min:Q", title="Running time (min)", scale=alt.Scale(zero=True)),
        color=alt.Color("Series:N", scale=alt.Scale(domain=["Published", "Observed", "Corrected"],
                                                    range=[p["grey"], p["accent"], p["warm"]])),
        strokeDash=alt.StrokeDash("Series:N", scale=alt.Scale(domain=["Published", "Observed", "Corrected"],
                                                              range=[[1, 0], [1, 0], [6, 3]]), legend=None),
        tooltip=["label:O", "Series:N", alt.Tooltip("min:Q", format=".1f")])
    last = long[long["hour"] == long["hour"].max()] if len(long) else long
    span = max(float(long["min"].max()), 1.0) if len(long) else 1.0  # nudge label heights so close lines stay readable
    last = last.assign(ypos=last["min"] + last["Series"].map({"Observed": 0.03, "Corrected": -0.03, "Published": 0.0}) * span)
    labels = alt.Chart(last).mark_text(align="left", dx=8, font="Inter", fontSize=12, fontWeight=600).encode(
        x=alt.X("label:O"), y="ypos:Q", text="Series:N",
        color=alt.Color("Series:N", scale=alt.Scale(domain=["Published", "Observed", "Corrected"],
                                                    range=[p["grey"], p["accent"], p["warm"]]), legend=None))
    if shown.empty:
        st.info(f"Not enough trips to say: no hour has {MIN_TRIPS} or more observed trips on this pattern.")
    else:
        ui.chart(c + labels)
    gap = (out["Observed"] - out["Published"])
    ok = gap[out["Trips seen"] >= MIN_TRIPS]
    if ok.empty:
        ui.takeaway("Not enough trips to say.", "experimental")
    else:
        worst = ok.abs().idxmax()
        ui.takeaway(f"At {hh(worst)} buses took {abs(gap[worst]):.1f} min {'longer' if gap[worst] >= 0 else 'less'} than published "
                    f"(seen on {int(out.loc[worst, 'Trips seen'])} trips).", "experimental")
    if len(shown) < len(out):
        st.caption(f"Hours with fewer than {MIN_TRIPS} observed trips are left out of the chart and the sentence.")
    with st.expander("Table by hour"):
        t = out.assign(Difference=gap).round(1).reset_index().rename(columns={"hour": "Hour"})
        t["Hour"] = t["Hour"].map(hh)
        st.dataframe(t, hide_index=True, width="stretch")
