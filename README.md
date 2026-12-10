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

> Status: under construction. v1 target is January 15, 2027.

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
docker compose up -d        # Mosquitto + TimescaleDB, bound to localhost
```

## Rules this project follows

- Receive only. Nothing here transmits. Spoofed signals exist only as software-injected
  test data in recorded replays.
- The camera points at the sky, and frames are deleted after detection.
- Data sources are credited below and used under their terms.

## Data sources

- [airplanes.live](https://airplanes.live/) API, non-commercial use.

## License

MIT
