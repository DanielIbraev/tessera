"""The web server: serves the map page and pushes the live picture over a WebSocket.

  GET /                 the map (web/index.html)
  GET /api/config       Cesium token, mode and the site (sensors, geofences)
  GET /api/snapshot     the latest picture as JSON (handy for debugging)
  GET /api/answer-key   simulation only: which aircraft were really spoofs
  GET /api/tracks/{id}/history   last 5 minutes of one track's trust and altitude
  POST /api/playback    sim/replay only: {"paused": true} or {"speed": 5}
  POST /api/alerts/{id}/review   an operator's decision: {"action": "ack"|"confirm"|"dismiss",
                        "by": name, "reason": (dismiss only), "note": optional}
  GET /api/audit        the latest reviews, newest first
  WS  /ws               a "site" message on connect, then a snapshot twice a second

  POST /api/sim         {"lat", "lon", "ground_alt_m", "name"}: start a simulation at that
                        place (server/sessions.py); returns {"session", "site"}
  GET /api/geocode?q=   a typed place or "lat, lon" -> [{name, lat, lon}]

Every endpoint above, and /ws, takes ?session=<id> to talk to a simulation instead of
the home site; without it they serve the home site.
"""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from server.ingest.sample import SENSITIVE

WEB = Path(__file__).resolve().parents[2] / "web"


@dataclass
class AppState:
    site_public: dict
    mode: str
    cesium_token: str = ""
    latest: str = "{}"
    answer_key: dict | None = None
    clock: object | None = None  # server.playback.PlayClock in sim/replay, None live
    track_history: object | None = None  # callable: track id -> dict or None
    review: object | None = None  # callable(alert id, action, by=, reason=, note=) -> alert
    audit: object | None = None  # server.audit.AuditLog
    clients: set = field(default_factory=set)


def create_app(state: AppState, lifespan=None, sims=None) -> FastAPI:
    """sims: server.sessions.SimSessions, or None when simulating elsewhere is off."""
    app = FastAPI(title="Tessera", lifespan=lifespan)
    app.state.tessera = state

    def pick(session: str | None) -> AppState:
        if not session:
            return state
        s = sims.get(session) if sims is not None else None
        if s is None:
            raise HTTPException(404, "that simulation has ended")
        return s.state

    @app.middleware("http")
    async def always_fresh(request, call_next):
        # The console is a few small files that change often while it's being built:
        # make the browser check for a newer copy every load instead of running an old one.
        response = await call_next(request)
        if request.url.path == "/" or request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-cache"
        return response

    @app.get("/")
    def index():
        # Stamp each local file with its last-change time (app.js?v=...). A browser that
        # holds an older copy then fetches the new one, instead of mixing an old page with
        # a new script, which is how a missing button can crash the start-up.
        def stamp(m):
            f = WEB / m.group(1)
            return f'/static/{m.group(1)}?v={int(f.stat().st_mtime)}"' if f.is_file() else m.group(0)
        html = re.sub(r'/static/([\w.-]+)"', stamp, (WEB / "index.html").read_text())
        return HTMLResponse(html, headers={"Cache-Control": "no-cache"})

    @app.get("/api/config")
    def config(session: str | None = None):
        st = pick(session)
        return {"cesium_token": state.cesium_token, "mode": st.mode,
                "site": st.site_public, "has_answer_key": st.answer_key is not None,
                "session": session or None,
                "home": {"name": state.site_public.get("name") or "Home site", "mode": state.mode},
                "sim_anywhere": sims is not None and sims.max_sessions > 0,
                # places the console hides in privacy mode (posts must not show them)
                "privacy_masks": [{"name": n, "lat": la, "lon": lo, "radius_m": 10000}
                                  for n, (la, lo) in SENSITIVE.items()]}

    @app.get("/api/snapshot")
    def snapshot(session: str | None = None):
        return JSONResponse(json.loads(pick(session).latest))

    @app.get("/api/answer-key")
    def answer_key(session: str | None = None):
        return pick(session).answer_key or {}

    @app.get("/api/tracks/{track_id}/history")
    def track_history(track_id: str, session: str | None = None):
        st = pick(session)
        h = st.track_history(track_id) if st.track_history else None
        if h is None:
            raise HTTPException(404, "no such track")
        return h

    @app.post("/api/playback")
    def playback(body: dict, session: str | None = None):
        st = pick(session)
        if st.clock is None:
            raise HTTPException(409, "live data can't be paused or sped up")
        try:
            st.clock.set(speed=body.get("speed"), paused=body.get("paused"))
        except (TypeError, ValueError) as e:
            raise HTTPException(400, str(e))
        return st.clock.state()

    # async so it runs on the event loop, the same thread as the pipeline it changes
    @app.post("/api/alerts/{alert_id}/review")
    async def review(alert_id: str, body: dict, session: str | None = None):
        st = pick(session)
        if st.review is None:
            raise HTTPException(409, "reviews are off")
        try:
            return st.review(alert_id, body.get("action"), by=body.get("by"),
                                reason=body.get("reason"), note=body.get("note"))
        except KeyError:
            raise HTTPException(404, "no such alert (only the last 200 are kept)")
        except ValueError as e:
            raise HTTPException(400, str(e))

    @app.get("/api/audit")
    def audit(limit: int = 100, session: str | None = None):
        st = pick(session)
        return list(st.audit.recent)[:max(1, min(limit, 500))] if st.audit else []

    @app.post("/api/sim")
    async def start_sim(body: dict):
        from server.sessions import Busy
        if sims is None:
            raise HTTPException(409, "simulating elsewhere is turned off on this server")
        try:
            lat, lon = float(body["lat"]), float(body["lon"])
            ground = float(body.get("ground_alt_m") or 0.0)
        except (KeyError, TypeError, ValueError):
            raise HTTPException(400, "lat and lon are required numbers")
        if not (-85 <= lat <= 85 and -180 <= lon <= 180 and -500 <= ground <= 9000):
            raise HTTPException(400, "lat must be within ±85, lon within ±180, ground_alt_m -500 to 9000")
        name = " ".join(str(body.get("name") or f"{lat:.4f}, {lon:.4f}").split())[:80]
        try:
            s = await sims.open(lat, lon, ground, name)
        except Busy as e:
            raise HTTPException(503, str(e))
        return {"session": s.id, "site": s.state.site_public}

    @app.get("/api/geocode")
    def geocode(q: str = ""):
        from server import geocode as gc
        try:
            return gc.search(q)
        except Exception as e:  # the free service is down or slow: say so, don't crash
            raise HTTPException(502, f"place search is unavailable right now ({type(e).__name__}); "
                                     "type coordinates instead, like 42.36, -71.06")

    @app.websocket("/ws")
    async def ws(socket: WebSocket, session: str | None = None):
        await socket.accept()
        s = sims.get(session) if (session and sims is not None) else None
        if session and s is None:
            await socket.close(code=4404, reason="that simulation has ended")
            return
        st = s.state if s else state
        await socket.send_text(json.dumps({"type": "site", "mode": st.mode, **st.site_public}))
        if st.latest != "{}":
            await socket.send_text(st.latest)
        st.clients.add(socket)
        try:
            while True:
                await socket.receive_text()  # we don't expect messages; this waits for close
        except WebSocketDisconnect:
            pass
        finally:
            st.clients.discard(socket)

    app.mount("/static", StaticFiles(directory=WEB), name="static")
    return app


async def broadcast(state: AppState, text: str) -> None:
    state.latest = text
    dead = []
    for socket in list(state.clients):
        try:
            await socket.send_text(text)
        except Exception:
            dead.append(socket)
    for socket in dead:
        state.clients.discard(socket)


async def sleep(seconds: float) -> None:
    await asyncio.sleep(seconds)
