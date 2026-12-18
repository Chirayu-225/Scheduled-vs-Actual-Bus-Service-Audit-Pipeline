"""Every dashboard page renders on the simulated results without an exception."""

from streamlit.testing.v1 import AppTest

PAGES = ["Overview", "Supply by route and hour", "Feed health", "Ghost candidates", "Before and after timetable",
         "Bunching (experimental)", "Replay map", "Methods and limits"]


def test_every_page_renders(sim_settings, monkeypatch):
    settings, _, _ = sim_settings
    monkeypatch.setenv("BUS_AUDIT_DATA_DIR", str(settings.data_dir))
    at = AppTest.from_file("../src/bus_audit/dashboard/app.py", default_timeout=60).run()
    assert not at.exception
    for page in PAGES:
        at.sidebar.radio[0].set_value(page).run()
        assert not at.exception, (page, [e.value for e in at.exception])


def test_overview_labels_trip_level_numbers(sim_settings, monkeypatch):
    settings, _, _ = sim_settings
    monkeypatch.setenv("BUS_AUDIT_DATA_DIR", str(settings.data_dir))
    at = AppTest.from_file("../src/bus_audit/dashboard/app.py", default_timeout=60).run()
    labels = [m.label for m in at.metric]
    assert labels[0].startswith("Live trip starts per scheduled start")  # the supply ratio leads
    assert any("high-confidence" in x for x in labels) and any("experimental" in x for x in labels)
