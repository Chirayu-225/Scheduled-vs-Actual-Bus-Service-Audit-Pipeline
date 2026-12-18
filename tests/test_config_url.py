"""The default live-feed URL carries no key; the key travels in the header."""

from bus_audit.config import Settings, load_dotenv


def test_default_realtime_url_has_no_key(monkeypatch):
    monkeypatch.delenv("BUS_AUDIT_RT_URL", raising=False)
    monkeypatch.setenv("BUS_AUDIT_API_KEY", "SECRET-VALUE-123")
    s = Settings()
    assert s.realtime_url == ("https://dts-backend.transportstack.in/api/dataset/otd/get-file"
                              "?agency=delhi-buses&category=realtime_gtfs&filename=VehiclePositions.pb")
    assert "SECRET" not in s.realtime_url and "key" not in s.realtime_url.lower().replace("api_key", "")
    assert s.api_key_header == "x-api-key"


def test_env_example_url_is_read_whole(tmp_path, monkeypatch):
    monkeypatch.delenv("BUS_AUDIT_RT_URL", raising=False)
    (tmp_path / ".env").write_text("BUS_AUDIT_RT_URL=https://h.example/get?a=1&b=2&c=3\n", encoding="utf-8")
    load_dotenv(tmp_path / ".env")
    assert Settings().realtime_url == "https://h.example/get?a=1&b=2&c=3"
    monkeypatch.delenv("BUS_AUDIT_RT_URL", raising=False)
