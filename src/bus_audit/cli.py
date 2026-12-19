"""Command line interface: bus-audit <command> --help"""

from __future__ import annotations

import argparse
import json
import logging
from dataclasses import replace
from datetime import date
from pathlib import Path

from .config import get_settings


def main(argv: list[str] | None = None) -> None:
    try:
        _main(argv)
    except (FileNotFoundError, ValueError) as exc:
        logging.getLogger("bus-audit").error("%s", exc)
        raise SystemExit(1) from exc


def _main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="bus-audit", description="Scheduled vs Actual Bus Service Audit Pipeline")
    parser.add_argument("--data-dir", type=Path, help="override BUS_AUDIT_DATA_DIR")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("simulate", help="generate a synthetic city: static GTFS + recorded GTFS-RT feed")
    p.add_argument("--date", type=date.fromisoformat, help="service date, default yesterday")
    p.add_argument("--start-hour", type=int, default=16)
    p.add_argument("--end-hour", type=int, default=21)
    p.add_argument("--seed", type=int, default=7)

    sub.add_parser("replay", help="load recorded .pbstream files into the bronze layer")

    p = sub.add_parser("poll", help="poll a live GTFS-RT feed")
    p.add_argument("--url", help="feed URL (default: Delhi OTD; use the mock endpoint for demos)")
    p.add_argument("--max-polls", type=int)
    p.add_argument("--record", action="store_true", help="also save raw payloads for replay")
    p.add_argument("--log-file", type=Path, help="rotating log file (default: <data-dir>/logs/poll.log)")

    p = sub.add_parser("consume", help="read payloads from Redpanda/Kafka into bronze")
    p.add_argument("--max-messages", type=int)
    p.add_argument("--idle-timeout", type=float)

    p = sub.add_parser("run", help="run silver -> gold -> corrected GTFS")
    p.add_argument("--dates", nargs="*", help="bronze dates (YYYY-MM-DD) to process; default all")

    p = sub.add_parser("check-gtfs", help="run the built-in GTFS checks on a zip")
    p.add_argument("path", type=Path)

    p = sub.add_parser("serve", help="start the API (includes /mock/VehiclePositions.pb)")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--mock-speed", type=float, default=10.0, help="replay speed of the mock feed")

    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    settings = get_settings()
    if args.data_dir:
        settings = replace(settings, data_dir=args.data_dir)

    if args.cmd == "simulate":
        from .ingest.simulator import simulate

        truth = simulate(settings.data_dir, args.date, args.start_hour, args.end_hour, args.seed, settings.timezone)
        print(json.dumps({k: (len(v) if isinstance(v, list | dict) and k != "window" else v) for k, v in truth.items()}, indent=2))
    elif args.cmd == "replay":
        from .ingest.replay import replay_files

        print(f"bronze rows written: {replay_files(settings)}")
    elif args.cmd == "poll":
        from .ingest.poller import poll, setup_poll_logging

        print(f"logging to {setup_poll_logging(settings, args.log_file)}")
        print(f"rows ingested: {poll(settings, args.url, args.max_polls, args.record)}")
    elif args.cmd == "consume":
        from .ingest.consumer import consume

        print(f"messages consumed: {consume(settings, args.max_messages, args.idle_timeout)}")
    elif args.cmd == "run":
        from .pipeline import run_pipeline

        summary = run_pipeline(settings, args.dates)
        summary.pop("quality", None)
        print(json.dumps(summary, indent=2, default=str))
    elif args.cmd == "check-gtfs":
        from .quality.gtfs_checks import check_gtfs

        errors = check_gtfs(args.path)
        print("OK" if not errors else "\n".join(errors))
        raise SystemExit(1 if errors else 0)
    elif args.cmd == "serve":
        import uvicorn

        from .api.app import create_app

        uvicorn.run(create_app(settings, args.mock_speed), host=args.host, port=args.port)


if __name__ == "__main__":
    main()
