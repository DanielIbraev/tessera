"""The web server: serves the map page and pushes the live picture over a WebSocket.

  GET /                 the map (web/index.html)
  GET /api/config       Cesium token, mode and the site (sensors, geofences)
  GET /api/snapshot     the latest picture as JSON (handy for debugging)
  GET /api/answer-key   simulation only: which aircraft were really spoofs
  WS  /ws               a "site" message on connect, then a snapshot twice a second
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from pathlib import Path

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

WEB = Path(__file__).resolve().parents[2] / "web"


@dataclass
class AppState:
    site_public: dict
    mode: str
    cesium_token: str = ""
    latest: str = "{}"
    answer_key: dict | None = None
    clients: set = field(default_factory=set)


def create_app(state: AppState, lifespan=None) -> FastAPI:
    app = FastAPI(title="Tessera", lifespan=lifespan)
    app.state.tessera = state

    @app.get("/")
    def index():
        return FileResponse(WEB / "index.html")

    @app.get("/api/config")
    def config():
        return {"cesium_token": state.cesium_token, "mode": state.mode,
                "site": state.site_public, "has_answer_key": state.answer_key is not None}

    @app.get("/api/snapshot")
    def snapshot():
        return JSONResponse(json.loads(state.latest))

    @app.get("/api/answer-key")
    def answer_key():
        return state.answer_key or {}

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
