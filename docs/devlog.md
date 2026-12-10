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
