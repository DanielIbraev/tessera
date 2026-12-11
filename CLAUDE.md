# Tessera

Tessera is a small, open-source multi-sensor airspace awareness system, inspired by
Anduril's Lattice. Built by Dan (finance + data science student). Cheap sensors on a
college campus feed one fusion engine that tracks planes and drones on a live 3D map,
and a trust layer checks every broadcast against physics before believing it.
Deadline: v1 shipped Jan 15, 2027.

Name: a tessera is one tile of a mosaic (Latin, from Greek tessares, "four", for its
four corners). Each cheap sensor is one tile; the fused picture is the mosaic.

## Architecture
- Sensor nodes publish detections to MQTT (Mosquitto on the laptop).
  - nodes/adsb: Pi Zero 2 W + FlightAware Pro Stick Plus running readsb
  - nodes/camera: Pi Zero 2 W + Raspberry Pi AI Camera (IMX500), on-sensor detection,
    plus motion.py (sky motion detection: small moving dots, label "motion", numpy only)
  - nodes/remoteid: ESP32-S3 scanning drone Remote ID (BLE + WiFi)
  - nodes/acoustic: INMP441 microphone on the Remote ID Pi. rotor.py finds a rotor's
    harmonic comb (and with a mic array its direction, GCC-PHAT); listen.py reads
    arecord and publishes. Never saves or sends audio, only numbers
- server/ingest: adsb_feed.py (free public feed, until the Pis arrive), to_db.py
  (MQTT to TimescaleDB, schema.sql), sample.py (scrub a recording before publishing),
  gate.py (every detection passes it first: message contract, signature, replay, clock;
  measures each sensor's clock offset; refusals become "intake" alerts)
- server/common/signing.py: HMAC-SHA256 signatures, one key per Pi (TESSERA_NODE_KEY on
  the node, config/node_keys.json on the server, both secret). bus.publish adds "v" and
  "sig" to detections. server/common/messages.py: the message contract as typed models
  (pydantic), exported to docs/schemas/detection.v1.schema.json; it uses bench_test's
  range tables and tests/test_intake.py checks the two agree. Change both together.
- Broker: config/mosquitto.conf needs scripts/mqtt_setup.sh run once (passwords, a per-Pi
  access list, optional TLS) into config/mosquitto/ (gitignored)
- server/audit.py: operators' alert reviews (ack/confirm/dismiss with a reason), appended
  to data/audit/*.jsonl, never edited; `labels` exports them as spoof/genuine labels
- server/fusion: tracker.py (numpy Kalman filter per track + Hungarian assignment with
  gating, replay_metrics for ID switches), threat.py (explainable 0-100 score) and
  triangulate.py (two calibrated cameras' lines of sight -> a position for no-ID objects;
  the first camera in site.json is the trust camera, others only find and triangulate)
- server/pipeline.py ties tracker + trust + threat together; server/run.py starts it with
  the web map from `--source sim|replay|live`; server/sources.py feeds it
- server/trust: camera self-calibration and per-track trust score (see
  docs/rfc-001-trust-layer.md). camera.py (pinhole model), calibrate.py (RANSAC +
  least squares), evidence.py (the physics checks), engine.py (P(genuine) per track),
  sim.py + evaluate.py (simulated spoofs and scoring), cli.py (calibrate-camera and
  fit-rssi from a recording). Run `python -m pytest` and
  `python -m server.trust.evaluate` after changing any of it.
- nodes/remoteid: firmware/ (ESP32 passive listener, prints raw Remote ID bytes as JSON
  lines over USB, and "wifi_drone" lines for beacons from a drone's own Wi-Fi network),
  odid.py (ASTM F3411 decoder), bridge.py (serial to MQTT). The sim adds
  four drones (server/trust/sim_drones.py), one of them a fake broadcast.
- server/trust/evaluate.py --adaptive: attackers who know the checks (sim.ADAPTIVE_KINDS:
  shadow_drift, consistent, replay), results in docs/results/adaptive.md. Off by default
  so the default results don't move.
- server/trust/field_eval.py: scores a recording against a drone's GPS flight log
  (docs/field-test.md is the day's plan).
- server/trust/real_eval.py: false alerts per 100 track-hours on a real recording
  (docs/results/real-traffic.md). server/bench_test.py: live PASS/FAIL per sensor;
  check_detection() is the message rules in code, so update it and
  tests/test_bench_test.py when the rules change.
- scripts/pi/setup_node.sh ROLE (adsb|camera|remoteid|acoustic): idempotent Pi setup; never
  installs third-party GitHub software. docs/first-day.md is the hardware-day checklist.
  Pis run Bookworm (Python 3.11): keep nodes/ and what it imports 3.11-compatible.
- server/api: FastAPI, pushes tracks to the browser over a WebSocket
- server/playback.py: pausable data clock for sim/replay (POST /api/playback)
- server/sessions.py: the home site (Springfield College, config "name") plus simulations
  anywhere: one simulated day built once, moved to a visitor's place (Site.moved_to keeps
  every ENU offset; relocate() moves the detections), each with its own pipeline and clock,
  capped (--max-sims, default 3), ended after 2 idle minutes, reviews kept in memory only.
  The API takes ?session=<id>. server/geocode.py: place search (Nominatim, 1 req/s, cached;
  "lat, lon" parsed locally)
- web: the console (CesiumJS map, track list, inspector, event timeline; intro.js is the
  start-up animation). The server stamps the page's file links with a version so browsers
  never mix old and new files. Every element must be driven by data or do something;
  docs/interface.md lists them. Keep it in step.
- docs/brand: the logo (four tiles as a diamond, top one hollow) and wordmark
- config/site.json (gitignored; template site.example.json): origin, sensor positions,
  geofences. config/camera_calibration.json and rssi_model.json are written by the CLI.
- docs/explained.md is the plain-English guide; keep it in step with the code.
- docs/design.md is the one-page design and threat model; docs/demo-script.md the demo.
- CI (.github/workflows/ci.yml): pytest (which runs tests/js through Node), the schema is
  current, evaluate reproduces docs/results/results.json (scripts/same_results.py, which
  allows last-digit float noise between machines), and the Pi code imports on 3.11.
  web/lib.js holds the console's pure helpers so they can be tested without a browser.
- server/copilot: (stretch) local LLM (Ollama) turns questions into read-only SQL

## Message rules
- Topics: tessera/detections/<sensor_type>, tessera/tracks, tessera/alerts
- Every detection is JSON with: sensor_id, sensor_type, ts (UTC, epoch ms), kind
  ("position", "bearings", "presence" or "sound"), plus optional id_hint (ICAO hex or Remote ID)
  and confidence (0-1). Also "v" (contract version, 1; missing means 1) and, from a node
  with a key, "sig" (server/common/signing.py). A breaking change gets a new version.
- kind "position": lat, lon, alt_m (meters above the WGS84 ellipsoid)
- kind "bearings": one message per camera frame, sent even when empty (an empty frame
  is evidence too): width, height, and detections, a list of {u_px, v_px, bearing_deg,
  elevation_deg, confidence, label}. Pixels are the box center in that width x height.
  Label "motion" is a moving dot from sky motion detection rather than a detector box.
- kind "presence" (Remote ID scanner only): a drone's own Wi-Fi network was heard, which
  says it's near but not where. id_hint "wifi-<address>", make (which rule matched), and
  rssi_dbm. No lat/lon/alt, and never the network name.
- kind "sound" (sensor_type "acoustic"): one message a second, sent even in silence:
  drone (true/false) and level_db (dBFS). When drone is true also confidence,
  fundamental_hz and harmonics, and bearing_deg with a mic array. No position, and
  never audio or a spectrum.
- Public-feed detections use sensor_id "net-<provider>" and carry no rssi_dbfs (it's
  someone else's receiver)
- ADS-B detections also carry, when readsb reports them: rssi_dbfs, alt_baro_m,
  alt_geom_m, gs_mps, track_deg, nic, nac_p, sil. The trust layer needs these, so
  never drop them in the bridge.
- Remote ID detections (sensor_type "remoteid", kind "position"): lat, lon, alt_m and
  id_hint (the serial or registration) are required; when known also alt_baro_m,
  alt_geom_m, height_m, height_ref, gs_mps, track_deg, vrate_mps, nac_p (0-12), ua_type,
  id_type, rssi_dbm, transport ("ble" or "wifi"), on_ground. Never any operator or pilot
  field.
- SI units everywhere (meters, m/s, degrees). Times in UTC.

## How to work with me
- I need to explain every part of this in interviews. After each change,
  explain what you did and why in plain English, in a few sentences.
- Keep it simple. Prefer small, readable Python over clever code.
- Write tests for the tracker and any math. Run them before saying you're done.
- Commit after each working step with a clear message. Never commit .env,
  tokens, keys or recorded data bigger than 5 MB.
- Before installing any third-party repo or script from GitHub, stop and tell
  me what it is and who maintains it, so I can have it security-checked first.
- Ask before deleting files or changing the database schema.
- Receive only. Spoofed or fake signals exist only as software-injected test data
  in recorded replays. Nothing in this repo ever transmits.

## Stack
Python 3.12+, paho-mqtt, scipy, numpy (Kalman filter written out by hand), FastAPI,
TimescaleDB (Postgres), Docker Compose, CesiumJS 1.148, Ollama (stretch).
