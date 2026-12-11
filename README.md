<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/brand/tessera-logo.svg">
  <img src="docs/brand/tessera-logo-black.svg" alt="Tessera" width="260">
</picture>

# Tessera

**An airspace picture that doesn't take aircraft at their word.** ADS-B and drone
Remote ID are unauthenticated broadcasts: anyone with a cheap radio can put a fake
aircraft on every receiver in range. Tessera checks each claimed position against
physics it can measure itself (signal strength vs range, a self-calibrated camera's
angle of arrival, movement, baro vs GPS altitude) and gives every track a probability
that it's genuine, with the reason shown to the operator. See
[RFC 001](docs/rfc-001-trust-layer.md).

The same distrust applies to its own sensors: every Pi signs its messages with its own
key, the broker has a password and an access list per Pi, and forged, replayed,
malformed or badly timed messages are refused and shown as alerts. Operators confirm or
dismiss alerts with a reason, in an append-only audit log that doubles as labels.
[docs/design.md](docs/design.md) is the one-page design and threat model, and
[docs/demo-script.md](docs/demo-script.md) a two-minute walkthrough.

The home site is Springfield College, where the sensors will be. Anyone can also click
**Site** and type a place to run the simulation there: the same traffic, spoofs and drones,
moved to that spot on the map.

Underneath: Raspberry Pi nodes around a college campus (an ADS-B receiver, an AI camera,
a Remote ID scanner, a microphone) feed one fusion engine that tracks every plane and
drone overhead on a live 3D map. Inspired by Anduril's Lattice, built on a student
budget of about $242 in parts. Receive only: nothing here transmits.

> Status: under construction. v1 target is January 15, 2027. The trust layer, camera
> self-calibration, tracker, live 3D map, public-feed recorder and both Pi scripts are
> built and tested on simulated and recorded data. Sensor hardware arrives next.
>
> New here? [Tessera, explained simply](docs/explained.md) covers what it does, where the
> sensors go and what the screen shows, without the math.

## Results so far (simulation)

Five simulated half-hour days over campus: 230 genuine aircraft, plus 70 software-injected
spoofs. Spoofs are fake data rows only; nothing transmits. Reproduce with
`python -m server.trust.evaluate --seeds 5`. Details in [docs/results](docs/results/README.md).

| | Phone-compass camera | Self-calibrated camera |
| --- | --- | --- |
| Camera bearing error (median) | 7.1° | **0.08°** |
| False alerts on genuine aircraft | 40 in 25 track-hours | **1 in 25 track-hours** |
| Loud ghost aircraft caught | 19 / 20 | **19 / 20**, median 17 s |
| Power-matched ghosts caught | 13 / 20 | 13 / 20, median 22 s |
| GPS drift caught (aircraft in camera view) | 11 / 15 | 10 / 15, median 72 s |
| Spoof detection AUC, all types | 0.78 | **0.88** |

![Camera calibration](docs/results/calibration.png)
![Trust score timeline](docs/results/trust_timeline.png)

The honest limits: attackers who know the checks and control their transmit power mostly
get through (3 to 8 of 30 caught per type; [adaptive.md](docs/results/adaptive.md)), and
GPS drift on an aircraft the camera never sees goes undetected (0 / 15),
because a single receiver can't tell where a real signal comes from; that needs a second
receiver site. And simulation numbers are an upper bound. The first run on real traffic
(10 minutes, 44 aircraft from a public feed, no signal strength and no camera) gave 693
false alerts per 100 track-hours, against 4 in simulation: the movement check doesn't
allow for timing errors in the feed. See [docs/results/real-traffic.md](docs/results/real-traffic.md).

## Why "Tessera"

A tessera is one tile of a mosaic (Latin, from Greek *tessares*, "four", for its four
corners). No single tile shows the picture. Each cheap sensor here is one tile; the
fused map is the mosaic.

## Architecture

```
Pi nodes (ADS-B, camera, Remote ID) --MQTT--> ingest --> TimescaleDB
                                                 |
                                              fusion (Kalman + Hungarian)
                                                 |
                                              trust layer (calibration + P(genuine))
                                                 |
                                       FastAPI WebSocket --> CesiumJS 3D map
```

## Quick start

```bash
cp .env.example .env        # fill in your own values
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python -m pytest            # about 260 tests, under a minute (CI runs them on every push)
```

See it run, no hardware needed, then open http://127.0.0.1:8000:

```bash
python -m server.run        # a simulated half hour over campus, with injected spoofs
python -m server.run --source replay --speed 4 \
    --file data/samples/adsb_lol_2026-12-10_sample.jsonl.gz   # 10 min of real traffic
```

With Docker running (Mosquitto + TimescaleDB, bound to localhost):

```bash
scripts/mqtt_setup.sh                # once: broker passwords and access list (see first-day.md)
docker compose up -d
python -m server.ingest.adsb_feed    # live planes from adsb.lol into MQTT
python -m server.ingest.to_db        # store everything in TimescaleDB
python -m server.run --source live
```

When the hardware arrives, follow [docs/first-day.md](docs/first-day.md): run
`bash scripts/pi/setup_node.sh adsb|camera|remoteid` on each Pi, then
`python -m server.bench_test` on the laptop before anything is mounted.

Put a free Cesium ion token in `.env` as `CESIUM_ION_TOKEN` for satellite imagery,
terrain and 3D buildings; without one the map uses dimmed OpenStreetMap tiles.

Once the sensors have recorded a day, calibrate from it:

```bash
python -m server.trust.cli calibrate-camera data/raw/day1.jsonl.gz
python -m server.trust.cli fit-rssi data/raw/day1.jsonl.gz
python -m server.trust.evaluate --seeds 5   # re-run the simulation study and figures
```

## Code map

| Path | What it does |
| --- | --- |
| `server/common/geo.py` | GPS coordinates to a local east-north-up frame in meters |
| `server/common/signing.py` | HMAC-SHA256 message signatures, one key per Pi; `new-key` makes one |
| `server/common/messages.py` | The message contract v1 as typed models, exported to `docs/schemas/` |
| `server/ingest/gate.py` | Every detection passes it first: contract, signature, replay, clock offset |
| `server/audit.py` | Operators' alert reviews, append-only; `labels` exports them as spoof/genuine |
| `scripts/mqtt_setup.sh` | Broker passwords, per-Pi access list and optional TLS certificates |
| `server/trust/camera.py` | Pinhole camera model with lens distortion: pixels to sky directions and back |
| `server/trust/calibrate.py` | Self-calibration: RANSAC alignment, then robust least squares, from ADS-B aircraft |
| `server/trust/evidence.py` | The physics checks: signal strength, kinematics, altitude, camera |
| `server/trust/engine.py` | Combines the checks into one P(genuine) per track, with alerts and "why" |
| `server/trust/sim.py` | Simulated campus airspace with injected ghost and GPS-drift spoofs |
| `server/trust/evaluate.py` | Runs the simulation, scores it, draws the figures |
| `server/trust/cli.py` | `calibrate-camera` and `fit-rssi` from a recording; writes the config files |
| `server/fusion/tracker.py` | Kalman filter per track + Hungarian assignment, written out in numpy |
| `server/fusion/threat.py` | Explainable 0-100 threat score: geofence, low and slow, loitering, no ID, low trust |
| `server/pipeline.py` | Tracker + trust + threat in one place; produces the map snapshot and alerts |
| `server/run.py` | Starts the pipeline and web map from the simulator, a recording, or live MQTT |
| `server/sessions.py` | Simulations anywhere: moves one simulated day to a visitor's place, one session each, capped and short-lived |
| `server/geocode.py` | Place search for the Site panel (OpenStreetMap Nominatim, rate-limited; coordinates parsed locally) |
| `server/playback.py` | Pausable data clock for the simulator and replays (1× to 30×) |
| `server/api/app.py` | FastAPI: serves the console, pushes snapshots over a WebSocket twice a second, track history and playback endpoints |
| `web/lib.js` | The console's pure helpers, unit-tested in Node (`tests/js`) |
| `web/` | The console: CesiumJS map, track list, inspector with trust and altitude history, event timeline. Every element is listed in [docs/interface.md](docs/interface.md) |
| `server/ingest/adsb_feed.py` | Polls the free adsb.lol / adsb.fi feeds; publishes to MQTT or records to file |
| `server/ingest/to_db.py` | MQTT to TimescaleDB in batches; exports back to JSON Lines |
| `server/ingest/sample.py` | Scrubs a recording for publishing (no military, nothing near Westover) |
| `nodes/adsb/bridge.py` | ADS-B Pi: readsb's aircraft.json to MQTT, keeping signal strength and accuracy fields |
| `nodes/camera/detect.py` | Camera Pi: on-sensor detections to sky bearings; never saves or sends images |
| `nodes/remoteid/firmware/` | ESP32-S3 firmware: listens for Remote ID over Bluetooth and Wi-Fi beacons and prints the raw bytes over USB. Never transmits |
| `nodes/remoteid/odid.py` | Decodes ASTM F3411 Remote ID messages (Basic ID and Location; operator messages are skipped) |
| `nodes/remoteid/bridge.py` | Remote ID Pi: the ESP32's USB output to MQTT detections; never decodes the pilot's position |
| `server/trust/sim_drones.py` | Four simulated drones with Remote ID bytes and camera sightings, including one fake broadcast |
| `server/trust/field_eval.py` | Scores a recording against a drone's own GPS flight log ([field-test plan](docs/field-test.md)) |
| `server/trust/real_eval.py` | Replays a real recording through the pipeline and counts false alerts per 100 track-hours |
| `server/bench_test.py` | Listens to every sensor for a minute and checks each message against the message rules, PASS/FAIL per sensor |
| `scripts/pi/setup_node.sh` | Sets up a sensor Pi (`adsb`, `camera` or `remoteid`): packages, code, venv, `.env` stub, systemd service. Safe to re-run |

## Rules this project follows

- Receive only. Nothing here transmits. Spoofed signals exist only as software-injected
  test data in recorded replays.
- The camera points at the sky, and frames are deleted after detection.
- Data sources are credited below and used under their terms.

## Data sources

- [adsb.lol](https://www.adsb.lol/) API, open data under the
  [ODbL 1.0](https://opendatacommons.org/licenses/odbl/1-0/). The sample recording in
  `data/samples` is derived from it and stays under the ODbL.
- [adsb.fi](https://adsb.fi/) open data API, non-commercial use (backup provider).
- Map tiles: [OpenStreetMap](https://www.openstreetmap.org/copyright) contributors (when no
  Cesium token is set), or [Cesium ion](https://cesium.com/) with a free community token.

Both ADS-B feeds are built from volunteers' receivers. airplanes.live, the provider in the
original plan, now requires an API key.

## License

MIT
