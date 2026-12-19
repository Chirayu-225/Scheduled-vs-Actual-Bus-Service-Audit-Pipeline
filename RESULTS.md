# Scheduled vs Actual Bus Service Audit Pipeline: results on the real Delhi recording

Audits a published bus timetable against live vehicle positions: service supply, feed health and schedule drift.

Frozen after the final matching round. Recording: 2026-12-18 10:09:44 to 14:56:05 IST (4.8 h), 548 polls every 30 s (546 used),
static feed `data/static/gtfs.zip` (80,357 trips, 2,574 routes). Pipeline run time 884 s, peak memory 2,991 MB.
The numbers below are in `data/gold/summary.json` and the gold tables.

## What each figure is worth

| Figure | Label | Why |
|---|---|---|
| Delay and on-time share | **indicative, high-confidence runs only** | 2,160 of 20,645 runs (10.5%) |
| Ghost trips | **experimental** | rule is matcher-free, but the feed may not carry every bus (see limits) |
| Bunching incidents | **experimental** | 98.6% of its 39,043 events involve a run that is not high-confidence |
| Supply vs schedule | **measured, matching-free** | counts only |
| Corrected GTFS | **experimental** | 9,323 trips retimed; 0 validator errors, no warnings beyond the source feed's |
| "Route X is wrong by N min" headline | **anecdote** | one route-hour, 3 trips, the largest of many |

## Input

| | |
|---|---|
| Polls recorded / degraded polls excluded | 548 / 2 (6,932 rows), so 546 used |
| Positions with a GPS time ahead of the feed clock, removed | 74 |
| Unique live trip_ids (vehicle, trip_id keys) | 34,038 |
| Blocks (key cut at a 10 min silence) | 34,834 |
| Runs after merging reissued trip_ids | 34,671 (163 merged) |
| Runs snapped to a static shape | 20,645 |

Why a block did not become a run (blocks, not keys): fewer than 3 points 4,524; moves too little along a shape 5,475;
off every shape of its route 3,952.

## Matching (per route and service day, one-to-one, start-time gap at most 30 min)

| | Runs | Share |
|---|---|---|
| High confidence | 2,160 | 10.5% |
| Medium | 11,647 | 56.4% |
| Unmatched | 6,838 | 33.1% |

Unmatched by status: poor_fit 3,430; lost_assignment 1,439; no_trip_within_30min 872; no_static_route 853;
no_common_stops 138; implausible_delay 106. No run is matched from the feed's own trip_id (the live ids are not in the static feed).

High confidence needs all of: a verified fit (p90 residual of the fitted offset-and-drift line at most 300 s), a start gap under half the
scheduled headway, and the run first seen within 2 min of the trip's scheduled start.

## Delay and on-time (high-confidence runs, 50,244 arrivals)

| | |
|---|---|
| On time (1 min early to 5 min late) | 25.7% |
| Early by more than 1 min | 26.3% |
| Late by more than 5 min | 45.5% |
| Median delay | +250 s |

## Ghost trips (experimental)

A ghost is a scheduled trip on a covered route (3 or more live runs in the recording), starting and ending inside the recorded range,
outside the 38 unwatched stretches (degraded polls and gaps), with no live trip start on its route within max(10 min, half its headway).
High confidence means a headway of at most 30 min.

| | |
|---|---|
| Ghost trips | 2,239 (1,919 high, 320 medium) |
| Ghosts with any live vehicle on the route within 30 min of the start | 2,064 (92.2%) |
| Ghosts with no live trip start at all on the route | 0 |
| Median headway of a ghost's route / median distance to the nearest live start | 15 min / 20.3 min |

Coverage inside the recorded range:

| Agency | Trips | Covered | Uncovered (no coverage, not ghosts) |
|---|---|---|---|
| DTC | 12,499 | 11,793 | 706 |
| DIMTS | 5,181 | 4,741 | 440 |

## Supply against schedule (no matching)

On covered routes in the recorded range there are 20,738 scheduled trip starts and 27,333 distinct live trip_id starts (ratio 1.32).
The median route has 1.17 live starts per scheduled start. The Delhi feed issues a new trip_id for what is often one bus doing one job, so live starts exceed the timetable.

## Bunching (experimental)

5,859 incidents. Rules: interior stops only (not the first and last 2), scheduled headway at least 8 min, gaps under 60 s ignored, distinct vehicles only.

## Final matching round: what changed and what the evidence showed

| Change | Evidence |
|---|---|
| Snap rule: median point within 100 m (was: 80% of points) | 17,200 / 19,969 / 20,714 runs at 80% / 60% / 50%. The extra runs fit as well as the rest: matched 66.7% vs 67.3%, poor_fit among checked 19.9% vs 20.2%, median fit residual 149 s vs 152 s. Cost: 17% of the extra runs have a 3 km or longer jump along the shape where a detour was dropped (5.7% at 80%). |
| Merge reissued trip_ids (same vehicle and route, at most 10 min and 300 m from the previous sighting) | 34,834 blocks to 34,671 runs (163 merged; 150 m: 132; 600 m: 205). Far fewer than the earlier count of quick successors suggested: most keys that start soon after another one on the same route are separate trips. |
| Ghosts without the matcher | 3,733 ghosts (matcher-based) to 2,239. 53.7% of the old ghosts had an unmatched same-route run nearby; the new rule does not use matching. |

## Corrected GTFS, checked with the MobilityData validator 7.1.0

0 errors and 114,161 warnings, the same count and the same kinds as the source feed (`equal_shape_distance_same_coordinates` 102,802;
`mixed_case_recommended_field` 8,223; `route_long_name_contains_short_name` 2,574; `route_short_name_too_long` 444; `stop_too_far_from_shape` 81;
`stops_match_shape_out_of_order` 34; `missing_feed_contact_email_and_url` 2; `more_than_one_entity` 1).

The first version added 65 `fast_travel_between_consecutive_stops` warnings (180 to 250 km/h between two stops). An observed segment time is now
rejected, and the scheduled time kept, when it implies more than 60 km/h or more than 1.5 times the fastest scheduled speed on that segment (straight-line
distance between the stops, as the validator measures it). Of 28,688 segment-hours with enough samples, 5,900 (20.6%) were kept at the scheduled time;
that touches 30,855 stop pairs in 6,945 trips. Trips retimed went from 9,636 to 9,323.

## Known limits

1. **Different-route fits.** 2,660 live keys (21.6% of those that did not snap) fit a different route than their own route_id,
   by a median of 204 m from their own route. Either the live route_id is wrong for them or the two routes share a corridor. They are not audited.
2. **Reversed direction labels.** 2,005 keys fit their own route but run backwards along it. In a sample of 600, 38.5% fit the opposite
   direction forward. Those are dropped as runs; direction in the feed's route_id cannot be fully trusted.
3. **First-seen start times.** The feed's start_time is about when the bus was first seen, not when its trip began. A bus first seen
   part-way along the route matches a trip that starts "now" and looks early by the running time to where it is (71% of arrivals of mid-route runs
   were early, 24% for runs first seen at the origin). Only runs first seen within 2 min of the trip's start are graded high.
   Delay figures therefore rest on 10.5% of runs and are biased towards routes whose buses are first seen at the terminus.
4. **Partial feed coverage.** 92.2% of ghosts sit on routes where a vehicle was seen within 30 min of the slot. Either the trip ran with a
   late or stale start_time, or the feed does not carry every bus. Ghosts are leads to check, not a count of cancelled trips.
5. **Detours and long runs.** A block with a long off-route stretch keeps the points on the route and drops the rest, so a run can jump
   along the shape (17% of the extra runs). The fit check still applies, but stop times near a jump are less reliable.
6. **Fit check dropping long runs.** The p90 residual limit of 300 s drops 6% of pairs of 10 stops or fewer and 50% of pairs of 40 to 80 stops.
7. **One run of 4.8 h on one day.** No claim about other days, the night, or the whole week. 6,136 live keys started before the recording began.
8. **Not verified.** Docker, the Redpanda path and the Dagster schedule have not been run.
   No ground truth for which trip a bus really served exists in this data, so matching accuracy itself has not been measured.

9. **The feed thins out.** Vehicles reporting fall from about 6,200 to 3,800 over the recording and silent vehicles peak near 1,200,
   so ghost leads rise from 111 in the first half hour to 361 at 13:00. Part of that is the feed, not the timetable.

## Reproduce

```powershell
.\.venv\Scripts\python -m pytest
.\.venv\Scripts\python -m ruff check src tests
.\.venv\Scripts\bus-audit run
```
