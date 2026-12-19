"""Shared pieces of the dashboard: data access, number formats, CSS, cards, badges, states and the chart style.

Three layers on every page: the answer (one sentence and a few KPI cards), a place to explore (one filter, one chart),
and the evidence (tables, methods and raw detail inside expanders).
"""

from __future__ import annotations

import html
import json
import zipfile
from functools import wraps
from pathlib import Path
from zoneinfo import ZoneInfo

import altair as alt
import pandas as pd
import streamlit as st

from bus_audit.analytics.metrics import load_gold
from bus_audit.config import get_settings

ROOT = Path(__file__).resolve().parents[3]
RESULTS_MD = ROOT / "RESULTS.md"
DEMO_COMMAND = r"powershell -ExecutionPolicy Bypass -File scripts\demo.ps1"

# Plain words for the technical ones, each with a one-line tooltip.
HELP = {
    "ratio": "Trips that started in the live feed for every trip the timetable schedules. Counted directly, nothing is matched.",
    "coverage": "Share of scheduled trips on routes where the feed showed at least 3 live trips. Other routes are not audited.",
    "quality": "Share of polls of the live feed that were complete. Polls with far fewer buses than their neighbours are dropped.",
    "leads": "Scheduled trips with no live trip starting nearby. A lead to check, not a cancelled trip.",
    "clumped": "Buses on the same route arriving much closer together than the timetable intends.",
    "gap": "The time between one bus and the next on the same route, as scheduled.",
    "on_time": "Arrivals from 1 minute early to 5 minutes late, for the few runs matched to a trip with high confidence.",
    "timetable": "Observed running time of a whole trip against the published one. Built from matched runs.",
}
BADGE_HELP = {
    "high": "Direct count: counted from the feed and the timetable, with no matching step.",
    "lead": "Experimental: a lead to check. It uses no matching, but the feed does not carry every bus.",
    "experimental": "Matched (experimental): depends on matching a bus to a scheduled trip, which cannot be checked on this data.",
}


# ------------------------------------------------------------------ data
def settings():
    return get_settings()


def tz() -> ZoneInfo:
    return ZoneInfo(settings().timezone)


def local(ts) -> pd.Series:
    return pd.to_datetime(ts, unit="s", utc=True).dt.tz_convert(tz())


def load_summary() -> dict | None:
    path = settings().gold_dir / "summary.json"
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


@st.cache_data(show_spinner="Loading results...")
def gold(name: str, _stamp: float = 0.0) -> pd.DataFrame:
    """A gold table. _stamp (the summary's modified time) refreshes the cache when the pipeline is re-run."""
    try:
        return load_gold(settings(), name)
    except (OSError, ValueError, KeyError):
        return pd.DataFrame()


def table(name: str) -> pd.DataFrame:
    path = settings().gold_dir / "summary.json"
    return gold(name, path.stat().st_mtime if path.exists() else 0.0)


@st.cache_data
def route_names() -> dict:
    try:
        with zipfile.ZipFile(settings().static_gtfs) as z, z.open("routes.txt") as f:
            r = pd.read_csv(f, dtype=str, usecols=["route_id", "route_short_name"])
        return dict(zip(r["route_id"], r["route_short_name"].fillna(""), strict=True))
    except (OSError, KeyError, ValueError):
        return {}


def route_label(route_id: str) -> str:
    return route_names().get(route_id) or str(route_id)


# ------------------------------------------------------------------ number formats
def fmt_ratio(x) -> str:
    return "-" if x is None or pd.isna(x) else f"{x:.2f}x"


def fmt_count(x) -> str:
    if x is None or pd.isna(x):
        return "-"
    x = float(x)
    return f"{x / 1000:.1f}k" if abs(x) >= 1000 else f"{x:,.0f}"


def fmt_pct(x, digits: int = 1) -> str:
    return "-" if x is None or pd.isna(x) else f"{x:.{digits}f}%"


def fmt_min(x) -> str:
    return "-" if x is None or pd.isna(x) else f"{x:.1f} min"


def fmt_signed_min(x) -> str:
    return "-" if x is None or pd.isna(x) else f"{x:+.1f} min"


# ------------------------------------------------------------------ look
CSS = """
<style>
@import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&display=swap');
.stApp p, .stApp li, .stApp label, .stApp h1, .stApp h2, .stApp h3, .stApp h4, .stApp button,
.stApp [data-testid="stSidebar"] a, .stApp [data-baseweb="tab"], .bus, .bus * {
  font-family: 'Inter', system-ui, -apple-system, 'Segoe UI', sans-serif;
}
#MainMenu, footer, .stDeployButton, [data-testid="stToolbarActions"], [data-testid="stMainMenu"] { display: none !important; }
header[data-testid="stHeader"] { background: transparent; }
.block-container { max-width: 1120px; padding: 48px 24px 64px 24px; }
h1, h2, h3 { letter-spacing: -0.01em; }
.stApp h1 { font-size: 32px; font-weight: 700; line-height: 40px; margin: 0 0 8px 0; padding: 0; }
.stApp h3 { font-size: 18px; font-weight: 600; margin: 24px 0 8px 0; }
.bus-strip { display: flex; flex-wrap: wrap; gap: 8px 24px; padding: 8px 16px; margin: 0 0 24px 0; font-size: 13px; line-height: 20px;
  border: 1px solid @LINE@; border-radius: 8px; color: @TEXT@; opacity: .88; }
.bus-strip b { font-weight: 600; }
.bus-headline { font-size: 28px; line-height: 36px; font-weight: 600; margin: 0 0 24px 0; max-width: 880px; color: @TEXT@; }
.bus-take { font-size: 15px; line-height: 24px; margin: 16px 0 8px 0; max-width: 880px; color: @TEXT@; }
.bus-card { border: 1px solid @LINE@; border-radius: 12px; padding: 16px; height: 100%; background: transparent; }
.bus-card .lab { font-size: 13px; line-height: 20px; font-weight: 500; color: @TEXT@; opacity: .86; display: flex; gap: 8px; align-items: center; justify-content: space-between; }
.bus-card .val { font-size: 32px; line-height: 40px; font-weight: 700; margin: 8px 0; color: @TEXT@; }
.bus-card .cap { font-size: 13px; line-height: 20px; color: @TEXT@; opacity: .8; }
.bus-badge { display: inline-block; font-size: 11px; line-height: 16px; font-weight: 600; padding: 0 8px; border-radius: 999px; white-space: nowrap; letter-spacing: .02em; }
.bus-badge.high { background: @ACCENT@; color: @BG@; border: 1px solid @ACCENT@; }
.bus-badge.experimental { background: transparent; color: @TEXT@; border: 1px dashed @TEXT@; }
.bus-state { border: 1px solid @LINE@; border-radius: 12px; padding: 24px; max-width: 720px; margin: 24px 0; }
.bus-state h3 { margin-top: 0; }
[data-baseweb="tab-list"] { gap: 8px; }
.bus-source { margin-top: 24px; padding: 0 8px; font-size: 12px; opacity: .75; }
div[data-testid="stHorizontalBlock"] { margin-bottom: 16px; }
[data-testid="stExpander"] { border: 1px solid @LINE@; border-radius: 12px; }
[data-testid="stSidebar"] [data-testid="stSidebarNav"] a, [data-testid="stSidebar"] a { border-radius: 8px; }
[data-testid="stSidebar"] .bus-brand { font-weight: 700; font-size: 16px; padding: 8px 8px 16px 8px; }
@media (max-width: 640px) {
  .block-container { padding: 40px 16px 48px 16px; }
  .bus-headline { font-size: 22px; line-height: 30px; }
  .bus-card .val { font-size: 28px; line-height: 36px; }
}
</style>
"""


def inject_css() -> None:
    p = palette()
    css = (CSS.replace("@TEXT@", p["text"]).replace("@ACCENT@", p["accent"]).replace("@BG@", p["bg"])
           .replace("@LINE@", p["line"]))
    st.markdown(css, unsafe_allow_html=True)


def palette() -> dict:
    try:
        dark = st.context.theme.type == "dark"
    except Exception:  # not available outside a browser session
        dark = False
    if dark:
        return {"text": "#E6E8EE", "grid": "#2F3542", "accent": "#7AA2FF", "grey": "#A3A9B8", "warm": "#F2A65A",
                "bg": "#0E1117", "line": "#3A4150"}
    return {"text": "#1F2430", "grid": "#E5E7EB", "accent": "#1D4ED8", "grey": "#6B7280", "warm": "#B45309",
            "bg": "#FFFFFF", "line": "#D1D5DB"}


def chart(c: alt.Chart, height: int = 280) -> None:
    """One chart style everywhere: no frame, light grid, the page's text colour, Inter."""
    p = palette()
    c = (c.properties(height=height, background="transparent")
         .configure_view(stroke=None)
         .configure_axis(labelColor=p["text"], titleColor=p["text"], gridColor=p["grid"], domainColor=p["grid"],
                         tickColor=p["grid"], labelFont="Inter", titleFont="Inter", labelFontSize=12, titleFontSize=12)
         .configure_legend(labelColor=p["text"], titleColor=p["text"], labelFont="Inter", orient="top", title=None, labelFontSize=12))
    st.altair_chart(c, width="stretch", theme=None)


def brand() -> None:
    """Product name at the top of the sidebar (above the navigation)."""
    import base64
    p = palette()
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="200" height="40" viewBox="0 0 200 40" font-family="Inter,Arial,sans-serif" '
           f'font-size="15" font-weight="700" fill="{p["text"]}"><text x="0" y="16">Scheduled vs Actual</text>'
           f'<text x="0" y="34">Bus Service Audit Pipeline</text></svg>')
    uri = "data:image/svg+xml;base64," + base64.b64encode(svg.encode()).decode()
    st.logo(uri, size="large")


# ------------------------------------------------------------------ components
def badge(kind: str) -> str:
    text = {"high": "Direct count", "experimental": "Matched (experimental)", "lead": "Experimental"}[kind]
    css = "experimental" if kind == "lead" else kind
    return f'<span class="bus-badge {css}" title="{html.escape(BADGE_HELP[kind])}">{text}</span>'


def kpi(label: str, value: str, caption: str = "", help: str = "", kind: str | None = None) -> None:
    tip = f' title="{html.escape(help)}"' if help else ""
    b = badge(kind) if kind else ""
    st.markdown(
        f'<div class="bus bus-card"><div class="lab"><span{tip}>{html.escape(label)}{" &#9432;" if help else ""}</span>{b}</div>'
        f'<div class="val">{html.escape(value)}</div><div class="cap">{html.escape(caption)}</div></div>',
        unsafe_allow_html=True)


def kpi_row(cards: list[dict]) -> None:
    cols = st.columns(len(cards), gap="medium")
    for col, card in zip(cols, cards, strict=True):
        with col:
            kpi(**card)


def headline(text: str) -> None:
    st.markdown(f'<p class="bus bus-headline">{html.escape(text)}</p>', unsafe_allow_html=True)


def takeaway(text: str, kind: str | None = None) -> None:
    b = f" {badge(kind)}" if kind else ""
    st.markdown(f'<p class="bus bus-take">{html.escape(text)}{b}</p>', unsafe_allow_html=True)


def panel(title: str, body: str, code: str | None = None) -> None:
    st.markdown(f'<div class="bus bus-state"><h3>{html.escape(title)}</h3><p>{html.escape(body)}</p></div>', unsafe_allow_html=True)
    if code:
        st.code(code, language="powershell")


def empty_state(what: str) -> None:
    panel(f"No {what} to show", "This run did not produce it, or there is not enough data yet.")


def no_results_state() -> None:
    panel("No results yet", "Build the demo in one command, then reload this page. It needs no API key.")
    st.code(DEMO_COMMAND, language="powershell")
    st.caption("Then set BUS_AUDIT_DATA_DIR=data\\demo before starting the dashboard. For real data see the README.")


def recorded_window(summary: dict) -> tuple[int | None, int | None]:
    """First and last feed time of the polls that were used (falls back to the span of the arrivals)."""
    try:
        feed = pd.read_parquet(settings().silver_dir / "positions.parquet", columns=["feed_ts"])["feed_ts"]
        return int(feed.min()), int(feed.max())
    except (OSError, ValueError, KeyError):
        return summary.get("window_start_ts"), summary.get("window_end_ts")


def status_strip(summary: dict) -> None:
    q = summary.get("quality", {})
    polls, bad = q.get("polls"), q.get("degraded_polls_excluded", 0)
    start, end = recorded_window(summary)
    period = "-"
    if start and end:
        a, b = local(pd.Series([start])).iloc[0], local(pd.Series([end])).iloc[0]
        period = f"{a:%d %b %Y}, {a:%H:%M} to {b:%H:%M} {a.tzname()}"
    used = (polls - bad) if polls is not None else None
    items = [("Data period", period), ("Polls used", f"{used:,}" if used is not None else "-"),
             ("Degraded polls dropped", f"{bad:,}"), ("Vehicles seen", f"{q.get('vehicles', 0):,}")]
    inner = "".join(f"<span>{html.escape(k)} <b>{html.escape(v)}</b></span>" for k, v in items)
    st.markdown(f'<div class="bus bus-strip">{inner}</div>', unsafe_allow_html=True)


def safe(fn):
    """Run a page; on any error show a friendly panel instead of a traceback."""
    @wraps(fn)
    def run(*a, **k):
        try:
            return fn(*a, **k)
        except Exception as e:  # noqa: BLE001 - the page must never show a traceback
            st.error("This page could not be shown. The rest of the dashboard still works.", icon=":material/error:")
            with st.expander("Technical detail"):
                st.code(f"{type(e).__name__}: {str(e)[:300]}")
    return run


def page_title(title: str) -> None:
    st.markdown(f"# {title}")
