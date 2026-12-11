# Field test day: fly your own drone past the sensors and score it

The goal is one honest number set for a reviewer: when a real drone (yours) flies past
the sensors, how close, how fast and how continuously did Tessera track it, and did the
trust layer leave a genuine drone alone? The drone's own GPS flight log is the ground
truth. The scoring is one command at the end:

    .venv/bin/python -m server.trust.field_eval --recording data/raw/field-YYYY-MM-DD.jsonl.gz \
        --truth data/raw/flight-YYYY-MM-DD.csv --id-hint <your drone's serial> \
        --out docs/results/field-test.md

## Ground rules (read first)

- **Your own drone only**, registered as your local rules require, flown by you (or a
  licensed pilot) under the local rules for that airspace: altitude limit (120 m / 400 ft
  above ground in the US under Part 107 or the recreational rules), visual line of sight,
  no flying over people who aren't part of the test, and campus permission for the field.
  Check controlled airspace (B4UFLY or LAANC in the US) the day before and the morning of.
- **Remote ID on**: standard Remote ID built in, or a broadcast module. The test measures
  what the scanner hears, so it must be broadcasting as normal.
- **Receive only.** Tessera never transmits, jams, spoofs or interferes with anything,
  and nothing in this procedure changes that. The only things on the air are your
  drone's own normal signals.
- Never record anyone else's drone on purpose. If another aircraft shows up, that is fine
  (it is in the recording like any other traffic), but the score only uses your drone.
- The microphone never saves audio, only numbers (see CLAUDE.md), so recording a test is
  no different from normal running.

## Before you go

1. Set up `config/site.json` with the sensor positions you will actually use that day
   (measure each with a phone GPS, a few readings averaged). The scorer works out each
   sensor's view of the drone from these positions, so they matter as much as the log.
   Optional: give a sensor a `"range_m"` to say how far you expect it to see a small
   drone (defaults: Remote ID 1000 m, camera 300 m, microphone 400 m).
2. Calibrate the camera if you can (`python -m server.trust.cli calibrate-camera`, see
   docs/first-day.md). Uncalibrated, camera bearings carry the phone-compass error,
   which the report will show as a bearing bias.
3. Find your drone's **Remote ID serial** (in the app's Remote ID / about screen, or on
   the label). This is the `--id-hint`.
4. Find out how your drone saves a flight log and how to get it out as **CSV or GPX**:
   - DJI: the flight record (`.txt`) on the phone/controller. Convert it with a flight
     log viewer that exports CSV (for example the Airdata or Phantom Help log viewers;
     an upload service, so only upload your own logs). Use the columns for UTC time,
     latitude, longitude and altitude.
   - ArduPilot / PX4: the `.bin` / `.ulg` log; Mission Planner or QGroundControl, or
     `mavlogdump` / `ulog2csv`, export the GPS messages to CSV.
   - Anything that exports GPX works too (most apps can).
5. Make sure the laptop and every Pi keep good time: `timedatectl` should say
   `System clock synchronized: yes` (NTP). The drone's GPS clock is already exact UTC.
6. Charge everything; pack a tape measure and a notebook for the takeoff time and spot.

## Flight log format the scorer reads

CSV with a header row (names are case-insensitive; common aliases such as `timestamp`,
`latitude`, `longitude`, `altitude`, `ele` also work):

| column | meaning |
|---|---|
| `time` | UTC, as ISO-8601 (`2027-01-10T15:04:05.2Z`; no zone is read as UTC), or epoch seconds, or epoch milliseconds |
| `lat`, `lon` | degrees |
| `alt_m` | meters above the WGS84 ellipsoid (what Remote ID broadcasts) |
| `height_m` | optional: meters above the takeoff point, used only if there is no `alt_m` |

or GPX track points (`<trkpt lat lon><ele/><time/></trkpt>`).

Altitude is the one trap. Many logs give altitude **above sea level** (GPX `ele`
usually is), while Remote ID and Tessera use the **ellipsoid**. The difference is the
geoid height, about -28 m in western Massachusetts: pass `--alt-offset-m -28` (look up
the exact value for your field with a geoid calculator such as NOAA's or GeoidEval). If
the log only has height above takeoff, pass `--takeoff-alt-m` with the takeoff spot's
ellipsoid altitude (the default is the site origin's `alt_m`). If the vertical error in
the report is a steady 20 to 40 m, this is why.

## On the day

1. **Set up the sensors** where site.json says they are, and start the server and nodes
   as on a normal day (docs/first-day.md). Run `python -m server.bench_test` and check
   every sensor says PASS.
2. **Sync clocks.** Check the laptop and Pis are NTP-synchronized. Also do a visual sync
   mark: start the drone's motors (on the ground, props clear) and write down the laptop
   time to the second. If the log and the recording disagree later, this gives the
   offset for `--truth-offset-s`.
3. **Start recording** everything the system hears a few minutes before takeoff (so
   the sky's normal traffic is in it too), the same way as docs/first-day.md section 6:
   `caffeinate -i python -m server.ingest.to_db` in one terminal, and
   `python -m server.run --source live` in another to watch the map.
4. **Start the drone's flight log** (most drones log automatically from motor start).
5. **Fly the pattern** (all within line of sight and your altitude limit; pause a few
   seconds between legs; note each leg's start time in the notebook):
   - **Overflight of each sensor**: fly straight over each sensor in turn at about 30 m,
     at a steady walking-to-jogging speed (3 to 5 m/s). This checks bearings at every
     angle and the camera at high elevation.
   - **Range pass**: fly straight out from the sensors and back along one line at 30 to
     50 m height, as far as you can legally and safely keep it in sight. This finds the
     range at which each sensor loses it (and the Remote ID message rate falling off).
   - **Hover**: 60 seconds hovering about 100 m from the sensors, in the camera's view.
     This measures noise with the drone (nearly) still.
   - **Climb**: from the hover spot, a slow vertical climb from 20 m to your altitude
     limit and back down. This checks altitude/vertical error.
   - Land, stop motors.
6. A minute after landing, stop `to_db` and export the session's detections:
   `python -m server.ingest.to_db --export data/raw/field-YYYY-MM-DD.jsonl.gz --since YYYY-MM-DD`
   (the `--since` date/time just has to be before takeoff).
7. **Export** the drone's flight log to CSV or GPX (see above) and copy it next to the
   recording, e.g. `data/raw/flight-YYYY-MM-DD.csv`. Keep raw data out of git if it is
   over 5 MB (CLAUDE.md).

## Score it

    .venv/bin/python -m server.trust.field_eval \
        --recording data/raw/field-YYYY-MM-DD.jsonl.gz \
        --truth data/raw/flight-YYYY-MM-DD.csv \
        --id-hint <your drone's serial> \
        [--alt-offset-m -28] [--truth-offset-s 0] [--site config/site.json] \
        [--range camera=200] \
        --out docs/results/field-test.md

It prints the report and writes it to `--out`. Without `--id-hint` it picks the broadcast
ID most often on the track nearest the flight log.

**Check the clock first.** If the Remote ID position error is tens of meters and grows
with speed, the two clocks disagree: the median error divided by the drone's speed is
roughly the offset. Try `--truth-offset-s` values (seconds added to the log's times)
until the Remote ID error is smallest, and say in the write-up which offset you used
and why (the motor-start note from step 2 should agree).

## What the report contains

- **Summary**: a plain-English paragraph of the headline numbers.
- **Fused track**: horizontal and vertical error of the map's track against the log
  (median, 95th percentile, max); time from the drone first coming within any sensor's
  range to the first track; share of the flight (and of the time in range) with a live
  track; number of breaks and ID switches.
- **Trust**: the badge the track had (trusted / checking / suspect) as shares of the time
  on the map. The drone is genuine, so every trust alert on it is a false alert.
- **Per sensor**, only while the drone was within that sensor's range:
  Remote ID message rate and the raw broadcast position error; camera detection rate and
  bearing/elevation error (with the mean, which shows a compass bias); microphone
  detection rate, how often it said "drone" when the drone was out of range, and
  bearing error when it has a mic array.
- **How this was scored**: the ranges and rules used, so a reviewer can check them.
