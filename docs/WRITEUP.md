# Scheduled vs Actual Bus Service Audit Pipeline: what I built, what I found, what I got wrong

Audits a published bus timetable against live vehicle positions: service supply, feed health and schedule drift.

I wanted to know whether Delhi's published bus timetable matches what buses actually do. The city publishes the timetable (GTFS) and a live feed
of bus positions. I recorded the live feed for 4.8 hours on one morning, lined it up with the timetable, and built a dashboard and a corrected timetable.

## What I found

- **Live trips outnumber scheduled trips.** On the routes I could audit there were 27,333 live trip starts against 20,738 scheduled starts, a ratio of 1.32.
  This needs no matching, so it is the number I trust most. It does not mean extra buses run: the feed issues new trip ids freely.
- **Of the arrivals I could grade with confidence, about a quarter were on time** (25.7%), and 45.5% were more than 5 minutes late. Only 10.5% of runs qualified,
  so this is a sample, not the network.
- **2,239 scheduled trips had no live trip start nearby.** I call them leads, not cancellations. For 92% of them some bus on the same route was seen within half an hour,
  and the number of buses in the feed fell by more than a third over the recording. Many of these are buses the feed does not carry.
- **The corrected timetable passes the MobilityData validator with 0 errors.** It retimes 9,323 trips. A first version added 65 warnings for impossibly fast legs; observed times that imply more than 60 km/h now keep the scheduled time.

## What I got wrong

1. **I assumed live trip ids would match the schedule.** They do not. Every live trip in the Delhi feed is flagged `ADDED` and carries its own id (like `2114_09_36_637`),
   never one from the timetable (like `1000_FULL_06_10`). My first matcher guessed trips from observed times and looked good on simulated data. On real data there was nothing to check it against, and it ignored the route and start time the feed does give. I rebuilt it around the feed's route and start time.
2. **I read `start_time` as the trip's scheduled start. It is closer to when the bus was first seen.** A bus first seen halfway along its route got matched to a trip
   that starts "now", and then looked 10 minutes early because it had already driven 10 minutes. This was the early bias: 48% of arrivals were early. Once I only trusted runs first
   seen near the terminus, the early share dropped to 26% and the median delay turned positive. That also cut the usable runs from 6,492 to about 2,000.
3. **My first ghost count was inflated, and I nearly shipped it.** I first counted a scheduled trip as a ghost when my matcher could not assign a bus to it: 7,769 ghosts, then 3,733 after
   narrowing the rules. 59% still had an unmatched bus on the same route at that time, which meant the matcher, not the buses, was missing. I redefined a ghost without the matcher: a scheduled
   trip with no live trip start within ten minutes (or half a headway), outside the gaps in my own recording. That gives 2,239, labelled as leads.
4. **I explained the oversupply of live trips as reissued ids, and mostly that was wrong.** Merging reissued ids on the same vehicle and route changed 163 of 34,834 blocks.
5. **I tuned for a number once.** My first drift check rejected pairs with a slope limit I invented; on real data it threw away half of the pairs. I dropped it and kept only the
   residual check. Since then I compared settings on evidence, not on a target figure.

## What I would do next

- **Record for several days,** including nights and weekends, so that no claim rests on one morning.
- **Find ground truth** for which trip a bus served (an operator log or a ticketing sample) so that matching accuracy can be measured instead of argued about.
- **Handle the 12,000 runs that did not snap:** keys that fit a different route, or that run backwards along their own route, probably have wrong route or direction labels in the feed.
- **Look at why a fifth of observed segment times are implausibly fast** (5,900 of 28,688), which points at snapping or stop-order problems.
- **Run the Docker and Redpanda paths,** which I wrote but never started.
