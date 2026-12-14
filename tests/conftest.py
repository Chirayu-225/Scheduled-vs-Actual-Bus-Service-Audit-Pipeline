import json
from dataclasses import replace
from datetime import date

import pytest

from bus_audit.config import Settings
from bus_audit.ingest.replay import replay_files
from bus_audit.ingest.simulator import simulate
from bus_audit.pipeline import run_pipeline


@pytest.fixture(scope="session")
def sim_settings(tmp_path_factory):
    """A full simulated run, shared by all tests (about 5 s)."""
    root = tmp_path_factory.mktemp("data")
    settings = replace(Settings(), data_dir=root)
    simulate(root, service_date=date(2026, 12, 14), start_hour=16, end_hour=21, seed=7)
    replay_files(settings)
    summary = run_pipeline(settings)
    truth = json.loads((root / "sim_truth.json").read_text())
    return settings, summary, truth
