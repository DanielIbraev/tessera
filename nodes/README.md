# Sensor nodes

Each node is a Raspberry Pi Zero 2 W that listens, turns what it hears or sees into
small JSON messages, and publishes them to the Mosquitto broker on the laptop. Receive
only: nothing here ever transmits on the aircraft or drone frequencies.

| Node | Hardware | Script | Publishes on |
|------|----------|--------|--------------|
| ADS-B | FlightAware Pro Stick Plus + 1090 MHz antenna | `nodes/adsb/bridge.py` | `tessera/detections/adsb` |
| Camera | Raspberry Pi AI Camera (Sony IMX500) | `nodes/camera/detect.py` | `tessera/detections/camera` |
| Remote ID | ESP32-S3 on USB to a Pi (firmware in `nodes/remoteid/firmware`) | `nodes/remoteid/bridge.py` | `tessera/detections/remoteid` |
| Microphone | INMP441 I2S mic on the Remote ID Pi's pins (or a USB mic or mic array) | `nodes/acoustic/listen.py` | `tessera/detections/acoustic` |

`scripts/pi/setup_node.sh adsb|camera|remoteid|acoustic` does the steps below for you, and
[docs/first-day.md](../docs/first-day.md) is the checklist for the day the parts arrive.

## Before you mount anything

- Ask campus IT and facilities before mounting a node anywhere outside your own room
  (roofs, windows in shared spaces, outdoor poles). Also ask IT before putting a new
  device on the campus network.
- The camera only ever publishes bearings for airplane, bird and kite detections. It
  never saves or sends pictures, drops every "person" detection, and has no microphone.
- The microphone node never saves or sends audio. Each second becomes a few numbers
  (loudness, and for a drone its rotor pitch and direction), then the sound is dropped.
  A microphone near where people talk still worries people, so ask before mounting it,
  and say plainly what it does and doesn't keep.

## Steps for both Pis

1. **Flash the card.** In Raspberry Pi Imager pick Raspberry Pi OS Lite (64-bit). In
   the settings (gear icon) set:
   - hostname: `tessera-adsb` or `tessera-cam`
   - username `pi` and a strong password of your own (the service files assume `pi`)
   - your Wi-Fi network and country
   - enable SSH (public-key only if you can)
2. **Log in and update.**
   ```
   ssh pi@tessera-adsb.local
   sudo apt update && sudo apt full-upgrade -y
   timedatectl          # "System clock synchronized: yes" - timestamps depend on it
   ```
3. **Tailscale** (so the Pi can reach the laptop's broker from any network). Follow the
   Linux install steps on tailscale.com, then `sudo tailscale up` and approve the
   device in your Tailscale admin page.
4. **Get the code and a virtual environment.**
   ```
   sudo apt install -y git python3-venv
   git clone https://github.com/DanielIbraev/tessera.git /home/pi/tessera
   cd /home/pi/tessera
   python3 -m venv --system-site-packages .venv   # sees apt's picamera2 and numpy
   .venv/bin/pip install paho-mqtt
   ```
   The Pis don't need the full `requirements.txt` (that's for the laptop server).
5. **Point it at the broker.** Create `/home/pi/tessera/.env` (never commit it):
   ```
   MQTT_HOST=<laptop's Tailscale name or 100.x.y.z address>
   MQTT_PORT=8883                  # 1883 without TLS
   MQTT_USER=<this Pi's user, from config/mosquitto/credentials.txt on the laptop>
   MQTT_PASSWORD=<its password, same file>
   MQTT_TLS_CA=/home/pi/tessera/ca.crt   # a copy of the laptop's config/mosquitto/certs/ca.crt
   TESSERA_NODE_KEY=<from `python -m server.common.signing new-key <sensor ids>` on the laptop>
   ```
   The broker only accepts this Pi's user on its own sensor topics, and with keys on file
   the server refuses any detection without a valid signature. docs/first-day.md has the
   laptop side.

## ADS-B Pi

1. **Install readsb** (the decoder that turns the radio signal into aircraft.json).
   The usual way is a third-party install script from GitHub (wiedehopf/readsb). Do
   not run it yet: tell the project owner what it is and who maintains it, and have
   it security-checked first. Only run it once it has been approved.
2. Check readsb is hearing planes:
   ```
   ls -l /run/readsb/aircraft.json
   ```
3. Try the bridge by hand, printing nothing to MQTT:
   ```
   cd /home/pi/tessera
   .venv/bin/python -m nodes.adsb.bridge --no-mqtt --record /tmp/test.jsonl.gz
   ```
   Stop it with Ctrl+C after a minute and check `/tmp/test.jsonl.gz` has lines.
4. Install the service so it starts at boot and restarts if it crashes:
   ```
   sudo cp nodes/adsb/tessera-adsb.service /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable --now tessera-adsb
   journalctl -u tessera-adsb -f
   ```

## Camera Pi

1. **Install the AI Camera software** (from the Raspberry Pi AI Camera docs,
   raspberrypi.com/documentation/accessories/ai-camera.html). This installs the
   firmware and the network models in `/usr/share/imx500-models/`:
   ```
   sudo apt install -y imx500-all python3-picamera2
   sudo reboot
   ```
2. **Run the official demo first**, to prove the camera and model work before
   Tessera is involved. This is the docs' command; with a screen plugged in you see
   boxes drawn on the live picture. With no screen, add `-n` (no preview) and just
   check it runs for 10 seconds without errors:
   ```
   rpicam-hello -t 10s --post-process-file /usr/share/rpi-camera-assets/imx500_mobilenet_ssd.json
   ```
   The first time a model loads, the camera copies it onto the sensor. That can take
   a few minutes; later loads are faster because the camera board caches it.
   The Picamera2 examples (`git clone https://github.com/raspberrypi/picamera2-examples`,
   then `examples/imx500/imx500_object_detection_demo.py`) are what
   `nodes/camera/detect.py` is based on. They open a preview window, so they need a
   screen.
3. **Make your config.**
   ```
   cd /home/pi/tessera
   cp nodes/camera/camera.example.json nodes/camera/camera.json
   nano nodes/camera/camera.json
   ```
   Set `heading_deg` (compass direction the lens points) and `tilt_deg` (angle above
   the horizon) from a phone compass and level app held against the camera. These are
   rough. After the server's calibration tool runs, copy its
   `config/camera_calibration.json` to the same path on the Pi and add
   `--calibration config/camera_calibration.json` to the command.
4. Try it by hand, printing the messages instead of publishing:
   ```
   .venv/bin/python -m nodes.camera.detect --config nodes/camera/camera.json --no-mqtt
   ```
   You should see one line about twice a second, with `"detections": []` when the
   sky is empty.
5. Install the service:
   ```
   sudo cp nodes/camera/tessera-camera.service /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable --now tessera-camera
   journalctl -u tessera-camera -f
   ```

## Microphone (on the Remote ID Pi)

1. With the Pi off, wire the INMP441: VDD to pin 1 (3.3 V), GND to pin 6, L/R to pin 9
   (ground), SCK to pin 12 (GPIO 18), WS to pin 35 (GPIO 19), SD to pin 38 (GPIO 20).
   Keep the wires under 30 cm.
2. Switch on I2S and the sound card driver that comes with Raspberry Pi OS, then reboot:
   ```
   echo 'dtparam=i2s=on' | sudo tee -a /boot/firmware/config.txt
   echo 'dtoverlay=googlevoicehat-soundcard' | sudo tee -a /boot/firmware/config.txt
   sudo reboot
   ```
   `arecord -l` should then list a card. A USB microphone needs neither step.
3. `sudo apt install alsa-utils python3-numpy`, then
   `cp nodes/acoustic/acoustic.example.json nodes/acoustic/acoustic.json`. Its `_note`
   says what to change for a USB mic or a 4-mic array (which also gives direction).
4. Try it: `.venv/bin/python -m nodes.acoustic.listen --config nodes/acoustic/acoustic.json --no-mqtt`.
   One line a second; play a drone video's sound next to the mic and they turn to
   `"drone": true`.
5. Install the service:
   ```
   sudo cp nodes/acoustic/tessera-acoustic.service /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable --now tessera-acoustic
   journalctl -u tessera-acoustic -f
   ```

## Checking from the laptop

```
mosquitto_sub -h localhost -t 'tessera/detections/#' -v
```
