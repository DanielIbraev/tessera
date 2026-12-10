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
  - nodes/camera: Pi Zero 2 W + Raspberry Pi AI Camera (IMX500), on-sensor detection
  - nodes/remoteid: ESP32-S3 scanning drone Remote ID (BLE + WiFi)
- server/ingest: adsb_feed.py (free public feed, until the Pis arrive), to_db.py
  (MQTT to TimescaleDB, schema.sql), sample.py (scrub a recording before publishing)
- server/fusion: tracker.py (numpy Kalman filter per track + Hungarian assignment with
  gating, replay_metrics for ID switches) and threat.py (explainable 0-100 score)
- server/pipeline.py ties tracker + trust + threat together; server/run.py starts it with
  the web map from `--source sim|replay|live`; server/sources.py feeds it
- server/trust: camera self-calibration and per-track trust score (see
  docs/rfc-001-trust-layer.md). camera.py (pinhole model), calibrate.py (RANSAC +
  least squares), evidence.py (the physics checks), engine.py (P(genuine) per track),
  sim.py + evaluate.py (simulated spoofs and scoring), cli.py (calibrate-camera and
  fit-rssi from a recording). Run `python -m pytest` and
  `python -m server.trust.evaluate` after changing any of it.
- server/api: FastAPI, pushes tracks to the browser over a WebSocket
- server/playback.py: pausable data clock for sim/replay (POST /api/playback)
- web: the console (CesiumJS map, track list, inspector, event timeline). Every element
  must be driven by data or do something; docs/interface.md lists them. Keep it in step.
- docs/brand: the logo (four tiles as a diamond, top one hollow) and wordmark
- config/site.json (gitignored; template site.example.json): origin, sensor positions,
  geofences. config/camera_calibration.json and rssi_model.json are written by the CLI.
- docs/explained.md is the plain-English guide; keep it in step with the code.
- server/copilot: (stretch) local LLM (Ollama) turns questions into read-only SQL

## Message rules
- Topics: tessera/detections/<sensor_type>, tessera/tracks, tessera/alerts
- Every detection is JSON with: sensor_id, sensor_type, ts (UTC, epoch ms), kind
  ("position" or "bearings"), plus optional id_hint (ICAO hex or Remote ID) and
  confidence (0-1)
- kind "position": lat, lon, alt_m (meters above the WGS84 ellipsoid)
- kind "bearings": one message per camera frame, sent even when empty (an empty frame
  is evidence too): width, height, and detections, a list of {u_px, v_px, bearing_deg,
  elevation_deg, confidence, label}. Pixels are the box center in that width x height.
- Public-feed detections use sensor_id "net-<provider>" and carry no rssi_dbfs (it's
  someone else's receiver)
- ADS-B detections also carry, when readsb reports them: rssi_dbfs, alt_baro_m,
  alt_geom_m, gs_mps, track_deg, nic, nac_p, sil. The trust layer needs these, so
  never drop them in the bridge.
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
