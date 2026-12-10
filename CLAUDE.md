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
- server/ingest: subscribes to MQTT, writes every detection to TimescaleDB
- server/fusion: Kalman filter per track + Hungarian assignment with gating
- server/trust: camera self-calibration and per-track trust score (see
  docs/rfc-001-trust-layer.md). camera.py (pinhole model), calibrate.py (RANSAC +
  least squares), evidence.py (the physics checks), engine.py (P(genuine) per track),
  sim.py + evaluate.py (simulated spoofs and scoring). Run `python -m pytest` and
  `python -m server.trust.evaluate` after changing any of it.
- server/api: FastAPI, pushes tracks to the browser over a WebSocket
- web: CesiumJS map with tracks, trails, sidebar, geofences, alerts, trust badges
- server/copilot: (stretch) local LLM (Ollama) turns questions into read-only SQL

## Message rules
- Topics: tessera/detections/<sensor_type>, tessera/tracks, tessera/alerts
- Every detection is JSON with: sensor_id, sensor_type, ts (UTC, epoch ms),
  kind ("position" or "bearing"), then lat/lon/alt_m or bearing_deg/elevation_deg,
  plus optional id_hint (ICAO hex or Remote ID) and confidence (0-1)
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
Python 3.12+, paho-mqtt, filterpy, scipy, numpy, FastAPI, TimescaleDB (Postgres),
Docker Compose, CesiumJS, Ollama (stretch).
