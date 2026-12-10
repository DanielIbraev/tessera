# Dev log

Three lines per session: what I built, what broke, any number I measured.

## 2026-12-10
- Built: repo scaffold, project brief, trust layer RFC.
- Broke: nothing yet. Docker not installed on the laptop yet.
- Measured: n/a.

## 2026-12-10 (2)
- Built: camera self-calibration (RANSAC + robust least squares), trust engine (signal
  strength, kinematics, altitude, camera), simulator with injected spoofs, evaluation, 27 tests.
- Broke: plain least squares stalled at 3° because early pairings were wrong (fixed with
  RANSAC); barrel distortion folded off-screen aircraft into the image (fixed visibility mask);
  ghosts "recovered" because the RSSI offset could drift (fixed by anchoring it).
- Measured (simulation): bearing error 7.1° to 0.08°; false alerts 1 per 25 track-hours;
  ghosts caught 19/20 in a median 17 s; spoof AUC 0.88.

## 2026-12-10 (3)
- Built: public-feed recorder (adsb.lol, keyless), MQTT and TimescaleDB plumbing, numpy
  Kalman tracker with Hungarian assignment, threat score, fusion pipeline, CesiumJS map
  with live WebSocket, sim/replay/live launcher, calibration CLI, both Pi scripts, plain
  English guide. 70 tests.
- Broke: airplanes.live now needs an API key (switched to adsb.lol). Simulated altitudes
  were relative to campus while real feeds are above the ellipsoid, which put every plane
  60 m low and made the camera flag real ones. One plane reporting twice in one batch
  spawned a duplicate track. Real coverage gaps (1 in 10 over 16 s) split tracks 7 ways
  until ID'd tracks were allowed to coast for 60 s.
- Measured: 10 min of real traffic, 44 aircraft: 0 ID switches, 1.6 track pieces per
  aircraft. Calibration CLI on a simulated recording: 6.1° to 0.16° median error.
  Pipeline on two simulated days: 1 false alert, 8/8 loud ghosts and 6/8 power-matched
  ghosts caught.

## 2026-12-10 (4)
- Built: logo and wordmark; the console rebuilt in three columns (track list, map,
  inspector) with an event timeline, status shown by shape as well as color, range rings,
  heading lines, layers menu, 2D/3D, units switch. Server side: per-sensor health and
  message rates, 5 min trust and altitude history per track, a pausable playback clock,
  threat reasons with their points. 76 tests.
- Broke: grid panels jumped columns when one was hidden (pinned each to its column); the
  timeline SVG overflowed the footer; the message-rate line dipped at the end because the
  newest 5 s bucket was still filling; Esc on a layer checkbox tried to clear it instead of
  closing the menu.
- Measured: every control click-tested against the simulator; 10× playback ran 26 s of
  data in 3 s of wall time (short of 30 s because the map only gets a snapshot every half second).

## 2026-12-10 (5)
- Built: the Remote ID chain (ESP32 firmware that only listens, an ASTM F3411 decoder, a
  serial-to-MQTT bridge) and four simulated drones, one of them a fake broadcast. Drones
  get their own camera model and skip the altitude check. A setup script per Pi, a bench
  test that checks every sensor's messages, and the first evaluation on real traffic.
  Console: compass ring, measured coverage per receiver, 2-sigma circle and prediction
  dots, vertical profile, range and bearing readout, scale bar, data blocks that go quiet
  for trusted traffic, a red map frame while a spoof is on screen, fusion time in the top
  bar, privacy mode, and one monospace for every label and number, on the map too. 142 tests.
- Broke: the genuine survey drone flickered between "spoof" and "cleared". Its positions
  were stamped with the arrival time instead of the drone's own clock, and the camera
  matched within a fixed angle, too tight for something 100 m away. Fixed both and gave
  drones a looser camera model. The map labels used Menlo while the panels used SF Mono.
- Measured: the fake drone is flagged 19 s after it appears; the real survey drone holds
  0.99. Real traffic: 693 false alerts per 100 track-hours against 4 in simulation, mostly
  the movement check, which ignores timestamp error in the public feed. Not fixed yet.
  Fusion takes about 20 to 30 ms per update in the simulator. The firmware has not been
  compiled against the real ESP32 core.
