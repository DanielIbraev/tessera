# Tessera

Open-source airspace awareness from cheap sensors. Raspberry Pi nodes around a college
campus (an ADS-B receiver, an AI camera, a drone Remote ID scanner) feed one fusion
engine that tracks every plane and drone overhead on a live 3D map. Inspired by
Anduril's Lattice, built on a student budget of about $242 in parts.

What makes it different: a **trust layer**. ADS-B and Remote ID are unauthenticated
broadcasts, so Tessera checks every claimed position against independent physics
(signal strength vs range, the camera's angle of arrival, kinematics, altitude
consistency) and gives each track a probability that it's genuine. See
[RFC 001](docs/rfc-001-trust-layer.md).

> Status: under construction. v1 target is January 15, 2027. The trust layer and camera
> self-calibration are built and tested in simulation; sensor hardware arrives next.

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

The honest limits: GPS drift on an aircraft the camera never sees goes undetected (0 / 15),
because a single receiver can't tell where a real signal comes from; that needs a second
receiver site. And simulation numbers are an upper bound until the same evaluation runs on
recorded campus data with spoofs injected in software.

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
python -m pytest            # 27 tests, about 10 seconds
python -m server.trust.evaluate --seeds 5   # simulation + figures into docs/results
docker compose up -d        # Mosquitto + TimescaleDB, bound to localhost
```

## Code map

| Path | What it does |
| --- | --- |
| `server/common/geo.py` | GPS coordinates to a local east-north-up frame in meters |
| `server/trust/camera.py` | Pinhole camera model with lens distortion: pixels to sky directions and back |
| `server/trust/calibrate.py` | Self-calibration: RANSAC alignment, then robust least squares, from ADS-B aircraft |
| `server/trust/evidence.py` | The physics checks: signal strength, kinematics, altitude, camera |
| `server/trust/engine.py` | Combines the checks into one P(genuine) per track, with alerts and "why" |
| `server/trust/sim.py` | Simulated campus airspace with injected ghost and GPS-drift spoofs |
| `server/trust/evaluate.py` | Runs the simulation, scores it, draws the figures |

## Rules this project follows

- Receive only. Nothing here transmits. Spoofed signals exist only as software-injected
  test data in recorded replays.
- The camera points at the sky, and frames are deleted after detection.
- Data sources are credited below and used under their terms.

## Data sources

- [airplanes.live](https://airplanes.live/) API, non-commercial use.

## License

MIT
