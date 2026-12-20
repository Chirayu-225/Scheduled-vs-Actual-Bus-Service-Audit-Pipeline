# Scheduled vs Actual Bus Service Audit Pipeline

Audits a published bus timetable against live vehicle positions: service supply, feed health and schedule drift.

Delhi publishes a bus timetable (static GTFS) and a live feed of bus positions (GTFS-RT), but nobody checks one against the other.
This pipeline records the live feed, lines it up with the timetable, and shows where the timetable and the street disagree.
It also writes a corrected GTFS zip that uses the observed running times.

![Overview: one sentence, three cards, one chart](docs/img/1-overview.png)

*Overview. The headline is a direct count (no matching step). Lighter bars are partial hours; the dashed line is the timetable (1.0).*

## What it found on a real recording

4.8 hours of the Delhi feed (2026-12-18, 10:09 to 14:56 IST, 546 usable polls of 548, 6,385 vehicles) against the static feed (80,357 trips).
Full numbers, labels and limits are in [RESULTS.md](RESULTS.md). The three that matter most, with their caveats:

| Number | Caveat |
|---|---|
| **1.32 live trip starts per scheduled start** (27,333 against 20,738 on audited routes) | Needs no matching. But the feed issues more trip_ids than the timetable has trips, so a high count does not prove the timetable is kept. |
| **25.7% of arrivals on time**, 45.5% late by more than 5 min (median +250 s) | Only the 2,160 runs (10.5%) that were matched with high confidence. They are biased towards buses first seen at the terminus. Indicative, not a network-wide figure. |
| **2,239 ghost leads** (scheduled trips with no live trip start nearby) | Experimental. 92% sit on a route where some bus was seen within 30 minutes, so many are a feed that does not carry every bus, not a cancelled trip. |

The corrected timetable retimes 9,323 trips. The MobilityData validator (7.1.0) finds 0 errors and 114,161 warnings in it, the same as the source feed.
An observed segment that implies more than 60 km/h, or more than 1.5 times the fastest scheduled speed, keeps its scheduled time (5,900 of 28,688 segment-hours).

The dashboard has five pages. Each shows the answer first, one filter and one chart next, and the evidence in expanders.

| Page | Screenshot | What it shows |
|---|---|---|
| Routes, Supply | ![Routes: supply](docs/img/2-routes-supply.png) | Opens on a typical route (20+ scheduled trips, a ratio near the overall one, and timetable data): scheduled against live trips by hour. |
| Routes, Timetable | ![Routes: timetable](docs/img/3-routes-timetable.png) | Published, observed and corrected running time for the same route, labelled on the lines; hours with fewer than 3 trips are left out (matched, experimental). |
| Issues | ![Issues](docs/img/4-issues.png) | Missing trip leads (with the "not a cancelled trip" callout) and clumped buses: top 10 and a show-all list. |
| Data and Methods | ![Data and Methods](docs/img/5-data-methods.png) | How to read the numbers, feed health, known limits. |
| Map | ![Map](docs/img/7-map.png) | Replay where the buses were: drag the time, filter by route; orange buses are in a clumped-buses incident. |
| Narrow screen | ![Overview on a phone-width screen](docs/img/6-overview-narrow.png) | The same Overview at 390 px wide. |

The previous dashboard is in `docs/img/previous/` for comparison.

## Architecture

```mermaid
flowchart LR
    RT["GTFS-RT feed<br/>(Delhi Transport Stack)"] --> P["poller<br/>30 s, retry, x-api-key"]
    P -->|optional| K[("Redpanda")]
    K --> C[consumer]
    P --> B
    C --> B[("Bronze<br/>raw Parquet")]
    B -->|dedupe, stale, bbox,<br/>GPS jumps, degraded polls| S[("Silver<br/>clean positions")]
    G["Static GTFS zip"] --> A
    S --> A["Snap to shapes, build runs,<br/>match runs to trips"]
    A --> Y[("Gold<br/>arrivals, supply, ghosts,<br/>bunching, drift, on-time")]
    Y --> O["Corrected GTFS zip"]
    Y --> API[FastAPI]
    Y --> D[Streamlit]
    Y --> DG[Dagster]
```

Design points:

- **Medallion layers.** Bronze keeps what the feed sent; silver removes duplicates, stale points, GPS jumps, future timestamps and degraded polls; gold holds the audit tables.
- **Matching is the hard part.** Delhi live trip_ids are `ADDED` trips and never equal a static trip_id. A run is matched on the feed's route and start_time, one-to-one per route and day, then checked with a robust offset-and-drift fit. Only matches that were first seen near the trip's start and under half a headway away are called high confidence.
- **Matching-free measures first.** The supply ratio and the ghost rule do not depend on matching.
- **Everything is labelled.** Each trip-level number says whether it is high-confidence or experimental.

## Quickstart (simulator, no API key)

One command builds a synthetic city, replays a recorded feed, runs the pipeline and prints a summary.

```powershell
powershell -ExecutionPolicy Bypass -File scripts\demo.ps1
```

On Linux, macOS or WSL: `make demo`. Setup first: `python -m venv .venv`, activate it, `pip install -e ".[all]"`.
The script writes to `data\demo` and clears only that folder. `make demo` deletes the whole `data/` folder, so keep any real feed elsewhere.

Open the results (use `export` instead of `$env:` on Linux):

```powershell
$env:BUS_AUDIT_DATA_DIR = "data\demo"
.\.venv\Scripts\python -m streamlit run src\bus_audit\dashboard\app.py
```

The simulator injects ghost trips, late starts that bunch, a route 50% slower than its timetable in the evening peak, a route that runs early,
GPS noise, duplicates, silent buses and missing trip ids. The tests check that the pipeline finds them.

## Real data

1. Register at [delhi.transportstack.in](https://delhi.transportstack.in) for an API key, download the static GTFS, and save it as `data/static/gtfs.zip`.
   The feed address is already the default (`BUS_AUDIT_RT_URL` in `.env.example`):
   `https://dts-backend.transportstack.in/api/dataset/otd/get-file?agency=delhi-buses&category=realtime_gtfs&filename=VehiclePositions.pb`
2. Copy `.env.example` to `.env` and put the key in `BUS_AUDIT_API_KEY`. The key is sent in the `x-api-key` header, never in the URL, and is removed from logs.
3. Record for a few hours or days. This polls every 30 s, retries with backoff, skips bad responses, logs one line per poll and rotates the log:
   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\record.ps1
   ```
   Ctrl+C flushes what is buffered to `data/bronze` and exits cleanly.
4. Build the results, then open the dashboard (see above, without `BUS_AUDIT_DATA_DIR`):
   ```powershell
   .\.venv\Scripts\bus-audit run
   ```

**Never commit `data/` or `.env`.** Both are in `.gitignore`. The first run caches the route patterns in `data/cache/`, keyed by the hash of the zip.
A full run on the 4.8 h recording took about 15 minutes and 3 GB of memory.

## Tests and CI

```powershell
.\.venv\Scripts\python -m pytest          # 88 tests, about 20 s
.\.venv\Scripts\python -m ruff check src tests
```

GitHub Actions (`.github/workflows/ci.yml`) runs the same two commands on every push. The tests include an end-to-end simulator run that checks
ghosts, bunching, drift and the corrected GTFS, a test of every dashboard page, the poller (key never logged, Ctrl+C), and hand-built matching cases.

To check a corrected feed with the MobilityData validator (needs Java 17 or newer, downloads the validator jar on first use):

```powershell
bash scripts/validate_gtfs.sh data/output/corrected_gtfs_latest.zip
```

## API

`bus-audit serve` (http://127.0.0.1:8000/docs): `/summary`, `/routes`, `/routes/{id}/scorecard`, `/alerts/bunching`, `/ghost-trips`,
`/drift`, `/feed-health`, `/corrected-gtfs`, and `/mock/VehiclePositions.pb` (the recorded feed as a live endpoint for offline demos).

## Not done

- **Docker, Redpanda and Dagster:** `docker-compose.yml`, the Redpanda path (poller to consumer) and the Dagster schedule have not been run. Docker is not installed on the author's machine.
- **Matching accuracy:** there is no ground truth for which trip a bus served, so matching accuracy is not measured.
- **One recording:** 4.8 hours on one day. No claim about other days or the night.
- **Known limits** (different-route fits, reversed direction labels, first-seen start times, partial feed coverage) are in [RESULTS.md](RESULTS.md).

See [docs/WRITEUP.md](docs/WRITEUP.md) for what was found and what was got wrong along the way.

## Data credit

Static GTFS and real-time vehicle positions come from the Delhi Transport Stack (delhi.transportstack.in).
**Read its Data User Agreement before you use or share the data.** This repository does not contain any of that data: `data/` is git-ignored,
and the screenshots show only aggregate results. The audit covers the buses that appear in the open feed.
