# Two-minute demo

For a screen recording or a live interview. Start the simulation first
(`python -m server.run`, open http://127.0.0.1:8000) and let it run about a minute, so
there are tracks and a spoof alert or two. Set the speed to 5×.

| Time | Show | Say |
| --- | --- | --- |
| 0:00 | The whole console, map in 3D | "Tessera fuses cheap receive-only sensors (an ADS-B receiver, an AI camera, a Remote ID scanner, a microphone) into one airspace picture over campus. The interesting part isn't the map: it's that it doesn't believe what aircraft say about themselves." |
| 0:15 | Click a red SUSPECT track in the list | "ADS-B is an unauthenticated broadcast. This aircraft claims to be 15 nautical miles out, but its signal is as strong as something 2 km away, and the camera, which is pointed right where it claims to be, sees nothing." |
| 0:30 | Inspector: Trust checks bars and Main reason line | "Each check gives evidence for or against, and they add up to a probability it's genuine. Here, signal strength and the camera both point to spoof, so trust falls under 10% and it alerts. The operator sees why, not just a red icon." |
| 0:45 | Trust chart in the inspector | "Trust over time: it started neutral, then dropped as the evidence came in. Median time to flag a loud ghost is about 15 seconds." |
| 0:55 | Review section: type a name, Confirm | "An alert is a question for a person. Confirm, acknowledge, or dismiss with a reason; each decision is logged with who and why, and those decisions become labels to measure the trust layer on real traffic." |
| 1:10 | Event timeline at the bottom, then a sensor chip | "The sensors are a target too. Every Pi signs its messages, the broker has a password and an access list per Pi, and anything forged, replayed or with a bad clock is refused and shows up here as an intake alert." |
| 1:25 | docs/results/adaptive.md, the results table | "And I tested it against an attacker who knows every check. Most of those get through. Signal strength actually helps them once they control their power. That's the honest limit of one receiver." |
| 1:45 | docs/design.md, "What I'd build next" | "The fix is a second receiver site, timing the signal at both, which a single transmitter can't fake. The field test with my own drone is next, to replace simulated accuracy with measured accuracy." |
| 2:00 | End | |

## If asked

- **Why not just use a rule like "too loud means fake"?** Each sensor is noisy alone.
  Log-odds evidence lets a weak camera reading and a strong signal reading combine, and
  lets the console name the check that decided.
- **How do you know the camera's aim?** It calibrates itself from aircraft it sees, whose
  positions ADS-B gives: 0.08° median error, against 7° from a phone compass.
- **What's simulated?** The trust numbers and the adaptive attackers. Real public-feed
  traffic gave far more false alerts (693 per 100 track-hours, from feed timing errors),
  which led to fixes; that run is in docs/results/real-traffic.md.
- **Does anything transmit?** No. Spoofs exist only as injected data in replays.
