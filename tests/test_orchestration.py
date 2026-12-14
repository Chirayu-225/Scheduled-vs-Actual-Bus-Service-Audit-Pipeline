import pytest

dg = pytest.importorskip("dagster")


def test_dagster_definitions_load():
    from bus_audit.orchestration.definitions import defs

    job = defs.resolve_job_def("nightly_audit")
    assert job is not None
    assert len(list(defs.resolve_all_asset_keys())) == 4
