# First day with hardware

A checklist for the day the parts arrive. The goal is every sensor sending real data by
the evening. Everything here only listens. The one thing a Pi sends is JSON to your own
broker on the laptop.

There are three Pis: `tessera-adsb` (radio stick), `tessera-cam` (AI Camera) and
`tessera-rid` (ESP32 on USB, plus the microphone on its pins). `nodes/README.md` has the
manual version of every step.

## What to have on the desk

- [ ] The laptop, with Docker Desktop and Tailscale installed.
- [ ] One microSD card per Pi (16 GB or more) and a card reader.
- [ ] One good 5 V, 2.5 A micro-USB power supply per Pi. A weak phone charger makes a Pi
  with a radio stick reset at random.
- [ ] A micro-USB OTG adapter for the radio stick. The Pi Zero 2 W has two micro-USB
  ports. The one marked PWR only gives power. The one marked USB carries data, so
  the stick and the ESP32 plug in there.
- [ ] A USB data cable from the ESP32-S3 to that port. Charge-only cables don't work.
- [ ] A camera ribbon cable that fits the Zero's narrow camera connector. If the camera
  box has no narrow cable, you need a Pi Zero camera cable.
- [ ] The ESP32-S3, already flashed with the Remote ID scanner firmware.
- [ ] Optional, for hearing drones: an INMP441 I2S microphone board (about $5) and five
  female-to-female jumper wires, 20 cm or shorter. Plus a bit of foam (from a pair of
  headphones, or packing foam) as a windscreen.

## 1. Flash the SD cards

- [ ] In Raspberry Pi Imager pick Raspberry Pi OS Lite (64-bit), the Bookworm release.
- [ ] In its settings (gear icon) set the hostname (`tessera-adsb`, `tessera-cam` or
  `tessera-rid`), username `pi` with a strong password of your own (the services
  assume `pi`), your Wi-Fi network and country, and turn SSH on.
- [ ] Label each card.
- [ ] Connect the camera ribbon cable while the camera Pi is unplugged.

## 2. Get the laptop ready

- [ ] Start the broker and the database: `docker compose up -d`.
- [ ] Let the Pis reach the broker. Right now it only listens on the laptop itself. In
  `docker-compose.yml`, keep the localhost line and add one for the laptop's
  Tailscale address (`tailscale ip -4` prints it):
  ```yaml
      ports:
        - "127.0.0.1:1883:1883"
        - "100.x.y.z:1883:1883"
  ```
- [ ] Lock the broker (it refuses to start until this is done). One line per Pi, naming
  the sensor types it runs, and `--tls` with the laptop's Tailscale name for encryption:
  ```bash
  scripts/mqtt_setup.sh --tls laptop.your-tailnet.ts.net \
    tessera-adsb:adsb tessera-cam:camera tessera-rid:remoteid,acoustic
  ```
  It writes `config/mosquitto/` (gitignored): passwords, an access list (each Pi may only
  publish its own sensors' detections), certificates, and `credentials.txt` saying which
  user and password goes in which `.env`. Put the `tessera-server` line in the laptop's
  `.env`, then `docker compose up -d --force-recreate mqtt`.
- [ ] Make a signing key for each Pi, naming the sensor ids it runs:
  ```bash
  python -m server.common.signing new-key adsb-1
  python -m server.common.signing new-key cam-1
  python -m server.common.signing new-key rid-1 mic-1
  ```
  Each prints a `TESSERA_NODE_KEY=...` line for that Pi's `.env`. The keys are saved in
  `config/node_keys.json` (gitignored); once it exists the server refuses unsigned
  detections, and the console's Source shows SIGNED.
- [ ] Check it: `python -m server.bench_test --seconds 5`. It should connect and list
  every sensor as "sent nothing". That's expected before the Pis are up.

## 3. Set up each Pi

- [ ] Plug in the sensor, then power the Pi. From the laptop, in the tessera folder:
  ```bash
  scp scripts/pi/setup_node.sh pi@tessera-adsb.local:
  ssh pi@tessera-adsb.local
  bash setup_node.sh adsb
  ```
  Use `camera` on `tessera-cam` and `remoteid` on `tessera-rid`. The first run is
  slow on a Pi Zero. It is safe to run again; a second run updates the code and
  restarts the service.
- [ ] Do the next steps it prints at the end. On every Pi that means: install Tailscale
  and run `sudo tailscale up`, then fill in `~/tessera/.env`: the laptop's Tailscale
  name, this Pi's user and password from `credentials.txt`, its `TESSERA_NODE_KEY`, and
  for TLS `MQTT_PORT=8883` and `MQTT_TLS_CA` pointing at a copy of the laptop's
  `config/mosquitto/certs/ca.crt`. Then start the service:
  ```bash
  sudo systemctl restart tessera-adsb      # or tessera-camera, tessera-remoteid
  journalctl -u tessera-adsb -f            # its log; Ctrl+C to leave
  ```
- [ ] ADS-B Pi: the script does not install readsb. It is third-party software from
  GitHub, so have it security-checked first, then install it yourself. Then
  `ls -l /run/readsb/aircraft.json` should show a file that changes every second.
- [ ] Camera Pi: reboot once after the first run so the camera firmware loads. Then run
  Raspberry Pi's own demo, which the script prints. It proves the camera works
  before Tessera is involved.
- [ ] Remote ID Pi: `ls /dev/ttyACM*` should show `/dev/ttyACM0`. If you see
  `/dev/ttyUSB0` instead, the script tells you what to change.
- [ ] Microphone, on the Remote ID Pi. With the Pi off, wire the INMP441 to the header
  (pin 1 is the corner pin nearest the SD card slot; odd pins are on the inside row):

  | INMP441 | Pi pin | Pi name |
  | --- | --- | --- |
  | VDD | 1 | 3.3 V |
  | GND | 6 | Ground |
  | L/R | 9 | Ground (makes it the left channel) |
  | SCK | 12 | GPIO 18, I2S clock |
  | WS | 35 | GPIO 19, I2S word select |
  | SD | 38 | GPIO 20, I2S data in |

  Then run `bash setup_node.sh acoustic` on `tessera-rid` too. The first time it switches
  on the I2S microphone and asks for a reboot. After the reboot `arecord -l` should list a
  card. Run the node by hand as the script says and play a drone video's sound from your
  phone next to the mic: within two seconds the lines say `"drone": true`. This wiring
  and driver (`googlevoicehat-soundcard`, part of Raspberry Pi OS) haven't been tried on
  this project's hardware yet; if `arecord -l` shows nothing, check the wires first.

## 4. Bench test on the desk

Do this before anything goes up in a window or on a roof. A Pi on your desk is much
easier to fix.

- [ ] Put all three Pis on the desk, powered. Stand the antenna near a window so it hears
  some planes, and point the camera out of one.
- [ ] On the laptop: `python -m server.bench_test`. It listens for 60 seconds, checks
  every message against the message rules, and prints PASS or FAIL per sensor.
  Under each FAIL it says what was wrong.
- [ ] Fix and rerun until `adsb-1`, `cam-1` and (if you have the microphone) `mic-1`
  pass. The microphone sends a message every second, even in silence.
- [ ] `rid-1` only sends when a real drone with Remote ID flies nearby. On a quiet day it
  shows "sent nothing". Then just check `journalctl -u tessera-remoteid` shows no
  errors.

If the test says a timestamp is far behind or ahead, that Pi's clock is wrong. Run
`timedatectl` on it and wait for "System clock synchronized: yes". Once the server is
running live, each sensor's panel in the console shows its clock offset in
milliseconds (Intake); a chip outlined orange means a clock more than half a second off
or messages being refused.

## 5. Put the sensors in place

- [ ] Ask your RA, facilities or campus IT before mounting anything outside your own
  room or putting a new device on the campus network.
- [ ] Place them as `docs/explained.md` ("Where to put things") describes:
  - ADS-B Pi and antenna: the highest window you can use, facing the most open sky.
    Antenna straight up, close to the glass, away from metal frames. If you only hear
    planes in one direction, the glass may have a metal coating. Try another window.
  - Camera Pi: a window facing where planes pass low, a few km away. Tilt it 30 to 40
    degrees above the horizon. Keep the low winter sun out of the picture. Press the
    lens against the glass and cover the gap with black card.
  - ESP32, microphone and their Pi: a window within about 150 m of where drones fly,
    like the athletic fields. Remote ID usually reaches only a few hundred meters. The
    microphone must be outside the glass (a closed window blocks most sound): the Pi
    sits on the inside sill, the wires go through a window open a crack, and the mic
    hangs under the outside sill facing down, under its foam. Away from air conditioners,
    fans and roads.
  - Laptop: anywhere, as long as it stays on.
- [ ] Copy `config/site.example.json` to `config/site.json` and put in each sensor's
  real position, with the ids `adsb-1`, `cam-1`, `rid-1` and `mic-1` (the microphone's
  position is where the mic itself is; delete its line if you have no microphone). `alt_m` is height
  above the WGS84 ellipsoid. Around Springfield that is about 28 m less than the
  height above sea level a map shows.
- [ ] On the camera Pi, set `heading_deg` and `tilt_deg` in
  `~/tessera/nodes/camera/camera.json` from a phone compass and level app held
  against the camera. Put the same numbers in the camera entry of `site.json`.
  Then `sudo systemctl restart tessera-camera`.
- [ ] Run `python -m server.bench_test` again. What passed on the desk should still pass.

## 6. Record a full day

- [ ] Switch off the public feed (`server.ingest.adsb_feed`). Your own ADS-B Pi
  replaces it.
- [ ] Keep the laptop plugged in with the lid open, and store everything:
  ```bash
  caffeinate -i python -m server.ingest.to_db    # caffeinate keeps the Mac awake
  python -m server.run --source live             # second terminal, to watch the map
  ```
- [ ] The next day, export the recording. Use the date it started:
  ```bash
  python -m server.ingest.to_db --export data/raw/day1.jsonl.gz --since 2026-12-17
  ```
  `data/raw` is gitignored, so the recording stays on the laptop.

## 7. Calibrate

- [ ] Run the two calibration commands from the README:
  ```bash
  python -m server.trust.cli calibrate-camera data/raw/day1.jsonl.gz
  python -m server.trust.cli fit-rssi data/raw/day1.jsonl.gz
  ```
  The first works out exactly where the camera points and writes
  `config/camera_calibration.json`. The second learns how loud planes sound at each
  distance from your antenna and writes `config/rssi_model.json`.
- [ ] Send the calibration to the camera Pi and run its setup again. The script sees
  the file, adds `--calibration` to the service and restarts it:
  ```bash
  scp config/camera_calibration.json pi@tessera-cam.local:tessera/config/
  ssh -t pi@tessera-cam.local bash tessera/scripts/pi/setup_node.sh camera
  ```
- [ ] Restart the server: `python -m server.run --source live`. It should print
  "camera calibrated: True; signal model: yes". The camera now counts toward trust,
  and the signal-strength check is on.

## If something goes wrong

- `journalctl -u tessera-adsb -f` (or `tessera-camera`, `tessera-remoteid`) on the Pi
  shows what the node is doing.
- "MQTT broker not reachable" in that log: check `MQTT_HOST` in `~/tessera/.env`, and
  that `tailscale status` lists the laptop.
- Nothing arrives at all, but the logs look fine: check the broker password matches on
  both sides, and that the second ports line in `docker-compose.yml` has the laptop's
  current Tailscale address.
