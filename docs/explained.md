# Tessera, explained simply

## What it is

Planes announce where they are over the radio about twice a second. The system is called
ADS-B, and anyone with a $30 radio stick can hear it. Anyone with the wrong equipment can
also fake it, because the broadcasts aren't signed or encrypted.

Tessera listens to those announcements with cheap sensors on campus and puts every plane on
a 3D map in your browser. It also checks each announcement against things it can measure
for itself, and gives every plane a score for how likely it is to be real. A fake plane
ends up red on the map with an alert that says why.

It does four checks:

- Signal strength: a plane 50 km away should sound faint. A "plane" that claims to be 50 km
  away but sounds like it's next door is probably a transmitter nearby.
- Movement: real planes can't teleport or climb 5 km in a second.
- Altitude: every plane carries two altimeters (one from air pressure, one from GPS), and
  the gap between them is about the same for every plane in the area on a given day. A fake
  usually gets that gap wrong.
- Camera: when a plane flies through the patch of sky the camera watches, the camera should
  see something at exactly that spot. If it sees nothing, or sees it somewhere else, the
  plane loses trust.

## The parts

| Part | Job | Think of it as |
| --- | --- | --- |
| Pi 1 + radio stick + antenna | Hears plane broadcasts on 1090 MHz, and how loud each one is | The ears |
| Pi 2 + Raspberry Pi AI Camera | Watches one patch of sky; a chip inside the camera spots airplanes and reports only their pixel position, never the picture | The eyes |
| ESP32 board | Listens for drone Remote ID broadcasts (Bluetooth and Wi-Fi) | Drone ears |
| Your laptop | Runs the message hub, the database, the tracking and trust code, and the map | The brain |

All of them talk over Wi-Fi. Tailscale (free) puts them on one private network, so the Pis
can reach your laptop wherever it is on campus. Nothing in the project transmits on any
aircraft or drone frequency; it only listens.

## Where to put things

Ask your RA, facilities or campus IT before mounting anything outside your own room or
putting a new device on the campus network.

| Device | Where | Tips |
| --- | --- | --- |
| ADS-B Pi + antenna | The highest window you can use, facing the most open sky | Stand the antenna straight up, close to the glass and away from metal frames. Some modern windows have a metal coating that blocks radio; if you only hear planes in one direction, try another window. A top floor indoors can often hear planes 50 to 150 km out. |
| Camera Pi | A window facing where planes pass low, a few km away | Tilt it 30 to 40 degrees above the horizon. Keep the sun out of the picture: in winter it stays low in the southern sky (about 25 degrees up at noon), so a south-facing camera may need a steeper tilt or a slight turn east or west. A sun-path app on your phone shows its track from your window. Press the lens against the glass and cover the gap with black card, or room lights will reflect into it at night. |
| ESP32 | Any window near where drones would fly, like the athletic fields | It just needs USB power. Remote ID usually reaches only a few hundred meters. |
| Laptop | Anywhere | It has to be on and running to record. Later you can move the server to an always-on machine. |

To pick the camera window, record a day of planes first (no hardware needed, see below)
and look at where the low ones fly. Bradley airport is about 20 km south of Springfield,
so planes taking off from it or landing there are likely to be among the lowest nearby.

The Pis don't need to be near each other. The trust math only needs to know where each
one is, which goes in `config/site.json`. That file stays on your laptop and never goes to
GitHub, because it holds exact sensor locations.

## One plane's trip through the system

1. A plane 30 km away broadcasts "I'm N123AB, here, at 3,000 m, doing 450 km/h."
2. The radio Pi hears it, notes how loud it was, and sends a small JSON message to the
   laptop.
3. The tracker matches the message to the plane it's been following. It uses a Kalman
   filter: guess where the plane should be by now, then blend in the new report. This
   smooths out jitter and fills short gaps.
4. The trust engine runs the checks and updates the plane's score. Everyone starts at 95%
   and moves up or down with each piece of evidence.
5. If the plane crosses the camera's view, the camera either confirms it or doesn't.
6. The map moves the plane, colors it by trust, and raises an alert if the score drops
   under 10%.

All of this happens in under a second.

## What you see on screen

Top bar, left to right: the mode (SIM for the simulator, REPLAY for a recording, LIVE for
the real sensors), how many planes are being tracked, how many are suspected fakes,
messages per second, whether the camera is calibrated, whether the signal-strength check
is on, the clock (UTC), and a green dot when the map is connected.

The map:

- Each plane is a small airplane icon pointing where it's heading: green means trusted,
  yellow means still checking, red means suspected fake. Faded means no update for a while.
- Behind each plane is a trail of its last minute, plus a thin line down to the ground so
  you can judge height.
- The blue wedge on the ground is the camera's field of view.
- The yellow box is a geofence (for example the athletic fields). Anything entering it
  raises an alert.
- An orange dashed line from the camera means the camera sees something that no broadcast
  explains: a drone without Remote ID, a bird, or the real plane behind a faked position.

The right side:

- The track list, most interesting first. Each row shows the trust badge (✓ 98%, ? 80%,
  ! <1%), the callsign, type, altitude, speed and heading, and a small bar for the threat
  score (0 to 100). The threat score adds points for being inside the geofence, flying low
  and slow, circling, having no ID, or having low trust.
- The alerts feed, newest first: "TSR215 may be spoofed (1% genuine; signal strength -5.1,
  altitude -3.0)". Clicking an alert selects that plane.

Click any plane to open its card: altitude, speed, heading, climb rate, position accuracy,
and a "why" bar for each trust check. Bars to the right (blue) are evidence it's real, bars
to the left (orange) are evidence it's fake. This is what you point at in an interview:
the system doesn't just say "fake", it shows which measurements disagree.

In the simulator there's also an Answer key button. It labels which planes were the
injected fakes, so you can see what the system caught and what it missed.

## Three ways to run it

Simulation, no hardware and no accounts needed. A made-up half hour over campus with 14
injected fakes:

```bash
python -m server.run
```

Replay real planes recorded from the free adsb.lol feed, four times faster than real time:

```bash
python -m server.run --source replay --file data/samples/adsb_lol_2026-12-10_sample.jsonl.gz --speed 4
```

Live, once Docker Desktop is installed (it runs the message hub and the database):

```bash
docker compose up -d
python -m server.ingest.adsb_feed        # real planes from the public feed, until the Pis arrive
python -m server.run --source live
```

Then open http://127.0.0.1:8000. When the Pis arrive they publish to the same hub, and the
public feed can be switched off.

## When the parts arrive

1. Flash both Pis, join them to Tailscale, and copy the code over (`nodes/README.md` has
   the exact steps).
2. ADS-B Pi: have the readsb installer security-checked, install it, then start the bridge
   service.
3. Camera Pi: run Raspberry Pi's own object detection demo first to prove the camera works,
   then start the detection service.
4. Record a full day with both running.
5. Run the two calibration commands on that recording. They work out exactly where the
   camera points and how loud planes sound at each distance to your antenna:
   ```bash
   python -m server.trust.cli calibrate-camera data/raw/day1.jsonl.gz
   python -m server.trust.cli fit-rssi data/raw/day1.jsonl.gz
   ```
6. Restart the server in live mode. The camera now counts toward trust, and the
   signal-strength check is on.

## What the finished project looks like (January 15)

Physically it's small: two Pi boards in windows, a stick antenna, a palm-sized ESP32 and
your laptop. The demo is the map on a big screen showing real planes over campus in real
time, colored by trust. Next to it you show a recorded day with fake planes injected in
software, and the system catching them with the reasons spelled out. A results page has
the numbers: how accurately the camera calibrated itself, how many fakes it caught and how
fast, and how often it falsely flagged a real plane. The stretch goal is a box where you
type "which planes flew below 1,000 m today?" and get an answer from the database.

## What's already built (December 10)

Everything except the code that runs on the ESP32:

- The trust engine and camera self-calibration, tested on simulated days.
- The tracker, threat score and alerts.
- The live map.
- The public-feed recorder, the database writer, the replay tool and the calibration
  commands.
- Both Pi scripts. They're written against the official Raspberry Pi camera example but
  haven't touched real hardware yet.

## Words you'll hear

| Word | Meaning |
| --- | --- |
| ADS-B | The radio system planes use to broadcast their position, speed and ID |
| ICAO address | A plane's permanent 6-character radio ID, like a MAC address |
| Remote ID | The drone version of ADS-B, required in the US on drones that must be registered with the FAA |
| MQTT | A lightweight message hub: sensors post messages, the server subscribes |
| Kalman filter | Predict where something should be, then correct with each new measurement |
| Hungarian algorithm | Matches many reports to many tracks so the total mismatch is smallest |
| Gate | The "close enough" limit: a report too far from a track's prediction can't match it |
| RSSI | Received signal strength: how loud a broadcast sounded to our antenna |
| NACp / NIC | Numbers a plane sends saying how accurate and trustworthy its own GPS fix is |
| Ghost | A fake plane that doesn't exist |
| Drift | A real plane whose broadcast position has been pushed slowly off course |
| Calibration | Working out exactly where the camera points, by matching what it sees to where ADS-B says planes are |
| Geofence | A drawn area on the map that triggers an alert when something enters it |
