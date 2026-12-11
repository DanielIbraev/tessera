"""Start Tessera: fusion pipeline + web map, from one of three sources.

    python -m server.run                         # simulated campus day with spoofs
    python -m server.run --source replay --file data/raw/day1.jsonl.gz --speed 4
    python -m server.run --source live           # real sensors over MQTT

Then open http://127.0.0.1:8000
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import time
from contextlib import asynccontextmanager

from server.api.app import AppState, broadcast, create_app
from server.common.site import ROOT, load_site
from server.pipeline import Pipeline
from server.playback import PlayClock
from server.sessions import SimSessions, build_sim_base, public_site, sim_pipeline
from server.sources import CALIBRATION_PATH, camera_from_site, extra_cameras_from_site, load_rssi_model


def build_sim(args, site):
    """The home site's simulated day (see server/sessions.py)."""
    base = build_sim_base(args.seed, site, args.start_at)
    key = base.answer_key
    print("answer key (spoofed aircraft):", ", ".join(f"{v['callsign'] or k}={v['kind']}" for k, v in key.items()))
    return sim_pipeline(base), base.detections, key, base


async def play(detections, pipeline, clock, gate=None):
    """Feed recorded/simulated detections as the play clock reaches them. Loops forever
    when the clock's `loop` is set, shifting timestamps so time keeps moving forward."""
    if not detections:
        print("nothing to play")
        return
    offset_ms = 0
    span_ms = detections[-1]["ts"] - detections[0]["ts"] + 1000
    while True:
        for d in detections:
            ts = (d["ts"] + offset_ms) / 1000.0
            while clock.now() < ts:
                gap = (ts - clock.now()) / clock.speed
                await asyncio.sleep(0.1 if clock.paused else min(max(gap, 0.0), 0.1))
            msg = {**d, "ts": d["ts"] + offset_ms} if offset_ms else d
            if gate is None or gate.check(msg, int(clock.now() * 1000)) is None:
                pipeline.ingest(msg)
        if not clock.loop:
            print("replay finished")
            return
        offset_ms += span_ms
        print("replay looping")


async def ticker(state, pipeline, mqtt_client=None, clock=None, gate=None):
    from server.common import bus
    while True:
        await asyncio.sleep(0.5)
        t0 = time.perf_counter()
        pipeline.tick(clock.now() if clock is not None else None)
        if gate is not None:
            for e in gate.events:  # refused messages become alerts
                pipeline.intake_alert(e)
            gate.events.clear()
        snap = pipeline.snapshot()
        snap["intake"] = gate.summary() if gate is not None else None
        # how long fusion took (tracker, trust, threat, snapshot): shown in the top bar
        snap["stats"]["fusion_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        snap["playback"] = clock.state() if clock is not None else None
        await broadcast(state, json.dumps(snap, separators=(",", ":")))
        if mqtt_client is not None:
            bus.publish(mqtt_client, bus.TRACKS, {**snap, "tracks": [
                {k: v for k, v in t.items() if k != "trail"} for t in snap["tracks"]]})
            for a in pipeline.new_alerts:
                bus.publish(mqtt_client, bus.ALERTS, a)
        pipeline.new_alerts.clear()


def main(argv=None):
    ap = argparse.ArgumentParser(description="Start the Tessera pipeline and web map")
    ap.add_argument("--source", choices=["sim", "replay", "live"], default="sim")
    ap.add_argument("--file", help="recording for --source replay (.jsonl or .jsonl.gz)")
    ap.add_argument("--speed", type=float, default=1.0, help="replay speed multiplier (1 to 30)")
    ap.add_argument("--start-at", type=float, default=None,
                    help="skip this many seconds into the data (sim default 300)")
    ap.add_argument("--seed", type=int, default=0, help="which simulated day")
    ap.add_argument("--no-loop", action="store_true")
    ap.add_argument("--require-signed", action="store_true",
                    help="live: refuse unsigned messages even before any key is on file")
    ap.add_argument("--max-sims", type=int, default=3,
                    help="visitors may simulate at a place of their choice; at most this many at once (0: off)")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8000)
    args = ap.parse_args(argv)

    try:
        from dotenv import load_dotenv
        load_dotenv(ROOT / ".env")
    except ImportError:
        pass
    site = load_site()
    print(f"site: {site.name or 'unnamed'} ({site.source_path})")
    answer_key = None
    sim_base = None
    detections = []
    if args.source == "sim":
        args.start_at = 300.0 if args.start_at is None else args.start_at
        pipeline, detections, answer_key, sim_base = build_sim(args, site)
    else:
        camera, calibrated = camera_from_site(site)
        rssi = load_rssi_model()
        print(f"camera calibrated: {calibrated}; signal model: {'yes' if rssi else 'not fitted yet'}")
        extra = extra_cameras_from_site(site)
        if extra:
            print("more cameras: " + ", ".join(f"{k} ({'calibrated' if c else 'not calibrated, so not triangulating'})"
                                               for k, (_, c) in extra.items()))
        pipeline = Pipeline(site, rssi_model=rssi, camera=camera, camera_calibrated=calibrated,
                            extra_cameras=extra, mode=args.source)
        if calibrated:
            pipeline.calibration_info = json.loads(CALIBRATION_PATH.read_text())
        if args.source == "replay":
            if not args.file:
                ap.error("--source replay needs --file")
            from server.common.recording import load_sorted
            detections = load_sorted(args.file)
            print(f"loaded {len(detections)} detections from {args.file}")
    args.start_at = args.start_at or 0.0
    clock = None
    if args.source != "live" and detections:
        clock = PlayClock(detections[0]["ts"] / 1000.0 + args.start_at, speed=args.speed,
                          loop=not args.no_loop)

    site_public = public_site(site, pipeline)
    from server.audit import AuditLog
    pipeline.audit = AuditLog()  # operators' reviews of alerts: data/audit/<date>.jsonl
    state = AppState(site_public=site_public, mode=args.source,
                     cesium_token=os.getenv("CESIUM_ION_TOKEN", ""), answer_key=answer_key,
                     clock=clock, track_history=pipeline.track_history,
                     review=pipeline.review, audit=pipeline.audit)
    sims = SimSessions(site, seed=args.seed, max_sessions=args.max_sims,
                       cesium_token=state.cesium_token)
    sims.base = sim_base  # in sim mode the home's day is reused; otherwise built when first asked for

    # Every detection passes the intake gate (server/ingest/gate.py). Live, with keys in
    # config/node_keys.json, only signed messages get through; recordings and the
    # simulator are checked against the message contract and the play clock.
    from server.common.signing import load_keys
    from server.ingest.gate import Gate
    if args.source == "live":
        gate = Gate(load_keys(), require_signed=True if args.require_signed else None)
        print(f"intake: {'signed messages only' if gate.require_signed else 'UNSIGNED messages accepted (no keys in config/node_keys.json)'}")
    else:
        # Recordings and the simulator jump ahead with --start-at, feeding earlier data at
        # once: that is fast-forwarding, not a Pi with a wrong clock.
        gate = Gate(check_clock=False)

    @asynccontextmanager
    async def lifespan(app):
        tasks = []
        mqtt_client = None
        if args.source == "live":
            from server.common import bus
            loop = asyncio.get_running_loop()
            queue: asyncio.Queue = asyncio.Queue()
            # receive time is stamped in the MQTT thread, before any queueing delay
            mqtt_client = bus.connect("tessera-server", subscribe=[bus.DETECTIONS],
                                      on_message=lambda topic, msg: loop.call_soon_threadsafe(
                                          queue.put_nowait, (msg, int(time.time() * 1000))))

            async def consume():
                while True:
                    msg, received_ms = await queue.get()
                    if gate.check(msg, received_ms) is None:
                        pipeline.ingest(msg)
            tasks.append(asyncio.create_task(consume()))
        else:
            tasks.append(asyncio.create_task(play(detections, pipeline, clock, gate)))
        tasks.append(asyncio.create_task(ticker(state, pipeline, mqtt_client, clock, gate)))
        tasks.append(asyncio.create_task(sims.sweep_forever()))
        yield
        for t in tasks:
            t.cancel()
        for sid in list(sims.sessions):
            sims.stop(sid)

    import uvicorn
    print(f"open http://{args.host}:{args.port}")
    uvicorn.run(create_app(state, lifespan=lifespan, sims=sims), host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
