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
| ESP32 board | Listens for drone Remote ID broadcasts (Bluetooth and Wi-Fi) and passes the raw bytes over USB to a Pi, which decodes them | Drone ears |
| Microphone (INMP441, about $5) | Wired to the pins of the same Pi as the ESP32. Listens for the whine of drone propellers; only numbers leave the Pi, never the audio | Drone hearing |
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
| ESP32 + microphone (Pi 3) | A window within about 150 m of where drones fly, like the athletic fields | Remote ID and drone Wi-Fi reach a few hundred meters, a drone's sound about 300 m in quiet air and less in wind or traffic. The microphone has to be outside the glass: a closed window blocks most of the sound. Run its wires (keep them under 30 cm) through a window that's open a crack, or a vent, and put the mic under the sill or in a cup facing down, with a bit of foam over it against wind and rain. Keep it away from air conditioners, fans and busy roads, whose steady noise hides a drone. |
| Laptop | Anywhere | It has to be on and running to record. Later you can move the server to an always-on machine. |

In short:

- **Pi 1, the ears (ADS-B):** as high as you can get, with the widest view of the sky. It
  hears planes 50 to 150 km away, so it doesn't need to be near anything.
- **Pi 2, the eyes (camera):** a window that looks out over the patch of sky you care
  about. It can't do both jobs perfectly: for planes (and its self-calibration) aim at
  where they pass low; for drones it has to be within a few hundred meters of them. A
  window that faces the athletic fields with a flight path behind them does both.
- **Pi 3, drone ears and hearing (ESP32 + microphone):** close to where drones fly,
  within about 150 m, with the microphone outside the glass.
- **A second camera later:** 200 to 500 m from the first, watching the same sky from a
  different angle. Where their lines of sight cross is where a drone with no ID is. The
  two lines should meet at 20 degrees or more, or the crossing point is a guess.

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

## Drones and Remote ID

Since 2023 almost every drone flying in the US has to broadcast Remote ID: a short
message over Bluetooth or Wi-Fi, a few times a second, with its serial number, position,
height and speed. Phones can read it. Tessera's ESP32 listens for those messages and
nothing else. It never connects to anything and never sends a packet. Each message goes
over USB to a Pi as raw bytes. Python there decodes it (`nodes/remoteid/odid.py`, written
from the ASTM F3411 standard), pairs the serial number with the position, and publishes
it like any other detection.

The broadcast also includes where the pilot is standing. Tessera skips that part on
purpose: the project tracks aircraft, not people.

A drone is checked the same way as a plane. A broadcast saying "I'm at 60 m over the
athletic fields" should line up with what the camera sees. If the camera sees nothing
there, trust drops. That catches a fake Remote ID broadcast, which anyone can make with a
phone app. Drones get their own camera model (a drone is tiny, so the camera only spots
it within a few hundred meters) and skip the altitude cross-check, which compares a plane
with its neighbors and makes no sense for a drone at 60 m.

The simulator flies four drones: a survey drone mowing the lawn over the fields (Bluetooth,
real), a fixed-wing passing a kilometer east (Wi-Fi, real), a dark drone with no Remote ID
that only the camera and its own Wi-Fi give away, and a fake broadcast with no drone behind
it. The fake one is flagged about 19 seconds after it appears.

## Drones that don't broadcast

Drones under 250 g flown for fun don't have to send Remote ID, and those are exactly the
small ones. Four things catch them anyway, all receive-only, and all but the $5
microphone on the hardware Tessera already has.

**Drone Wi-Fi.** Many small and toy drones are flown from a phone over the drone's own
Wi-Fi network, and that network announces itself several times a second like any home
router. The ESP32 already listens to Wi-Fi for Remote ID, so it also checks each network
announcement: does the name start the way a drone maker names them out of the box (TELLO-,
Spark-, ANAFI-, WIFI-UFO and so on), or does the sender's address belong to a drone maker
(DJI, Parrot)? If so, it reports which rule matched and the drone's address, never the
network name and never anything from phones. Wi-Fi gives no position, only "within a few
hundred meters", so the console draws a dashed ring around the scanner and logs an alert.
It also hops between Wi-Fi channels 1, 6 and 11 now, spending half its time on channel 6,
where Remote ID usually is.

**Sky motion detection.** The camera's detector shrinks each frame to 320 x 320 pixels, so
a small drone 100 m away is about one pixel to it, too small to recognise. But against plain
sky, a dot that moves steadily stands out even at two or three pixels. The camera Pi now
also compares a small grey copy of each frame with the last few: changed pixels that form a
small blob, keep moving smoothly for three frames, and travel a few pixels become a
"moving dot" sighting. Everything below 4 degrees of elevation is ignored (trees,
buildings, people), and nothing is saved or sent except the dot's position. This pushes
the range for small drones from tens of meters to a few hundred.

**Two cameras.** One camera gives a direction, never a distance, so a dark drone is just
a line on the map. With a second calibrated camera a few hundred meters away, the server
finds where the two lines of sight cross and turns that into a real track with no ID,
which then moves on the map like any other aircraft. A pair only counts if both cameras saw
it within a second, the lines meet at a decent angle, and they pass within about 10 m of
each other (`server/fusion/triangulate.py`).

**Hearing them.** A spinning propeller makes a tone every time a blade passes (100 to
400 Hz for a small drone) plus a ladder of overtones at exactly 2, 3, 4 times that pitch.
Wind, cars and voices don't make that ladder, so it's a good fingerprint. A $5 microphone
on the Remote ID Pi listens, and once a second the Pi turns the last second of sound into
a spectrum, looks for at least three evenly spaced peaks, and sends one small message:
was a drone heard, how loud, and its pitch. It has to hear the ladder in two seconds out
of three before it says yes, and the steady hum of mains power (60 Hz and its overtones)
is ignored. The server waits until the sound has lasted five seconds, then raises an alert.
With a four-microphone array instead of one mic, the Pi also works out the direction:
the sound reaches each mic a fraction of a millisecond apart, and those delays point at
the drone. The alert then says whether a tracked aircraft is that way ("lines up with
TSRD...") or not ("may be a drone without Remote ID"). One microphone only says "near".
The audio itself is never saved or sent, only those few numbers
(`nodes/acoustic/rotor.py`). You can try it on any recording:
`python -m nodes.acoustic.listen --wav some-drone.wav --no-mqtt`.

What Tessera won't do: radar has to transmit, and the project only listens. Decoding a
drone's control link (such as DJI's own "DroneID") would need a wideband radio Tessera
doesn't have. And Remote ID's optional operator message (where the pilot is standing) is
skipped on purpose: Tessera tracks aircraft, not the people flying them.

## What you see on screen

When the page opens, the panels power on one after another and the map flies from the
whole Earth down to the site the sensors watch, the origin in `config/site.json`. Once the
Raspberry Pis are on campus and that file has campus coordinates, it lands on campus. It
takes about five seconds; Esc or the Skip button ends it early. To keep it smooth, the
animation starts while the map engine is still downloading, only uses effects the graphics
card handles on its own, and the heavier 3D buildings load after the camera lands.

The screen is one dark console in three columns with a strip along the bottom. Color only
ever means status: teal is trusted, amber is still checking, red is a suspected fake, gray
means the thing has no ID. Every element is either live data or a button that does
something; [docs/interface.md](interface.md) lists them all.

What makes something a "suspect": every plane starts at 95% likely real, and four checks
move that up or down as messages arrive. Signal strength: is it as loud as a plane that far
away should be? Movement: does it fly like a real aircraft? Altitude: do its two altitude
readings agree the way nearby planes' do? Camera: when it says it's in the camera's view,
does the camera see it? Below 10% it's flagged red as a suspected spoof (and stays red until
it climbs back above 50%, so it doesn't flicker), above 90% it's trusted, and in between it's
amber, still being checked. Click a suspect and the inspector
says, in a sentence, which check counted most against it. In the simulation the red ones
are fakes the simulator injects on purpose (Sim truth in the top bar shows which). On a
real recording of aircraft from a public feed, the same settings raised no false alarms in
3.75 hours of tracking (docs/results/real-traffic.md).

Top bar: the logo, where the data comes from (Simulation, Replay or Live), the data clock
in UTC, an Alerts counter that turns red when any plane is a suspect (click it to list
them), one chip per sensor showing whether it's alive and how many messages a second it
sends, how many milliseconds the last fusion step took with a one-minute sparkline, the
Privacy button, the unit
switch (feet and knots, or meters and km/h), and the connection light. Everything with a
number or a label uses one monospace font, the same on the map as in the panels.
Click a sensor chip to see its message rate over the last five minutes and, for the
camera, how well it calibrated itself.

Left column: the track list. The chips at the top (All, Suspect, Checking, Trusted, No ID,
In zone) show how many planes are in each group and filter the list when you click them.
Each row shows the status symbol, callsign, altitude, distance from campus and a threat
score from 0 to 100. Click a column header to sort by it.

Middle: the map.

- The ground under the planes is downloaded map imagery, never live. Without a Cesium ion
  token it is a flat, dimmed street map. With a free token in `.env` it becomes satellite
  imagery on real terrain with grey 3D buildings, and Layers gains a Photoreal 3D switch
  that swaps in Google's photorealistic 3D model of the area (it looks like Google Earth,
  but uses up the account's monthly allowance faster, so it starts off). The Raspberry Pis
  don't change the map: they supply the planes and drones drawn on top of it.

- Each plane is a chevron pointing where it's heading. Trusted planes are a solid teal
  chevron, planes still being checked are an amber outline, suspected fakes sit inside a
  red diamond, and anything without an ID sits inside a gray circle. Shape and color both
  carry the status, so it still reads for colorblind people.
- Behind each plane is its last minute of trail; in front, a thin line showing where it
  will be in a minute.
- Drones are a small quadcopter symbol in the same colors and frames.
- Planes that need attention carry a full label (callsign, altitude, speed); trusted ones
  show only the callsign, so the screen stays quiet until something matters.
- Rings around campus mark 2, 5, 10 and 20 nautical miles, with compass bearings on the
  outer ring.
- A jagged blue outline around each receiver shows how far it has actually heard
  something in each direction. It grows as the day goes on and shows where buildings or
  hills block the antenna.
- Click a plane and you also get a dashed circle (where the tracker thinks it really is)
  and dots where it will be in 15, 30, 45 and 60 seconds.
- The bottom right corner of the map shows the range and bearing from campus to wherever
  the mouse points, and a scale bar.
- The corners of the map turn red while any suspected fake is on screen.
- The blue wedge is the camera's field of view. A blue line from the camera means it sees
  a plane and matched it; an amber dashed line means it sees something no broadcast
  explains (a drone without Remote ID, a bird, or the real plane behind a faked position).
- An amber dashed ring around a sensor means it noticed a drone it can't place: 300 m
  for drone Wi-Fi, 400 m (with a label giving the rotor's pitch) for the microphone. With
  a microphone array an amber arrow points where the sound came from, and the scope shows
  the same direction as a solid amber line.
- The violet dashed box is a geofence. It lights up and shows a count when something is
  inside.
- Buttons on the right: back to campus, north-up, switch between 3D and flat 2D, and a
  Layers menu to turn any of the above on or off.

Right column, when nothing is selected: an overview of the whole picture.
- A radar-style scope: every track by distance and direction from campus, north up, with
  fading dots for where each one was over the last minute. Selecting a plane draws its
  range and bearing. The turning sweep is just for looks.
- Four headline numbers: how many tracks, what share are trusted, how long the server
  took to process the last update, and how many messages per second are coming in.
- A histogram of trust scores. A healthy sky piles up on the right.
- A side view: height against distance, with a line to where each track will be in a
  minute. Low, close and descending stands out.
- Messages per second over the last five minutes, and one row per sensor.
Click any panel's title to fold it away.

Right column when you click a plane: its altitude, speed, heading, climb rate and
distance; a chart of its trust score over the last five minutes; a bar for each trust
check; the threat reasons with the points each one adds; an altitude chart; and its
identity (squawk code, which sensors see it, which zones it's in). The trust bars are what
you point at in an interview. Bars to the right are evidence the plane is real, bars to the
left are evidence it's fake, so the system shows which measurements disagree instead of
just saying "fake". Follow keeps the map on that plane.

Bottom strip: the last fifteen minutes on a timeline. The top band shows how many planes
were trusted, checking, unidentified or suspect at each moment. Below it, one lane each
for spoofs, cleared alerts, zone entries and unknown objects, with a count per lane; each
spoof is a red bar that runs from when the plane was flagged until it was cleared, so you
can see how long it was suspect. The same alerts are listed on the right. Click
either to jump to that plane. In the simulator and in replays there's also Pause and a
speed control (1× up to 30×), and a Sim truth button that tags the planes that were the
injected fakes, so you can see what the system caught and what it missed.

Privacy mode (the Privacy button or the P key) is for screenshots and posts. It hides the
satellite map, 3D buildings, coordinates and zone names, so nobody can place the picture
on a map, and removes every plane within 10 km of Westover Air Reserve Base.

The logo is four square tiles arranged as a diamond, a small mosaic, with the top tile
left hollow: the one being checked. Files are in docs/brand.

## Simulating anywhere

The real sensors will be at Springfield College, so that's the home site: when the
hardware is up, it shows live data from campus. But anyone can also click Site in the top
bar, type a place (a city, an address or coordinates) and watch a simulation there.

The simulator doesn't know about latitude and longitude. It works in meters east, north
and up from the site, and only turns those into coordinates at the end. So moving it
somewhere else means keeping every offset the same and changing the starting point: the
same planes, spoofs and drones fly the same paths around the new place, at the same
heights above its ground (the map's terrain gives the ground height, so Denver works as
well as Springfield). The expensive parts, the simulated day, the camera calibration
and the signal model, are built once and reused, so a new place starts in under a second.

Each visitor's simulation is their own, with its own clock, so one person pausing doesn't
pause anyone else. It ends two minutes after they leave, at most three run at once, and
decisions made in them are kept in memory only, never in the real audit log. Typed
places are looked up with OpenStreetMap's free search service, at most once a second;
coordinates never leave the server.

## Keeping the sensors honest

The trust layer checks what aircraft claim. But the sensors themselves talk to the laptop
over Wi-Fi, and a system that believed any message on that network could be fooled
without going near a plane: someone on campus Wi-Fi would just send fake detections.
Four locks stop that.

1. **A password per Pi, and a list of what each may say.** The message hub (Mosquitto)
   refuses anyone without a password, and each Pi may only publish its own sensor's
   messages: the camera Pi can't pretend to be the ADS-B receiver. Only the laptop may
   publish tracks and alerts. `scripts/mqtt_setup.sh` makes all of it.
2. **Encryption.** With `--tls` the hub also speaks TLS, so nobody on the network can
   read or alter messages on the way. (Tailscale encrypts too; this doesn't rely on it.)
3. **A signature on every message.** Each Pi has its own secret key. It adds a
   signature to everything it sends, a fingerprint made from the message and the key
   (HMAC-SHA256). The server recomputes it with its copy of the key; change one digit of
   the message and the fingerprints no longer match. Without the key you can't make a
   valid one. A recorded message sent again later is caught too: the server remembers
   recent signatures and refuses timestamps more than two minutes from its own clock.
4. **A contract.** Every message must match version 1 of the message rules, written as
   typed models in `server/common/messages.py` and published as a JSON Schema in
   `docs/schemas/`. A message with a field out of range, or one that should never exist
   (a pilot's location, audio), is refused before the tracker sees it.

Refused messages don't vanish quietly: they show up as an orange "Intake" alert, so an
attack on the sensors is itself something the operator sees.

The same gate also watches each Pi's clock. Fusion lines up a camera frame and an
ADS-B position by their timestamps, so a Pi whose clock is one second off puts a jet
250 m from where it really was. The server compares each message's timestamp with
when it arrived; a sensor more than half a second off gets an orange outline and a
note saying to check its time sync.

## Testing it against a smarter attacker

The first spoofs were made by the same person who wrote the checks, which is like
grading your own exam. So there are now three attackers who know every check and fake
everything a single transmitter can: one shadows a real plane and slowly drifts away
from it, one invents a plane whose every number looks right and turns its power up and
down so the signal strength matches the distance it claims, and one replays a real
flight recorded minutes earlier. The honest result
([docs/results/adaptive.md](results/adaptive.md)): out of the camera's view they are
almost never caught, and in view the camera catches some. The movement and altitude
checks can't see them at all, and the faked signal strength even helps them. What would
close the gap is evidence one transmitter can't fake: the camera given its own alarm,
or a second receiver that times when each signal arrives and so finds where it really
comes from.

## Flying a real test

`python -m server.trust.field_eval` scores a recording against a drone's own GPS flight
log: how far the map's track was from where the drone really was, how long it took to
appear, how often it dropped out, whether the trust layer wrongly called it a spoof, and
for each sensor how often it saw the drone and how accurate it was.
[docs/field-test.md](field-test.md) is the plan for the day: your own drone, within the
rules, flying a fixed pattern past every sensor.

## Who decided what

An alert is a question for a person: is this a spoof or not? The inspector has a Review
section where the operator acknowledges an alert, confirms it, or dismisses it with a
reason (false alarm, duplicate, an exercise, known and expected). Each decision is
saved with the operator's name and the time, one line added to a file per day in
`data/audit/`, never edited. Two things come out of that:

- A record. Later you can see who looked at what, when, and why it was let go.
- Labels. A spoof alert dismissed as a false alarm is a real aircraft the trust layer
  got wrong; a confirmed one is a real spoof. `python -m server.audit labels` turns the
  decisions into a table, the first real-world answer key the trust layer has had.

The name is typed, not a login, so it records who said they decided, not proof of it.
A real deployment would put sign-in in front of the console.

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

Live, once Docker Desktop is installed (it runs the message hub and the database). The
hub won't start until it has passwords, so run the setup script once first (see
docs/first-day.md):

```bash
scripts/mqtt_setup.sh                    # add PI:TYPE pairs and --tls HOST when the Pis exist
docker compose up -d
python -m server.ingest.adsb_feed        # real planes from the public feed, until the Pis arrive
python -m server.run --source live
```

Then open http://127.0.0.1:8000. When the Pis arrive they publish to the same hub, and the
public feed can be switched off.

## When the parts arrive

[docs/first-day.md](first-day.md) is the checklist for hardware day. In short:

1. Flash the Pis, join them to Tailscale, and run `bash scripts/pi/setup_node.sh adsb`
   (or `camera`, or `remoteid` for the Pi the ESP32 plugs into). It installs what each one
   needs and sets up its service. Flash the ESP32 from `nodes/remoteid/firmware`.
2. ADS-B Pi: have the readsb installer security-checked, install it, then start the bridge
   service.
3. Camera Pi: run Raspberry Pi's own object detection demo first to prove the camera works,
   then start the detection service.
4. Before mounting anything, run `python -m server.bench_test` on the laptop. It listens
   for a minute and gives each sensor PASS or FAIL against the message rules.
5. Record a full day with everything running.
6. Run the two calibration commands on that recording. They work out exactly where the
   camera points and how loud planes sound at each distance to your antenna:
   ```bash
   python -m server.trust.cli calibrate-camera data/raw/day1.jsonl.gz
   python -m server.trust.cli fit-rssi data/raw/day1.jsonl.gz
   ```
7. Restart the server in live mode. The camera now counts toward trust, and the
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

All the software. None of it has touched the real hardware yet.

- The trust engine and camera self-calibration, tested on simulated days.
- The tracker, threat score and alerts.
- The live map.
- The public-feed recorder, the database writer, the replay tool and the calibration
  commands.
- Both Pi scripts, written against the official Raspberry Pi camera example.
- The Remote ID chain: ESP32 firmware (written but not yet compiled for the real board),
  the decoder and bridge, and four simulated drones.
- The drone finders that don't need Remote ID: sky motion detection on the camera,
  triangulation with a second camera, drone Wi-Fi, and the microphone, which the
  simulator includes too. All tested on synthetic data only.
- A setup script for each Pi and a bench test that checks every sensor's messages.
- A first evaluation on real traffic. It found a real problem: on public-feed data the
  movement check flags far too many genuine planes (about 693 false alerts per 100
  track-hours, against 4 in simulation), because it doesn't allow for timing errors in
  the feed. [docs/results/real-traffic.md](results/real-traffic.md) has the details.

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
