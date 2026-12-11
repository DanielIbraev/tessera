# The console, element by element

Every element on the screen is either driven by real data or does something when you use
it. If you can't find an element in this table, it shouldn't be on the screen. Data comes
from the snapshot the server pushes over the WebSocket twice a second (`/ws`), unless the
row names a REST endpoint.

Colors mean status and nothing else: teal is trusted, amber is checking, red is suspected
spoof, gray is no ID, blue is a sensor, violet is a zone. Status is also carried by shape,
so it never rests on color alone:

| Status | Rule (P = trust engine's probability the track is genuine) | Symbol |
| --- | --- | --- |
| Trusted | P of 90% or more | filled chevron |
| Checking | P between 10% and 90% | outlined chevron |
| Suspect | P under 10%, or the trust engine raised an alert | chevron inside a diamond |
| No ID | no broadcast ID, so nothing to check (camera-only or anonymous) | chevron inside a circle |

## Start-up sequence (web/intro.js)

About five seconds of decoration each time the page opens, then gone. It's skipped
entirely when the system asks for reduced motion. It starts before the 4 MB map engine
has downloaded, every animation moves only transform and opacity (so the graphics card
draws it without redrawing the page), the map uses coarser tiles while flying, and the
grey 3D buildings load only once the camera has landed.

| Element | Driven by | What using it does |
| --- | --- | --- |
| Panel power-on | the panels' order on screen | nothing. The top bar drops in left to right, then each panel opens from a thin bright line, flickers once, a scan line sweeps it, its frame glows, and its title decodes from random characters |
| Fly-in | the site origin from the site config | nothing. The map starts on the whole Earth and flies down to the site the sensors watch |
| Fly-in HUD | while the map engine loads, "Loading map engine"; then the number of sensors and sensor types in the site config, the point under the reticle and the camera height, live | nothing. Ends with "Site acquired" and a ping at the site. The coordinates read "position hidden" in privacy mode |
| Skip button | nothing | ends the sequence and jumps to the site view (also Esc). Dragging or scrolling the map during the fly-in also stops it where it is |

## Effects while running

Short effects, each set off by a change in the data, never on a loop of its own (apart
from the scope's sweep and site pulse). Like the start-up sequence they move only
transform and opacity and are off when the system asks for reduced motion.

| Effect | Set off by |
| --- | --- |
| Contact ping | a track that wasn't on the scope a moment ago appears on it: a ring in its status color opens where it appeared. Changing range or units doesn't count |
| Target lock | a track turns Suspect: corner brackets close in on its data block, flicker once and fade |
| Alert blink | the Suspect count in the top bar goes up: a red frame flashes over the segment |
| Inspector acquire | a new track or sensor is selected: the inspector's frame glows and one scan line runs down it |
| New event row | a new alert reaches the event log: the row slides in with a short highlight (only rows that arrived since the last update, never on page load) |
| Live spoof glow | an open spoof episode on the event timeline pulses at its live end |

## Top bar

| Element | What drives it | What it does |
| --- | --- | --- |
| Logo | static, with the subtitle "Airspace picture" | nothing |
| Site | the site's `name` (config/site.json; Springfield College) or, in a simulation elsewhere, the place picked | click opens the Site panel |
| Site panel | what this picture is (the home site and its source, or "Simulation at ..."). A search box: an address, a place or "lat, lon", looked up with `GET /api/geocode` (OpenStreetMap Nominatim; coordinates are read by the server itself), up to five matches with their coordinates. "Simulate at the map centre". In a simulation, "Back to Springfield College" | a match or the map centre starts a simulation there (`POST /api/sim`) on a page of its own, `/?sim=lat,lon,ground&name=`, which can be shared. The ground height comes from the map's terrain. Esc or a click outside closes it |
| Source | `mode` from `/api/config`: Simulation, Replay or Live, with a dot that pulses while data is flowing in sim and live. Live only, a badge from snapshot `intake.signed`: SIGNED (green) when only messages signed with a sensor's own key are accepted, UNSIGNED (orange) when there are no keys on file | hover explains the badge |
| Data time · UTC | snapshot `ts`, in UTC | nothing. It freezes when playback is paused |
| Alerts | snapshot tracks whose status is Suspect (after privacy masks), or "clear". The segment turns red with a pulsing underline while it's above zero | click sets the track list's filter to Suspect |
| Sensor chips | snapshot `sensors`: one chip per sensor with status dot and messages per second over the last 30 s. Live means a message in the last 10 s, stale under 60 s, offline after that, "not heard" if never. Outlined orange when snapshot `intake` says its clock is more than 0.5 s off or some of its messages were refused | click opens that sensor in the inspector |
| Fusion | snapshot `stats.fusion_ms`: how long the server took for the last update (tracker, trust checks, threat scores and building the snapshot), and a sparkline of the last minute of updates since the page opened. Turns amber past 250 ms, half the budget | nothing. If it climbs toward 500 ms the server can't keep up with two updates a second |
| Privacy | your choice (also the `P` key) | privacy mode for screenshots and posts: hides the basemap, 3D buildings, coordinates and zone names, and drops every aircraft within 10 km of the places in `privacy_masks` from `/api/config` (Westover ARB) from the map, list, profile and events |
| Sim truth | only shown in Simulation | toggles a FAKE tag on the injected spoofs, from `/api/answer-key`, so you can check what the trust layer caught |
| FT · KT / M · KM/H | your choice, saved in the browser | switches every altitude, speed, range and the range rings |
| Connection | WebSocket state | nothing. Says Offline and retries every 2 s if the link drops |

## Track list (left)

| Element | What drives it | What it does |
| --- | --- | --- |
| Count | tracks shown / all tracks | nothing |
| Search | your text, matched against callsign, ICAO hex and aircraft type | filters the list. Press `/` to jump here |
| Filter chips | count of tracks in each status, plus In zone (inside any geofence). They double as the legend | click to show only that group |
| Column headers | Track, Alt, Rng (range from the site), Threat | click to sort; click again to flip the order |
| Row | glyph (a quadcopter for Remote ID drones), callsign or Remote ID serial, ICAO or type, altitude, range, threat bar and score (0 to 100) | hover highlights it on the map; click selects it. Arrow keys move the selection |

## Map (center)

| Element | What drives it | What it does |
| --- | --- | --- |
| Aircraft symbol | position, heading and status of each track, moved forward smoothly between snapshots | hover shows callsign, altitude and speed; click selects |
| Drone symbol | tracks heard over Remote ID (`drone` in the snapshot): a quadcopter seen from above in the status color, inside the same diamond or circle frames. It doesn't turn, since a multirotor's heading says little | same as the aircraft symbol |
| Selection brackets | the selected track | nothing |
| Data block | an HTML label tied to its symbol by a thin leader line, the way radar displays draw them. The full block (callsign, trust, altitude, ground speed, a climb or descent arrow) for anything that isn't trusted and for the hovered or selected track; just the callsign for trusted traffic. Each block takes one of four corners around its symbol and keeps it while it fits, so labels don't jump or cover each other | hover highlights the track; click selects it. Toggle with Labels in Layers |
| Trail | the track's last 60 s | toggle in Layers |
| Heading line | where the aircraft will be in 60 s at its current speed and heading | toggle in Layers |
| Drop line (3D only) | the selected track's height above the ground | nothing |
| 2σ circle | the selected track's `sigma_m`: the tracker is about 86% sure the aircraft is inside it | nothing |
| Prediction dots | where the selected track will be in 15, 30, 45 and 60 s if it holds course and speed | nothing |
| Range rings | distance from the site origin: 2, 5, 10, 20 nm (or 5, 10, 20, 40 km) | toggle in Layers |
| Compass | ticks every 10° on the outer ring, labelled every 30°, so a bearing reads straight off the map | toggles with the rings |
| Observed coverage | snapshot `sensors[].reach_m`: for each receiver, the farthest report it has actually heard in each 10° slice, labelled with the maximum. Real range depends on antenna, terrain and buildings, so it's measured, not assumed. Public feeds are left out | toggle in Layers |
| Sensor marker | sensor positions from `config/site.json` | click opens that sensor |
| Camera wedge | the camera's calibrated aim and field of view | toggle in Layers |
| Blue ray | the camera saw something and matched it to a track; the ray ends at that track | nothing |
| Amber dashed ray | the camera saw something no broadcast explains. A camera measures direction, not distance, so the ray just runs 6 km along the bearing | nothing |
| Zone | geofences from the site config. The fill brightens and the label shows a count while tracks are inside | toggle in Layers |
| Basemap | with no `CESIUM_ION_TOKEN` in `.env`: dimmed OpenStreetMap streets. With a token: Cesium ion satellite imagery, world terrain and grey 3D OSM buildings | nothing |
| Photoreal 3D | only offered in Layers when there is a token; off by default. Google's photorealistic 3D tiles through Cesium ion, loaded the first time it is ticked (they count against the ion account's quota). Replaces the imagery, terrain and grey buildings while on | toggle in Layers. Privacy mode hides it like the rest of the basemap |
| Home button | the site origin | flies back to the default view |
| Drone Wi-Fi ring | snapshot `drone_wifi`: a dashed amber circle of 300 m around each scanner that heard a drone's own Wi-Fi network in the last minute, labelled with the make. Wi-Fi says one is near, not where | nothing |
| Drone sound ring | snapshot `heard`: a dashed amber circle of 400 m around each microphone hearing a rotor in the last 5 s, labelled DRONE SOUND with the rotor's pitch, and with a mic array an amber arrow 400 m long toward the sound and its bearing in the label | nothing |
| Zoom in / Zoom out buttons | nothing | zoom toward the middle of the map, about two-thirds of the way in per press (also the `+` and `-` keys, the mouse wheel, a trackpad pinch, or right-drag; wheel steps are about twice Cesium's default). The camera stays between 30 m and 1,500 km up |
| North button | camera heading; the arrow rotates with the map | turns the map back to north-up |
| 3D / 2D button | current scene mode | switches between the tilted 3D view and a flat 2D map. The flat map hides the 3D buildings and Photoreal 3D, which can't be drawn flat |
| Layers button | your choices, saved in the browser | opens the list of toggles above |
| Note at top | shows only while paused, following a track, or in privacy mode | tells you how to resume, unfollow or leave privacy mode |
| Privacy badge | privacy mode is on | nothing |
| Map frame | the four corner brackets turn red while any suspected spoof is on screen, so the alarm is visible even with the list scrolled away | nothing |
| Range and bearing readout | the point under the mouse: range and bearing from the site, and its coordinates (hidden in privacy mode) | nothing |
| Scale bar | the longest 1, 2 or 5 length in the current units that fits in 120 px | nothing |
| Cesium logo and Data attribution | required by the Cesium and OpenStreetMap terms | opens the credits |

## Overview (right, when nothing is selected)

Six panels that say whether the picture is healthy without opening anything. Click a
panel's title to fold it away (the − / + on the right); folded panels are remembered
in the browser, so the column fits your screen with the panels you use.

| Panel | What drives it | What it does |
| --- | --- | --- |
| Scope | every track by range and bearing from the site, north up: status symbol, callsign for anything that isn't trusted, a line to where it will be in 60 s and up to six fading dots where it was over its `trail`. The selected track gets a dashed line from the site labelled with its range and bearing. A bezel of 5° ticks rings the disc. The turning sweep and the pulse around the site are decoration only. Also each camera's aim (blue wedge), observed receiver coverage (blue outline), zones (violet) and camera sightings no broadcast explains (amber dashes, drawn from the camera that saw them). A microphone array's direction to a rotor it hears is a solid amber line from the microphone. The note underneath counts tracks beyond the outer ring | the range buttons (the same steps as the map's range rings: 5, 10, 20, 40 km or 2, 5, 10, 20 nm) set the outer ring, saved in the browser; hover names a track; click selects it |
| Picture | four tiles. Tracks: how many, drones and no-ID, with a strip split by status. Trusted: share of tracks with a broadcast ID that the trust layer believes. Fusion: snapshot `stats.fusion_ms` against the 500 ms budget between updates. Messages: messages per second from all sensors over the last 30 s, with the last 200 s as bars | hover explains each tile |
| Trust distribution | how many tracks sit at each level of P(genuine), in 10% bins, colored by status, with dashed lines at the 10% and 90% thresholds. A healthy picture piles up on the right | hover gives the count in a bin |
| Vertical profile | altitude against range from the site for every track, with the ground line and a line to where each track will be in 60 s: low, close and descending shows at a glance | hover names the track; click selects it |
| Message rate | every sensor's messages per second added up, in 5 s steps over the last 5 minutes | hover reads off the rate at that time |
| Sensors | one row per sensor: status, messages per second, farthest report heard, time since the last message (public feeds show no reach: it's someone else's antenna) | click opens that sensor in the inspector |

## Inspector (right, replaces the overview while something is selected)

For a track:

| Section | What drives it | What it does |
| --- | --- | --- |
| Header | callsign, ICAO, status strip with trust percentage | × or Esc closes it |
| Follow / Zoom to | the selected track | Follow keeps the camera on it until you press Unfollow; Zoom flies to it once |
| Kinematics | altitude, ground speed, heading, vertical rate, range and bearing from the site, position accuracy, time since the last update | nothing |
| Trust chart | `GET /api/tracks/{id}/history`, sampled every 2 s of data time for 5 min, with lines at 10% and 90% | hover reads off the value at any time |
| Trust checks | the four evidence scores (signal strength, movement, altitude, camera). Bars to the right support "real", bars to the left point to spoof, "n/a" when a check had nothing to compare. Below 90% trust, when one check counts strongly against the track (-2 or worse), a "Main reason" line says what it found in plain English | hover explains the check |
| Threat | each reason with the points it adds; they sum to the score | nothing |
| Altitude chart | same history endpoint | hover reads off the value |
| Review | the alerts about this track (not "cleared"), newest four: time, message and the latest decision with who made it, when, the reason and note. A name field (saved in this browser) | Acknowledge, Confirm or Dismiss with a reason (false alarm, duplicate, test or exercise, known and expected, other) and an optional note: `POST /api/alerts/{id}/review`. Each decision is appended to `data/audit/<date>.jsonl`. Refused without a name |
| Identity | for drones the Remote ID serial, its ID type and aircraft type; for aircraft the emitter category and squawk (7500, 7600 and 7700 are spelled out); then which sensors see it, which zones it's in, and the sim truth when that's on. Operator or pilot location is never decoded or shown | nothing |

For a sensor:

| Section | What drives it |
| --- | --- |
| Status strip | live / stale / offline / not heard and time since the last message |
| Messages chart | messages per second in 5 s buckets over 5 min |
| Totals | messages since start, and the rate over the last 30 s |
| Camera only | objects in the latest frame, how many matched a track, how many are unidentified, how many are moving dots from sky motion detection (label `motion`); calibration aim, tilt, field of view, median error and pairs used. A second camera says whether it is calibrated enough to triangulate, and gives the `calibrate-camera --camera <id>` command if not |
| Receiver only | aircraft heard right now, whether the signal-strength check is on, and a note when the data comes from a public feed instead of our own antenna |
| Remote ID only | drones heard right now, and the snapshot's `drone_wifi`: each drone Wi-Fi network this scanner heard in the last minute, with its make, signal and how long ago |
| Microphone only | "Listening": whether this microphone hears a drone (snapshot `heard`), and if so the rotor tone in Hz, how many overtones stood out, confidence, direction (or "needs a mic array") and how long it has been heard |
| Intake | snapshot `intake.sensors[id]` (server/ingest/gate.py): messages accepted, messages refused by reason (broke the message contract, not signed, no key, bad signature, replayed copy, timestamp far off), this sensor's clock offset from the server in ms and its jitter (live only: in a replay or the simulator it reads "checked live only"), a warning when the clock is more than 0.5 s off, and the last refused message's problem |
| Review | as for a track, for alerts with no track that are about this sensor (unknown objects, drone Wi-Fi, a rotor heard, refused messages) |

## Bottom strip

| Element | What drives it | What it does |
| --- | --- | --- |
| Pause / Resume | `POST /api/playback` (Simulation and Replay only; hidden in Live) | freezes or resumes data time on the server. Space bar does the same |
| 1× 2× 5× 10× 30× | same endpoint | sets the playback speed |
| Events timeline | the last 15 minutes of data time (the server keeps the last 200 alerts). Top band ("Picture"): how many tracks were trusted, checking, no-ID and suspect at each moment, stacked, recorded from the snapshots since the page opened. Below, alerts in one lane each for spoof, cleared, zone, unknown and intake (messages the server refused), with each lane's count; each spoof alert is also a red bar from when the track was flagged until it was cleared, or up to now with a pulsing end while it still is. A line every minute, UTC times every 3 minutes, and the current data time at the now line | hover anywhere shows the time under the mouse; hover a mark or bar shows the alert; click opens the track, or for an unknown object or drone Wi-Fi the sensor that noticed it |
| Event log | the same alerts as text, newest first. Each decided alert carries a tag (ACKNOWLEDGED, CONFIRMED, DISMISSED); spoof and intake alerts nobody has decided on carry a dot, and the header counts them ("3 to review"). In privacy mode, alerts of any aircraft that was masked out (or has left) are hidden and zone names read "a zone" | click opens the track, or the sensor that noticed it or whose messages were refused; hover a tag for who decided, when and why |

## Keyboard

| Key | Action |
| --- | --- |
| `/` | focus search |
| ↑ / ↓ | select the previous or next track in the list |
| Esc | skip the start-up sequence; otherwise clear the search text, then close the layers menu, then clear the selection |
| Space | pause or resume playback |
| `P` | privacy mode on or off |
| `+` / `-` | zoom the map in or out |
