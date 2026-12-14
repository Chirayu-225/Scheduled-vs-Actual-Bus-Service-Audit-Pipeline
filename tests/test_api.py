from fastapi.testclient import TestClient

from bus_audit.api.app import create_app
from bus_audit.ingest.decode import feed_to_rows


def test_api_endpoints(sim_settings):
    settings, _, _ = sim_settings
    client = TestClient(create_app(settings))
    assert client.get("/health").json()["gold_ready"] is True
    assert client.get("/summary").json()["headline"]["route_id"] == "R1"
    assert len(client.get("/routes").json()) == 3
    card = client.get("/routes/R1/scorecard").json()
    assert card["on_time_by_hour"]
    assert client.get("/routes/NOPE/scorecard").status_code == 404
    assert isinstance(client.get("/alerts/bunching", params={"route_id": "R2"}).json(), list)
    assert client.get("/ghost-trips", params={"confidence": "high"}).json()
    assert client.get("/drift", params={"level": "segment"}).json()
    assert client.get("/feed-health").json()
    r = client.get("/corrected-gtfs")
    assert r.status_code == 200 and r.content[:2] == b"PK"


def test_mock_feed_serves_protobuf(sim_settings):
    settings, _, _ = sim_settings
    client = TestClient(create_app(settings))
    r = client.get("/mock/VehiclePositions.pb")
    assert r.status_code == 200
    assert feed_to_rows(r.content)
