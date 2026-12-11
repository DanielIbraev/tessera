# Tessera design

One page: what the system has to get right, what it trusts, how it can be attacked, and
what it does about each attack. The trust math itself is in
[RFC 001](rfc-001-trust-layer.md); the numbers are in [results](results/README.md).

## Goal

Show one operator an accurate, honest picture of what is flying over a campus, from about
$242 of receive-only sensors, and say how far each part of that picture can be believed.
"Honest" is the hard part: ADS-B and Remote ID are unauthenticated broadcasts, and the
sensors talk to the server over a shared network.

Non-goals: anything that transmits; locating a drone's pilot or decoding control links;
identifying people (the camera never keeps frames, the microphone never keeps audio).

## Data flow and trust boundaries

```
 aircraft / drones ──(1) radio, camera, sound──▶ Pi nodes ──(2) MQTT──▶ intake gate
                                                                          │
          operator ◀──(4) console, reviews──  pipeline: tracker, trust, threat ◀─(3)
```

| Boundary | What could lie | What checks it |
| --- | --- | --- |
| 1. The air | Anyone with a $50 radio can broadcast a fake aircraft, or drift a real one's GPS | The trust layer: signal strength vs claimed range, the camera's angle of arrival, movement physics, baro vs GPS altitude. Each gives log-odds evidence; the sum is P(genuine) per track |
| 2. The network | Anyone on campus Wi-Fi could publish fake detections straight to the broker | A password per Pi and an access list (each Pi may publish only its own sensor topics), optional TLS, and an HMAC-SHA256 signature on every message with a key per Pi |
| 3. Intake | A forged, replayed, malformed or badly timed message | The gate: message contract v1 (typed models, JSON Schema), signature, a replay cache, and a clock check (refuse beyond 120 s, warn beyond 0.5 s). Refusals become visible "intake" alerts |
| 4. The operator | A wrong decision, or one nobody can account for later | Every acknowledge / confirm / dismiss is recorded with a name, time, reason and note in an append-only log; dismissals and confirmations become labels |

## Threat model

| Attacker | Can | Handled by | Status |
| --- | --- | --- | --- |
| Loud ghost: fake aircraft from a nearby transmitter | Any ICAO, any track | Signal strength far too strong for the claimed range; camera sees nothing | Caught 19/20 in simulation |
| Power-matched ghost | Turns power down to roughly fit the range | Camera, movement | Caught 13/20 |
| GPS drift on a real aircraft | Moves a real track off its true position | Camera bearing disagrees | Caught 10/15 in camera view, 0/15 out of view |
| Adaptive attacker who knows every check | Power control, smooth motion, correct altitude gap, shadowing or replaying a real flight | Only the camera, and weakly | Mostly not caught: see [adaptive.md](results/adaptive.md). This is the main open gap |
| Rogue client on the network | Publish fake detections | Broker password and ACL; signature | Refused and alerted (tested) |
| Stolen Pi | Its own key and password | Revoke that one key and user; other Pis unaffected | Manual today |
| Replay of recorded traffic | Re-send captured signed messages | Signature cache and clock window | Refused (tested) |
| Public visitor | Start simulations, click review buttons, search places | At most 3 simulations, each ended after 2 idle minutes; reviews in a simulation stay in memory, never in the audit log; place search rate-limited to 1 a second | Built |
| Pi with a wrong clock | Misplaces every detection in time | Clock offset per sensor, shown in the console | Warned; refused past 120 s |

Not defended: jamming (receive-only; it shows as a sensor going quiet, which the console
does show), an attacker with the server itself, and a console user lying about their name
(the name is typed, not a login).

## Key decisions

- **Evidence, not rules.** Each check returns log-odds, so a weak signal from one sensor
  and a strong one from another combine honestly, and the console can say which check
  decided. A rule engine would hide that.
- **Self-calibrated camera.** A phone-compass mount is 7° off, enough to make the camera
  check worse than useless. The camera solves its own pose from ADS-B aircraft it sees
  (RANSAC then least squares) to 0.08°.
- **HMAC with a key per node, not certificates per message.** The Pis are Pi Zeros; HMAC
  is stdlib, fast and enough when the server holds every key. TLS on the broker covers
  confidentiality.
- **Contract in one place.** The message rules are typed models that export a JSON
  Schema; a test checks they agree with the bench test's rules on every simulated message.
  Versioned with `v`, so a breaking change is a new version rather than a silent one.
- **Make refusals visible.** A dropped message is an "intake" alert on the timeline, so
  an attack on the sensor network is itself something the operator sees.
- **Report the failures.** The adaptive results, the 693 false alerts per 100 track-hours
  on real feed data, and the out-of-view drift misses are published next to the good
  numbers.

## What I'd build next, in order

1. **A second receiver site** for time difference of arrival: the only evidence a single
   transmitter can't fake for every claimed position. Closes the adaptive and out-of-view
   gaps.
2. **A camera-only alarm** (alert when camera evidence alone drops below −4), once the
   camera's real miss rate at night and in cloud is measured.
3. **The field test** ([field-test.md](field-test.md)) to replace simulated accuracy with
   measured accuracy.
4. **Sign-in on the console**, so reviews carry a verified identity.
