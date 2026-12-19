"""The dashboard: every page renders on simulated and real gold, numbers match the summary, empty states are friendly."""

import json
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from bus_audit.dashboard import ui

APP = "../src/bus_audit/dashboard/app.py"
PAGES = ["Overview", "Routes", "Issues", "Data and Methods"]
LEGACY = {"Supply by route and hour": "Routes", "Before and after timetable": "Routes", "Ghost candidates": "Issues",
          "Bunching (experimental)": "Issues", "Feed health": "Data and Methods", "Replay map": "Data and Methods",
          "Methods and limits": "Data and Methods"}
REAL = Path(__file__).resolve().parents[1] / "data"


def _open(data_dir, page: str, monkeypatch) -> AppTest:
    monkeypatch.setenv("BUS_AUDIT_DATA_DIR", str(data_dir))
    at = AppTest.from_file(APP, default_timeout=120)
    at.query_params["page"] = page
    return at.run()


def _text(at: AppTest) -> str:
    return " ".join(m.value for m in at.markdown)


def _check_all_pages(data_dir, monkeypatch):
    for page in PAGES:
        at = _open(data_dir, page, monkeypatch)
        assert not at.exception, (page, [e.value for e in at.exception])
        assert not at.error, (page, [e.value for e in at.error])  # a page failure becomes a friendly error panel
        assert f"# {page}" in _text(at)
        assert "Data period" in _text(at)  # the status strip is on every page


def test_every_page_renders_on_simulated_gold(sim_settings, monkeypatch):
    _check_all_pages(sim_sim := sim_settings[0].data_dir, monkeypatch)
    assert sim_sim


@pytest.mark.skipif(not (REAL / "gold" / "summary.json").exists(), reason="no real recording in data/")
def test_every_page_renders_on_real_gold(monkeypatch):
    _check_all_pages(REAL, monkeypatch)


def test_old_page_names_still_open_the_right_page(sim_settings, monkeypatch):
    for old, new in LEGACY.items():
        at = _open(sim_settings[0].data_dir, old, monkeypatch)
        assert f"# {new}" in _text(at), (old, new)


def test_overview_shows_the_summary_numbers_unchanged(sim_settings, monkeypatch):
    settings, summary, _ = sim_settings
    at = _open(settings.data_dir, "Overview", monkeypatch)
    s = json.loads((settings.gold_dir / "summary.json").read_text())
    text = _text(at)
    assert ui.fmt_ratio(s["live_per_scheduled"]) in text
    assert ui.fmt_count(s["live_starts"]) in text and ui.fmt_count(s["scheduled_starts"]) in text
    assert "Direct count" in text  # badge on the matching-free cards
    assert "The live feed starts 1.3" in text or "as many trips as the timetable schedules" in text
    assert "This counts trip ids. It does not prove extra service: a bus can get a new id mid-route." in text
    detail = " ".join(df.value.to_string() for df in at.dataframe)
    assert "Matched (experimental)" in detail  # trip-level results sit in the details, labelled


def test_no_experimental_number_is_a_headline_or_a_main_kpi_on_overview(sim_settings, monkeypatch):
    at = _open(sim_settings[0].data_dir, "Overview", monkeypatch)
    head = next(m.value for m in at.markdown if m.value.startswith('<p class="bus bus-headline">'))
    assert "Missing" not in head and "Clumped" not in head and "On time" not in head
    cards = [m.value for m in at.markdown if m.value.startswith('<div class="bus bus-card">')]
    assert len(cards) == 3 and all("Matched (experimental)" not in c for c in cards)


def test_issues_counts_match_the_tables(sim_settings, monkeypatch):
    settings, _, _ = sim_settings
    at = _open(settings.data_dir, "Issues", monkeypatch)
    from bus_audit.analytics.metrics import load_gold
    n = len(load_gold(settings, "ghost_trips"))
    assert ui.fmt_count(n) in _text(at)
    top10 = at.dataframe[0].value
    assert len(top10) <= 10


def test_a_missing_results_folder_shows_the_one_command_demo(tmp_path, monkeypatch):
    at = _open(tmp_path, "Overview", monkeypatch)
    assert not at.exception
    assert "No results yet" in _text(at)
    assert any("scripts" in c.value and "demo.ps1" in c.value for c in at.code)


def test_review_labels_and_callouts(sim_settings, monkeypatch):
    d = sim_settings[0].data_dir
    ov = _open(d, "Overview", monkeypatch)
    assert "Polls usable" in _text(ov) and "Data quality" not in _text(ov)
    assert any(e.label == "Experimental trip-level results" for e in ov.expander)
    iss = _open(d, "Issues", monkeypatch)
    t = _text(iss)
    assert "On busy routes" in t and "Strongest leads" not in t
    assert "A lead is not a cancelled trip" in t
    assert "Confidence" not in " ".join(c for df in iss.dataframe for c in df.value.columns)
    rt = _open(d, "Routes", monkeypatch)
    assert any("closest to the overall" in c.value or "most live trips" in c.value for c in rt.caption)


def test_routes_default_and_trip_floor():
    import pandas as pd

    from bus_audit.dashboard.views.routes import default_route, hh
    sup = pd.DataFrame({"route_id": ["a", "a", "b", "c"], "hour": [10, 11, 10, 10],
                        "scheduled_starts": [10, 12, 30, 5], "live_starts": [10, 20, 36, 50]})
    # overall = 116/57 = 2.04; a = 30/22 = 1.36; b = 1.2; c has only 5 scheduled so is excluded
    assert default_route(sup) == ("a", "supply")
    assert default_route(sup.assign(scheduled_starts=1))[1] == "fallback"
    # only b has an hour with 3+ observed trips; a is closer to the overall ratio but has none, so b wins
    drift = pd.DataFrame({"route_id": ["a", "b", "b"], "trips": [2, 4, 1]})
    assert default_route(sup, drift) == ("b", "full")
    # if no qualifying route has 3+ trips anywhere, the earlier rule stands
    assert default_route(sup, drift.assign(trips=2)) == ("a", "supply")
    assert hh(7) == "07:00" and hh(13.0) == "13:00"


def test_number_formats():
    assert ui.fmt_ratio(1.321) == "1.32x" and ui.fmt_count(27333) == "27.3k" and ui.fmt_count(742) == "742"
    assert ui.fmt_pct(25.71) == "25.7%" and ui.fmt_signed_min(5.34) == "+5.3 min"
