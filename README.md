# Bus Schedule vs Reality Audit Pipeline

Compares the published bus timetable (static GTFS) with live bus GPS (GTFS-RT) and finds where the
timetable is wrong. It then publishes a **corrected timetable** that uses the observed travel times.

What it finds:

| Finding | Definition |
|---|---|
| **Ghost trips** | Scheduled trips that no bus ran (with a confidence level) |
| **Bunching** | Buses on the same route closer than 25% of the scheduled headway |
| **Delay / on-time %** | Per route, stop and hour (on time = 1 min early to 5 min late) |
| **Schedule drift** | Segments and hours where real travel time differs from the timetable |
| **Feed health** | Message lag, silent buses, duplicates, GPS jumps |

Main output: `data/output/corrected_gtfs_latest.zip`. It is a valid GTFS feed that is re-timed with
the observed median segment times, plus `timetable_changes.csv`.

All tools are free and open source. Everything runs on a laptop.

---

## Architecture

```
 GTFS-RT feed (10 s)            Static GTFS zip
 (Delhi OTD / mock / replay)    (routes, stops, shapes, timetable)
        │                                 │
        ▼                                 │
 poller ──► Redpanda (optional) ──► consumer
        │                                 │
        ▼                                 │
 BRONZE  Parquet, dt=/hour= partitions    │
        │   dedupe · stale · bbox · GPS jumps (DuckDB + pandas, Pandera checks)
        ▼                                 │
 SILVER  clean positions ◄────────────────┤
        │   snap to shape (Shapely STRtree) · split runs · stop passage times
        │   match runs to trips (trip_id from feed, or inferred one-to-one)
        ▼                                 │
 GOLD    stop_arrivals · ghost_trips · bunching · drift · on-time · feed_health
        │
        ├──► corrected GTFS zip (+ built-in checks, MobilityData validator script)
        ├──► FastAPI   (scorecards, alerts, downloads, mock live feed)
        ├──► Streamlit (replay map, scorecards, ghost trips, feed health)
        └──► Dagster   (assets + nightly schedule at 02:30 IST)
```

### Key design points

- **Trip inference.** Many buses send no `trip_id`. The pipeline splits each bus's GPS track where it
  turns back at a terminal (a reversal of more than 200 m, so GPS noise at stops does not split a
  trip). It picks the shape with the most forward progress. Then it matches each run to one scheduled
  trip, best match first. Early matches cost more because buses are seldom very early.
- **Stop passage time.** The distance along the shape is made monotonic (buses do not go backwards;
  GPS noise does), then interpolated at each stop. The origin uses the last time at the stop
  (departure), not the first.
- **Ghost confidence.** If a very late bus has no `trip_id`, it can be matched to the next slot. The
  ghost **count** stays right, but the slot can be wrong. Those ghosts are `medium`. All others are `high`.
- **Coverage gaps are not ghosts.** Routes with no live data at all are not reported as ghosts
  (in Delhi, not all buses are in the open feed).
- **Feeds without shapes.txt** are supported. Patterns come from the stop order.

---

## Quick start (offline, no API key)

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e ".[all]"

bus-audit simulate      # synthetic city: static GTFS + 5 h recorded GTFS-RT feed with faults
bus-audit replay        # recorded feed -> bronze Parquet
bus-audit run           # silver -> gold -> corrected GTFS, prints a summary
pytest                  # 16 tests, about 10 s
```

**Windows:** `make` is usually not installed. Run the same three steps with PowerShell:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\demo.ps1
```

The script writes to `data\demo` and clears that folder on each run. To view those results, set
`$env:BUS_AUDIT_DATA_DIR = "data\demo"` before you start the API or the dashboard.

Note: `make demo` deletes the whole `data/` folder, and `bus-audit simulate` overwrites
`data/static/gtfs.zip`. Keep a copy of any real feed or recording outside those paths.

The simulator injects ghost trips, late starts (bunching), a route that is 50% slower than its
timetable from 17:00 to 20:00, a route that runs early, GPS noise and jumps, duplicates, silent
buses, and missing trip IDs. The tests check that the pipeline finds them.

Then look at the results:

```bash
bus-audit serve                                   # http://127.0.0.1:8000/docs
streamlit run src/bus_audit/dashboard/app.py      # http://localhost:8501
make dagster                                      # http://localhost:3000
```

### Live-feed demo without an API key

```bash
bus-audit serve --mock-speed 10 &                 # serves the recorded feed at 10x speed
bus-audit --data-dir data_live poll \
  --url http://127.0.0.1:8000/mock/VehiclePositions.pb --record
```

### Docker

```bash
docker compose up --build                         # seed data + API :8000 + dashboard :8501 + Dagster :3000
docker compose --profile stream up --build        # also Redpanda + poller + consumer
```

---

## Real Delhi data

1. Register at <https://otd.delhi.gov.in> to get a real-time API key, and download the static GTFS.
2. Save the static zip as `data/static/gtfs.zip`.
3. Put the key in `.env` (copy `.env.example`; `.env` is git-ignored), then record:
   ```bash
   bus-audit poll                   # polls every 30 s, writes data/bronze, leave it running for days
   bus-audit run
   ```
   On Windows: `powershell -ExecutionPolicy Bypass -File scripts\record.ps1`. The key is sent in the
   `x-api-key` header and is removed from all logs. Network errors are retried with backoff (30 s up
   to 5 min); a bad response is logged and skipped. One log line per poll goes to the console and to
   `data/logs/poll.log` (rotating, 5 MB x 10 files). Add `--record` (or `-Raw`) to also keep raw
   payloads for `bus-audit replay`.
4. For the demo, run on the recorded bronze data (or on `.pbstream` files with `bus-audit replay`). Do not depend on the
   live feed while judges watch.

The first run builds the route patterns (about 3500 for Delhi) and caches them in `data/cache/` as Parquet,
keyed by the SHA-256 of `gtfs.zip`. Later runs skip `shapes.txt` and the build. A new static zip gets a new
cache automatically; deleting `data/cache/` is always safe.

Full GTFS check: `scripts/validate_gtfs.sh data/output/corrected_gtfs_latest.zip` (needs Java 17+).

---

## API

| Endpoint | Returns |
|---|---|
| `GET /summary` | Headline, on-time %, ghost and bunching counts, data quality |
| `GET /routes` | Scorecard for each route |
| `GET /routes/{route_id}/scorecard` | On-time and drift by hour |
| `GET /alerts/bunching?route_id=` | Bunching incidents, newest first |
| `GET /ghost-trips?confidence=high` | Ghost trips |
| `GET /drift?level=trip\|segment` | Schedule drift |
| `GET /feed-health` | Lag, silent buses, missing trip IDs per 5 min |
| `GET /corrected-gtfs` | Download the corrected GTFS zip |
| `GET /mock/VehiclePositions.pb` | Recorded feed served as a live GTFS-RT endpoint |

---

## Project layout

```
src/bus_audit/
  config.py               settings (env vars: BUS_AUDIT_*)
  gtfs_static.py          GTFS loader, route patterns, timetable expansion
  geo.py                  local projection, haversine
  ingest/                 decode, bronze writer, poller, Redpanda consumer, replay, simulator
  transform/clean.py      bronze -> silver
  transform/arrivals.py   snapping, run splitting, stop passages, trip matching
  analytics/metrics.py    ghost trips, bunching, drift, on-time, feed health
  output/corrected_gtfs.py
  quality/                Pandera schemas, GTFS checks
  api/app.py              FastAPI
  dashboard/app.py        Streamlit
  orchestration/          Dagster assets and schedule
  pipeline.py, cli.py
tests/                    unit, end-to-end (fault detection), API, Dagster
```

## Limits

- If no `trip_id` is in the feed and a bus is later than the headway, the matched slot can be wrong
  (shown as `medium` confidence).
- The corrected timetable uses the median of at least 3 samples for each segment and hour. Segments with
  less data keep the published time.
- One local projection per feed. This is accurate inside one city, not across a country.
