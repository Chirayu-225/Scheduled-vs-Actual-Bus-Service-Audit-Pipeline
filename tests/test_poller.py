"""The poller against a local HTTP server: key handling, retries, bad responses, log lines."""

import logging
import re
import socket
import threading
import time
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pandas as pd
import pytest
from google.transit import gtfs_realtime_pb2

from bus_audit.config import Settings, load_dotenv
from bus_audit.ingest import poller
from bus_audit.ingest.poller import SecretFilter, backoff_delay, poll, setup_poll_logging

KEY = "SECRETKEY123"


def _feed(feed_ts: int, vehicles: int = 1) -> bytes:
    feed = gtfs_realtime_pb2.FeedMessage()
    feed.header.gtfs_realtime_version = "2.0"
    feed.header.timestamp = feed_ts
    for i in range(vehicles):
        ent = feed.entity.add()
        ent.id = f"e{i}"
        ent.vehicle.vehicle.id = f"DL1PC{i:04d}"
        ent.vehicle.trip.route_id = "R1"
        ent.vehicle.position.latitude = 28.61
        ent.vehicle.position.longitude = 77.21
        ent.vehicle.timestamp = feed_ts - 5
    return feed.SerializeToString()


class FakeFeed:
    """A local server that answers from a script: bytes = 200 payload, int = that HTTP status."""

    def __init__(self, script):
        self.script = list(script)
        self.requests: list[tuple[str, dict]] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                outer.requests.append((self.path, {k.lower(): v for k, v in self.headers.items()}))
                step = outer.script[min(len(outer.requests), len(outer.script)) - 1]
                if isinstance(step, int):
                    self.send_response(step)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(len(step)))
                self.end_headers()
                self.wfile.write(step)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/VehiclePositions.pb"


@pytest.fixture
def feed_server():
    servers = []

    def make(script):
        servers.append(FakeFeed(script))
        return servers[-1]

    yield make
    for s in servers:
        s.server.shutdown()
        s.server.server_close()


@pytest.fixture
def settings(tmp_path):
    return replace(Settings(), data_dir=tmp_path, api_key=KEY, poll_seconds=30.0)


def _run(settings, url, polls):
    sleeps: list[float] = []
    n = poll(settings, url, max_polls=polls, sleep=sleeps.append)
    return n, sleeps


def test_key_is_sent_in_header_and_not_in_url(feed_server, settings):
    srv = feed_server([_feed(1_800_000_000)])
    _run(settings, srv.url, 1)
    path, headers = srv.requests[0]
    assert headers["x-api-key"] == KEY
    assert path == "/VehiclePositions.pb"  # no ?key=...


def test_key_header_name_is_configurable(feed_server, settings):
    srv = feed_server([_feed(1_800_000_000)])
    _run(replace(settings, api_key_header="X-Custom-Key"), srv.url, 1)
    assert srv.requests[0][1]["x-custom-key"] == KEY


def test_no_header_when_no_key(feed_server, settings):
    srv = feed_server([_feed(1_800_000_000)])
    _run(replace(settings, api_key=""), srv.url, 1)
    assert "x-api-key" not in srv.requests[0][1]


def test_key_never_appears_in_logs(feed_server, settings, caplog):
    srv = feed_server([500, b"<html>not a protobuf</html>", _feed(1_800_000_000)])
    closed = socket.socket()
    closed.bind(("127.0.0.1", 0))
    dead_url = f"http://127.0.0.1:{closed.getsockname()[1]}/x.pb"
    closed.close()
    caplog.set_level(logging.DEBUG)
    _run(settings, srv.url, 3)
    _run(settings, dead_url, 1)
    assert KEY not in caplog.text
    assert "poll 1: request failed" in caplog.text  # the failures were really logged


def test_key_is_removed_even_if_the_url_contains_it(feed_server, settings, caplog):
    srv = feed_server([500])
    caplog.handler.addFilter(SecretFilter(KEY))
    caplog.set_level(logging.DEBUG)
    _run(settings, srv.url + f"?key={KEY}", 1)
    assert KEY not in caplog.text
    assert "***" in caplog.text


def test_errors_and_bad_payloads_do_not_stop_the_loop(feed_server, settings):
    srv = feed_server([500, b"<html>not a protobuf</html>", _feed(1_800_000_000), _feed(1_800_000_030, 2)])
    n, _ = _run(settings, srv.url, 4)
    assert len(srv.requests) == 4
    assert n == 3  # 1 vehicle + 2 vehicles; the 500 and the garbage added none
    bronze = pd.read_parquet(settings.bronze_dir)
    assert len(bronze) == 3


def test_backoff_doubles_up_to_the_cap_and_resets(feed_server, settings):
    srv = feed_server([503, 503, 503, _feed(1_800_000_000), _feed(1_800_000_030)])
    _, sleeps = _run(settings, srv.url, 5)
    # polls 1-3 fail: 30, 60, 120 s (+-10% jitter). After the first good poll the normal 30 s returns.
    for got, want in zip(sleeps[:3], (30, 60, 120), strict=True):
        assert want * 0.89 <= got <= want * 1.11
    assert 29 <= sleeps[3] <= 30


def test_backoff_delay_values():
    assert [backoff_delay(n, 30) for n in (1, 2, 3, 4, 5, 6, 50)] == [30, 60, 120, 240, 300, 300, 300]


def test_one_log_line_per_poll_with_entities_bytes_and_age(feed_server, settings, caplog):
    now = int(time.time())
    srv = feed_server([_feed(now, 3), _feed(now, 3), _feed(now + 30, 3)])
    caplog.set_level(logging.INFO, logger=poller.log.name)
    _run(settings, srv.url, 3)
    lines = [r.getMessage() for r in caplog.records if re.match(r"poll \d+:", r.getMessage())]
    assert len(lines) == 3
    assert re.fullmatch(r"poll 1: entities=3 bytes=\d+ newest_age_s=\d+", lines[0])
    assert lines[1].endswith("(feed unchanged, skipped)")
    assert 4 <= int(re.search(r"newest_age_s=(\d+)", lines[0]).group(1)) <= 15


def test_unchanged_feed_is_not_written_twice(feed_server, settings):
    srv = feed_server([_feed(1_800_000_000, 2)])
    n, _ = _run(settings, srv.url, 3)
    assert n == 2
    assert len(pd.read_parquet(settings.bronze_dir)) == 2


def test_log_file_rotates(settings, monkeypatch):
    monkeypatch.setattr(poller, "LOG_MAX_BYTES", 2000)
    root = logging.getLogger()
    before = list(root.handlers)
    log_file = setup_poll_logging(settings)
    try:
        for i in range(100):
            logging.getLogger("bus_audit.test").info("poll %d: entities=6076 bytes=665151 newest_age_s=12", i)
    finally:
        for h in list(root.handlers):
            if h not in before:
                root.removeHandler(h)
                h.close()
    assert log_file.exists()
    assert log_file.with_name("poll.log.1").exists()


def test_dotenv_is_read_but_does_not_override_real_environment(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text('# comment\nBUS_AUDIT_API_KEY="from-file"\nexport BUS_AUDIT_TZ=Asia/Kolkata\n'
                   "BUS_AUDIT_POLL_SECONDS=45\n\nBAD LINE\n", encoding="utf-8")
    for name in ("BUS_AUDIT_API_KEY", "BUS_AUDIT_TZ"):  # set then delete, so monkeypatch cleans up what load_dotenv adds
        monkeypatch.setenv(name, "x")
        monkeypatch.delenv(name)
    monkeypatch.setenv("BUS_AUDIT_POLL_SECONDS", "10")
    load_dotenv(env)
    s = Settings()
    assert s.api_key == "from-file"
    assert s.poll_seconds == 10  # the real environment wins


def test_default_poll_interval_is_30_seconds(monkeypatch):
    monkeypatch.delenv("BUS_AUDIT_POLL_SECONDS", raising=False)
    assert Settings().poll_seconds == 30


def test_ctrl_c_flushes_buffered_rows_and_returns_normally(feed_server, settings, caplog):
    srv = feed_server([_feed(1_800_000_000, 2), _feed(1_800_000_030, 3), _feed(1_800_000_060, 4)])
    calls = []

    def interrupt_on_third_sleep(_seconds):
        calls.append(1)
        if len(calls) == 3:
            raise KeyboardInterrupt

    caplog.set_level(logging.INFO)
    n = poll(settings, srv.url, max_polls=10, sleep=interrupt_on_third_sleep)  # no exception escapes
    assert n == 9
    assert len(srv.requests) == 3  # stopped at once, no further polls
    assert len(pd.read_parquet(settings.bronze_dir)) == 9  # the buffered rows reached bronze
    assert "stopped after 3 polls, 9 rows ingested" in caplog.text


def test_ctrl_c_during_the_request_also_exits_cleanly(settings, monkeypatch):
    def boom(self, *args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(poller.requests.Session, "get", boom)
    assert poll(settings, "http://127.0.0.1:9/x.pb", max_polls=5, sleep=lambda s: None) == 0
