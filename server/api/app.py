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


def create_app(state: AppState, lifespan=None) -> FastAPI:
    app = FastAPI(title="Tessera", lifespan=lifespan)
    app.state.tessera = state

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
    def config():
        return {"cesium_token": state.cesium_token, "mode": state.mode,
                "site": state.site_public, "has_answer_key": state.answer_key is not None,
                # places the console hides in privacy mode (posts must not show them)
                "privacy_masks": [{"name": n, "lat": la, "lon": lo, "radius_m": 10000}
                                  for n, (la, lo) in SENSITIVE.items()]}

    @app.get("/api/snapshot")
    def snapshot():
        return JSONResponse(json.loads(state.latest))

    @app.get("/api/answer-key")
    def answer_key():
        return state.answer_key or {}

    @app.get("/api/tracks/{track_id}/history")
    def track_history(track_id: str):
        h = state.track_history(track_id) if state.track_history else None
        if h is None:
            raise HTTPException(404, "no such track")
        return h

    @app.post("/api/playback")
    def playback(body: dict):
        if state.clock is None:
            raise HTTPException(409, "live data can't be paused or sped up")
        try:
            state.clock.set(speed=body.get("speed"), paused=body.get("paused"))
        except (TypeError, ValueError) as e:
            raise HTTPException(400, str(e))
        return state.clock.state()

    # async so it runs on the event loop, the same thread as the pipeline it changes
    @app.post("/api/alerts/{alert_id}/review")
    async def review(alert_id: str, body: dict):
        if state.review is None:
            raise HTTPException(409, "reviews are off")
        try:
            return state.review(alert_id, body.get("action"), by=body.get("by"),
                                reason=body.get("reason"), note=body.get("note"))
        except KeyError:
            raise HTTPException(404, "no such alert (only the last 200 are kept)")
        except ValueError as e:
            raise HTTPException(400, str(e))

    @app.get("/api/audit")
    def audit(limit: int = 100):
        return list(state.audit.recent)[:max(1, min(limit, 500))] if state.audit else []

    @app.websocket("/ws")
    async def ws(socket: WebSocket):
        await socket.accept()
        await socket.send_text(json.dumps({"type": "site", "mode": state.mode, **state.site_public}))
        if state.latest != "{}":
            await socket.send_text(state.latest)
        state.clients.add(socket)
        try:
            while True:
                await socket.receive_text()  # we don't expect messages; this waits for close
        except WebSocketDisconnect:
            pass
        finally:
            state.clients.discard(socket)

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
