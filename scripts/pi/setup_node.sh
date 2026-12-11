#!/usr/bin/env bash
# Set up one Tessera sensor Pi, starting from a fresh Raspberry Pi OS Lite (Bookworm).
#
#   bash setup_node.sh adsb        # Pi + FlightAware Pro Stick Plus
#   bash setup_node.sh camera      # Pi + Raspberry Pi AI Camera
#   bash setup_node.sh remoteid    # Pi + ESP32-S3 plugged into its USB port
#   bash setup_node.sh acoustic    # a microphone, usually on the remoteid Pi as well
#
# Run it as the user "pi", not with sudo (it calls sudo itself where it has to). The
# service files assume user pi and /home/pi/tessera.
#
# It is safe to run again. Every step checks what is already there first. A second run
# also pulls the latest code and restarts the service.
#
# What it does: installs the apt packages the role needs, clones or updates the repo in
# ~/tessera, makes a Python virtual environment, writes a .env stub if there is none
# (no secrets), and installs and enables the role's systemd service.
#
# What it never does: install third-party software from GitHub (project rule in
# CLAUDE.md; for readsb it prints instructions instead). And nothing it sets up
# transmits: the sensors only listen, and the one thing a node sends is JSON to our own
# MQTT broker.

set -euo pipefail

REPO_URL="${TESSERA_REPO:-https://github.com/DanielIbraev/tessera.git}"
REPO_DIR="$HOME/tessera"

step() { echo; echo "==> $*"; }
info() { echo "    $*"; }
warn() { echo "  ! $*"; }

usage() {
  echo "usage: bash setup_node.sh adsb|camera|remoteid|acoustic" >&2
  exit 2
}


# ---- role-specific steps -------------------------------------------------------------

setup_adsb() {
  step "Checking for readsb (the decoder that turns the radio signal into aircraft.json)"
  if command -v readsb >/dev/null 2>&1 || systemctl cat readsb.service >/dev/null 2>&1; then
    info "readsb is installed"
  else
    HAVE_READSB=no
    cat <<'EOF'
  ! readsb is NOT installed, and this script will not install it.
    readsb is third-party software, maintained by wiedehopf on GitHub
    (github.com/wiedehopf/readsb). The usual way to install it is a script downloaded
    from GitHub. Project rule (CLAUDE.md): before installing any third-party repo or
    script from GitHub, stop and have it security-checked first. So:
      1. Send the readsb repo and its install script to whoever checks them for you.
      2. Once they are approved, install readsb yourself on this Pi.
      3. Check it hears planes:  ls -l /run/readsb/aircraft.json  (rewritten every second)
    Setup carries on. Until readsb runs, the bridge service just logs
    "no readable /run/readsb/aircraft.json yet" and keeps waiting.
EOF
  fi

  # The Pro Stick Plus is an RTL2832-based radio; lsusb lists it as "RTL2838 DVB-T".
  # (grep without -q, so lsusb is never cut off mid-write under pipefail.)
  if lsusb | grep -i 'RTL283' >/dev/null; then
    info "radio stick found on USB"
  else
    warn "no radio stick on USB yet. It goes in the Zero's data port (marked USB, not PWR),"
    warn "through a micro-USB OTG adapter."
  fi
}

setup_camera() {
  step "Camera config in nodes/camera/camera.json"
  if [ -f nodes/camera/camera.json ]; then
    info "already there; leaving it alone"
  else
    cp nodes/camera/camera.example.json nodes/camera/camera.json
    info "copied from camera.example.json. Set heading_deg and tilt_deg once the"
    info "camera is in its window (phone compass and level app, held against it)."
  fi
}

setup_remoteid() {
  step "Letting user pi read the ESP32's serial port (dialout group)"
  if id -nG pi | grep -w dialout >/dev/null; then
    info "pi is already in dialout"
  else
    sudo usermod -aG dialout pi
    # systemd looks up the groups each time it starts the service, so the service gets
    # dialout straight away. Your own login shell only gets it at the next login.
    info "added. Log out and back in before running the bridge by hand."
  fi

  # An ESP32-S3 on its native USB port shows up as /dev/ttyACM0. Boards with a separate
  # USB-to-serial chip show up as /dev/ttyUSB0 instead.
  local ports
  ports="$(ls /dev/ttyACM* /dev/ttyUSB* 2>/dev/null || true)"
  if [ -z "$ports" ]; then
    warn "no serial port yet. Plug the ESP32 into the Zero's data port (marked USB, not PWR)."
  else
    info "serial ports: $(echo "$ports" | tr '\n' ' ')"
    if [ ! -e /dev/ttyACM0 ]; then
      warn "no /dev/ttyACM0. Change --port in /etc/systemd/system/tessera-remoteid.service"
      warn "to the port above, then: sudo systemctl daemon-reload"
    fi
  fi
}


setup_acoustic() {
  step "Acoustic config in nodes/acoustic/acoustic.json"
  if [ -f nodes/acoustic/acoustic.json ]; then
    info "already there; leaving it alone"
  else
    cp nodes/acoustic/acoustic.example.json nodes/acoustic/acoustic.json
    info "copied from acoustic.example.json (set up for one INMP441 on the GPIO pins)"
  fi

  step "Microphone"
  if arecord -l 2>/dev/null | grep -q '^card'; then
    info "found a recording device:"
    arecord -l | grep '^card' | sed 's/^/      /'
  else
    # An I2S microphone (INMP441) on the GPIO pins needs the I2S bus switched on and a
    # sound card driver. Both come with Raspberry Pi OS; nothing is downloaded.
    local cfg=/boot/firmware/config.txt
    [ -f "$cfg" ] || cfg=/boot/config.txt
    if grep -q '^dtoverlay=googlevoicehat-soundcard' "$cfg"; then
      warn "the I2S overlay is on but no microphone shows up: check the wiring (docs/first-day.md)"
    else
      echo 'dtparam=i2s=on' | sudo tee -a "$cfg" >/dev/null
      echo 'dtoverlay=googlevoicehat-soundcard' | sudo tee -a "$cfg" >/dev/null
      info "switched on the I2S microphone in $cfg; it shows up after a reboot"
      need_reboot=yes
    fi
  fi
}


# ---- next steps, printed at the end ---------------------------------------------------

print_next_steps() {
  local role="$1" unit="$2" env_filled="$3" need_reboot="$4"

  step "Next steps for the $role Pi"
  if [ "$env_filled" = no ]; then
    info "- Edit $REPO_DIR/.env: MQTT_HOST is the laptop's Tailscale name or 100.x.y.z"
    info "  address. MQTT_USER and MQTT_PASSWORD come from the laptop's"
    info "  config/mosquitto/credentials.txt, TESSERA_NODE_KEY from"
    info "  python -m server.common.signing new-key <this Pi's sensor ids>."
  fi
  if ! command -v tailscale >/dev/null 2>&1; then
    info "- Install Tailscale and run: sudo tailscale up  (nodes/README.md step 3)"
  fi

  case "$role" in
    adsb)
      if [ "$HAVE_READSB" = no ]; then
        info "- Get readsb security-checked and install it (see the note above)."
      fi
      info "- Try the bridge by hand for a minute, without MQTT, then Ctrl+C:"
      info "    cd $REPO_DIR && .venv/bin/python -m nodes.adsb.bridge --no-mqtt --record /tmp/test.jsonl.gz"
      info "    zcat /tmp/test.jsonl.gz | head -3     # should show planes"
      ;;
    camera)
      info "- Set heading_deg and tilt_deg in nodes/camera/camera.json."
      if [ "$need_reboot" = yes ]; then
        info "- Reboot once so the AI Camera firmware loads: sudo reboot"
      fi
      info "- Prove the camera works with Raspberry Pi's own demo (stop our service first,"
      info "  only one program can use the camera at a time):"
      info "    sudo systemctl stop $unit"
      info "    rpicam-hello -t 10s -n --post-process-file /usr/share/rpi-camera-assets/imx500_mobilenet_ssd.json"
      info "    cd $REPO_DIR && .venv/bin/python -m nodes.camera.detect --config nodes/camera/camera.json --no-mqtt"
      info "  The last one prints about two lines a second, with \"detections\": [] for empty sky."
      ;;
    remoteid)
      info "- Plug the ESP32 into the Zero's data port and check: ls /dev/ttyACM*"
      info "- Try the bridge by hand, printing instead of publishing (Ctrl+C to stop; it"
      info "  only prints when a drone with Remote ID is nearby):"
      info "    sudo systemctl stop $unit     # only one program can read the port"
      info "    cd $REPO_DIR && .venv/bin/python -m nodes.remoteid.bridge --port /dev/ttyACM0 --no-mqtt"
      ;;
    acoustic)
      info "- Check the microphone is there: arecord -l"
      info "- Try the node by hand, printing instead of publishing (Ctrl+C to stop):"
      info "    sudo systemctl stop $unit     # only one program can use the mic"
      info "    cd $REPO_DIR && .venv/bin/python -m nodes.acoustic.listen --config nodes/acoustic/acoustic.json --no-mqtt"
      info "  It prints a line a second. Play a drone video's sound from your phone next to"
      info "  the mic: after two seconds the lines say \"drone\": true."
      ;;
  esac

  info "- Start (or restart) the service and watch its log:"
  info "    sudo systemctl restart $unit"
  info "    journalctl -u $unit -f"
  info "- On the laptop, with the broker running: python -m server.bench_test"
  info "  (docs/first-day.md has the whole day's checklist)"
}


# ---- main ----------------------------------------------------------------------------

# Everything is inside main(), so bash reads the whole script before running any of it.
# That keeps a "git pull" that updates this very file from confusing the running copy.
main() {
  local role="${1:-}"
  case "$role" in
    adsb|camera|remoteid|acoustic) ;;
    *) usage ;;
  esac
  local unit="tessera-$role.service"
  HAVE_READSB=yes

  step "Checking user and system"
  if [ "$(id -un)" != "pi" ]; then
    echo "Run this as the user pi, without sudo. The service files assume /home/pi/tessera." >&2
    exit 1
  fi
  if ! grep -q '^VERSION_CODENAME=bookworm' /etc/os-release 2>/dev/null; then
    warn "this was written for Raspberry Pi OS Bookworm; carrying on anyway"
  fi
  info "setting up the $role node in $REPO_DIR"

  # Packages from Raspberry Pi OS's own apt repositories only.
  local apt_packages=(git python3-venv)
  case "$role" in
    # usbutils: lsusb, to check the radio stick is plugged in.
    adsb)     apt_packages+=(usbutils) ;;
    # imx500-all: the AI Camera firmware and models. python3-picamera2 and numpy come
    # from apt because they are built to match each other on the Pi.
    camera)   apt_packages+=(imx500-all python3-picamera2 python3-numpy) ;;
    # Nothing extra: the bridge reads the serial port with Python's standard library.
    remoteid) ;;
    # alsa-utils: arecord, which hands the node the microphone's samples.
    acoustic) apt_packages+=(alsa-utils python3-numpy) ;;
  esac

  # The AI Camera firmware only loads after a reboot, so note if this is its first install.
  local need_reboot=no
  if [ "$role" = camera ] && ! dpkg -s imx500-all >/dev/null 2>&1; then
    need_reboot=yes
  fi

  step "Installing system packages (slow on a Pi Zero the first time; fine to leave it)"
  sudo apt-get update
  # The AI Camera docs ask for an up-to-date system before installing imx500-all, and a
  # fresh card wants its updates anyway. On later runs this is quick.
  sudo apt-get full-upgrade -y
  sudo apt-get install -y "${apt_packages[@]}"

  step "Getting the code into $REPO_DIR"
  if [ -d "$REPO_DIR/.git" ]; then
    # --ff-only: update only if it is a clean fast-forward. Never merge or overwrite
    # anything changed by hand on this Pi.
    git -C "$REPO_DIR" pull --ff-only \
      || warn "could not update (local changes or no network); using the code as it is"
  elif [ -d "$REPO_DIR" ]; then
    warn "$REPO_DIR exists but is not a git clone (copied by hand?); using it as it is"
  else
    git clone "$REPO_URL" "$REPO_DIR"
  fi
  cd "$REPO_DIR"

  step "Python virtual environment in $REPO_DIR/.venv"
  if [ -x .venv/bin/python ]; then
    info "already there"
  else
    # --system-site-packages: the venv can use apt's picamera2 and numpy (camera Pi).
    python3 -m venv --system-site-packages .venv
  fi
  # A node only needs paho-mqtt from pip. The full requirements.txt is for the laptop
  # server (scipy, FastAPI, TimescaleDB driver, ...). Its numpy would also be newer
  # than apt's and hide it, and picamera2 is built against apt's numpy.
  local paho
  paho="$(grep -E '^paho-mqtt' requirements.txt || echo paho-mqtt)"
  .venv/bin/pip install --quiet "$paho"
  info "installed $paho"

  step "MQTT settings in $REPO_DIR/.env"
  # The systemd services read /home/pi/tessera/.env (EnvironmentFile=). It is gitignored.
  if [ -f .env ]; then
    info "already there; leaving it alone"
  else
    cat > .env <<'EOF'
# Tessera node settings, read by the systemd service. Never commit this file.
# MQTT_HOST: the laptop's Tailscale name or 100.x.y.z address.
MQTT_HOST=CHANGE_ME
MQTT_PORT=1883
# This Pi's line from the laptop's config/mosquitto/credentials.txt (scripts/mqtt_setup.sh).
MQTT_USER=
MQTT_PASSWORD=
# With TLS (mqtt_setup.sh --tls): copy the laptop's config/mosquitto/certs/ca.crt here,
# set MQTT_PORT=8883 and point this at it.
MQTT_TLS_CA=
# This Pi's signing key, from: python -m server.common.signing new-key <its sensor ids>
TESSERA_NODE_KEY=
EOF
    chmod 600 .env  # only user pi can read it
    info "wrote a stub with no secrets in it"
  fi
  local env_filled=yes
  if grep -q '^MQTT_HOST=CHANGE_ME' .env; then
    env_filled=no
  fi

  case "$role" in
    adsb)     setup_adsb ;;
    camera)   setup_camera ;;
    remoteid) setup_remoteid ;;
    acoustic) setup_acoustic ;;
  esac

  step "Installing the systemd service $unit"
  sudo cp "nodes/$role/$unit" /etc/systemd/system/
  if [ "$role" = camera ] && [ -f config/camera_calibration.json ]; then
    # The server's calibration file has been copied to this Pi, so tell the service to
    # use it (the unit file's own comment explains this flag). Doing it here means a
    # re-run, which copies a fresh unit, keeps the calibration.
    sudo sed -i 's|--config nodes/camera/camera.json$|& --calibration config/camera_calibration.json|' \
      "/etc/systemd/system/$unit"
    if grep -q -- '--calibration' "/etc/systemd/system/$unit"; then
      info "using config/camera_calibration.json"
    else
      warn "found config/camera_calibration.json but could not add --calibration to the unit"
    fi
  fi
  sudo systemctl daemon-reload
  sudo systemctl enable "$unit"  # start at every boot
  if [ "$env_filled" = no ]; then
    info "not starting it yet: MQTT_HOST in .env is still CHANGE_ME"
  elif [ "$need_reboot" = yes ]; then
    info "not starting it yet: reboot first, and it starts by itself"
  else
    sudo systemctl restart "$unit"  # picks up any new code from the pull above
    info "started; logs: journalctl -u $unit -f"
  fi

  step "Quick checks"
  if [ "$(timedatectl show -p NTPSynchronized --value 2>/dev/null || true)" = yes ]; then
    info "clock is synchronized"
  else
    warn "clock is not synchronized yet. Every timestamp depends on it. Check: timedatectl"
  fi

  print_next_steps "$role" "$unit" "$env_filled" "$need_reboot"
}

main "$@"
