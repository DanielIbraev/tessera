# RFC 001: The trust layer

Status: implemented and tested in simulation (Dec 10, 2026); first false-alert check on real public-feed traffic done ([results](results/real-traffic.md)); evaluation on our own receiver pending hardware · Cost: $0 extra hardware

## The problem

The build plan treats ADS-B and Remote ID as ground truth. They aren't. Both are
unauthenticated radio broadcasts: there is no signature, so a $30 SDR can claim any
position, and GPS jamming makes honest aircraft report wrong positions too. The
tracker as planned will draw a fake aircraft on the map exactly as confidently as a
real one.

Tessera answers a harder question than "where is everything?": **which of these tracks
should I believe, and how sure am I?** It checks each broadcast against independent
physics that the broadcaster doesn't control.

## Part A: Self-calibrating camera (prerequisite)

The camera can only check ADS-B claims if its own geometry is right. The plan measures
heading and tilt with a phone compass, which is good to a few degrees at best.

Instead, treat the camera pose as unknowns and let honest aircraft calibrate it, the
way a navigator uses stars with a sextant:

1. Collect matched pairs: camera detection pixel (u, v) and the ADS-B position of the
   aircraft at the same instant, converted to the local East-North-Up frame.
2. Unknowns: heading, tilt, roll, and focal length (optionally one radial distortion
   term). Model: project the ENU position through the rotated pinhole camera.
3. Solve with `scipy.optimize.least_squares` and a robust loss (`loss="huber"`) so the
   occasional wrong match can't drag the answer.
4. Hold out 20% of pairs and report bearing error before and after calibration.

Result for the README and a post: "bearing error went from X° (phone compass) to Y°
(self-calibrated)."

## Part B: The trust score

Every track gets P(genuine), 0 to 1, built from independent checks. Each check produces
a log-likelihood ratio, and they add up over time (a sequential probability ratio test),
so evidence accumulates and one noisy reading can't flip a verdict.

| Check | Physics | What a spoof looks like |
| --- | --- | --- |
| Signal strength vs range | Received power falls about 20 dB per tenfold distance (free-space path loss). Fit `rssi = a - 20·log10(range) + offset_aircraft + noise` on a day of clean data. | A nearby transmitter claiming to be 40 km away is about 20 to 30 dB too loud. |
| Angle of arrival | The calibrated camera predicts where a claimed aircraft should appear. | A claimed aircraft inside the camera's useful range and field of view with no detection near its predicted bearing. |
| Kinematics | Reported ground speed and track should match the derivative of reported positions; accelerations stay within aircraft limits. | Teleports, impossible turns, velocity that disagrees with motion. |
| Altitude pair | Barometric and GPS (geometric) altitude differ by a smooth, locally shared offset. | One aircraft whose offset disagrees with every other aircraft nearby, which points at GPS spoofing. |
| Self-reported integrity | NIC, NACp and SIL fields drop when the aircraft's own GPS degrades. | A cluster of aircraft losing integrity together suggests jamming in that area. |

Known limits, to state honestly in the write-up: transponder power varies across
aircraft classes (several dB), antennas and multipath add noise, so signal strength
alone is weak evidence. The camera only helps for aircraft close and low enough to
detect, in daylight. That's why the checks are combined rather than trusted alone.

The map shows a trust badge per track, and an alert fires when P(genuine) drops below
a threshold.

## Evaluation (receive only)

Nothing is ever transmitted. Spoofs exist only as software-injected rows in recorded
replays:

1. **Ghost aircraft**: a fake ICAO at a plausible position, with signal strength
   generated as if from a transmitter 1 to 3 km away.
2. **GPS drift**: a real aircraft's reported position walked slowly off its true path.
3. **False Remote ID**: a drone claiming a location away from where it is.

Report: ROC curve and AUC, median seconds-to-flag, and false alarms per hour on clean
replay. Publish the recorded day plus the injection script under `data/benchmark/` as
an open benchmark, so anyone can test their own detector on it.

## Where it fits in the schedule

- Week 4: Part A replaces the manual heading correction. Log matched pairs from day one
  of the camera node.
- Week 5: Part B replaces the LLM copilot, which the plan already marks as first to cut.
  The copilot moves to a stretch goal.
- The bridge must keep rssi, nic, nac_p, sil, alt_baro and alt_geom from readsb's
  aircraft.json (see the message rules in CLAUDE.md).

## Why this one

It costs nothing, uses the data the plan already collects, and leans on the skills a
finance and data science student already has: calibration by least squares, likelihood
ratios, sequential testing and ROC analysis are the same tools as fraud detection. It
also turns one measured result into three (calibration error, spoof detection AUC,
time to flag), and it's a question the defense world cares about: GPS spoofing and
jamming of real aircraft are a live problem.

## Implementation notes (Dec 10, 2026)

What changed from the plan above while building it, and why:

- **Calibration starts with RANSAC.** With the aim 7° off, the nearest aircraft to a
  detection is often the wrong one, so plain least squares converged to 3° instead of
  0.1°. Now two random detection/aircraft pairs propose a rotation (Wahba's problem, solved
  by SVD), the rotation most pairs agree with wins, and least squares refines it.
- **Rotation, not angles, inside the solver.** Calibration solves for a small correction
  rotation, so a camera pointing nearly straight up (where heading and roll blur together)
  still calibrates. Tested at 88° tilt.
- **The signal-strength offset is anchored.** Each aircraft's personal offset is modeled
  as mean-reverting (Ornstein-Uhlenbeck) rather than free to drift, so a ghost 25 dB too
  loud can't slowly "learn" its way back to looking normal.
- **Checks a spoofer can pass only lower trust.** Kinematics and the altitude check
  return 0 when consistent: a careful spoofer is consistent too, so consistency proves
  little. Signal strength and the camera can raise trust, because those are hard to fake.
- **The camera uses the actual angle, not hit-or-miss.** A real aircraft seen 9° away from
  where it claims to be is strong evidence of a false position. Detections that other
  trusted tracks explain are set aside first.
- **Clipped log-odds (CUSUM-style).** Trust is capped at P = 0.993, so a long honest
  history can't hide a spoof that starts mid-flight.

## Changes after the first real traffic (Dec 10, 2026)

Ten minutes of real public-feed traffic raised 26 false alerts in 3.75 track-hours, where
the simulation predicted about 4 per 100 track-hours. Three fixes brought it to 0 (95%
interval 0 to 98 per 100 track-hours) with the simulated spoof results unchanged:

- **Kinematics allows for clock error.** Expected scatter now includes speed times the
  timing error between two messages: 0.3 s for public feeds (measured on the recording:
  1 pair in 10 was off by more than 0.47 s) and 0.1 s for our own receiver (assumed until
  measured). The simulator had perfect timestamps, so this never showed up there.
- **Unknown accuracy gives no movement evidence.** A pair where either message has NACp 0
  or none (MLAT, radar relays, old transponders) is skipped instead of being held to 12 m.
- **The altitude check doesn't extrapolate.** Outside the neighbors' altitude range plus
  500 m it gives no evidence. Every real altitude penalty had come from extending a line
  fitted on low traffic up to an airliner.

Not changed: penalties are still permanent when only penalize-only checks run, as on a
public feed. Letting evidence fade was tested and lost one simulated power-matched ghost
without a measurable gain on the 10-minute recording. That needs hours of real data to
judge.

Simulation results are in [docs/results](results/README.md); real traffic in
[real-traffic.md](results/real-traffic.md).
