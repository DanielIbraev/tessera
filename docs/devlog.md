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
