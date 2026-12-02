from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .audio_devices import (
    get_virtual_audio_status,
    list_physical_mics,
    list_physical_sinks,
    setup_virtual_audio,
    teardown_virtual_audio,
)
from .config import SUPPORTED_LANGUAGES, Settings, get_settings
from .orchestrator import TranslatorOrchestrator

logger = logging.getLogger(__name__)
STATIC_DIR = Path(__file__).parent / "static"


class ConfigUpdateRequest(BaseModel):
    api_key: str | None = None
    translate_model: str | None = None
    listen_enabled: bool | None = None
    listen_target_lang: str | None = None
    listen_original_gain: float | None = None
    listen_translated_gain: float | None = None
    listen_translated_muted: bool | None = None
    listen_echo_target: bool | None = None
    speak_mode: Literal["off", "translate", "passthrough"] | None = None
    speak_target_lang: str | None = None
    speak_gain: float | None = None
    speak_echo_target: bool | None = None
    headphone_sink: str | None = None
    mic_source: str | None = None
    glossary: str | None = None
    context_note: str | None = None


def create_app(settings: Settings | None = None) -> FastAPI:
    app_settings = settings or get_settings()
    orchestrator = TranslatorOrchestrator(app_settings)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        yield
        await orchestrator.stop()

    app = FastAPI(title="Meet Live Translator", version="0.1.0", lifespan=lifespan)
    app.state.orchestrator = orchestrator
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/")
    async def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/api/state")
    async def get_state() -> dict[str, Any]:
        return orchestrator.get_snapshot()

    @app.get("/api/meta")
    async def get_meta() -> dict[str, Any]:
        return {
            "languages": [
                {"code": l.code, "name": l.name, "native_name": l.native_name}
                for l in SUPPORTED_LANGUAGES
            ],
            "sinks": [
                {
                    "name": d.name,
                    "description": d.description,
                    "is_default": d.is_default,
                }
                for d in list_physical_sinks()
            ],
            "mics": [
                {
                    "name": d.name,
                    "description": d.description,
                    "is_default": d.is_default,
                }
                for d in list_physical_mics()
            ],
            "virtual_audio": get_virtual_audio_status().to_dict(),
        }

    @app.post("/api/config")
    async def update_config(req: ConfigUpdateRequest) -> dict[str, Any]:
        updates = req.model_dump(exclude_none=True)
        try:
            return await orchestrator.update_config(updates)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/start")
    async def start_translator() -> dict[str, Any]:
        try:
            return await orchestrator.start()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            logger.exception("Failed to start translator: %s", exc)
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @app.post("/api/stop")
    async def stop_translator() -> dict[str, Any]:
        return await orchestrator.stop()

    @app.post("/api/virtual-audio/setup")
    async def api_setup_virtual_audio() -> dict[str, Any]:
        try:
            status = setup_virtual_audio()
            return status.to_dict()
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @app.post("/api/virtual-audio/teardown")
    async def api_teardown_virtual_audio() -> dict[str, Any]:
        if orchestrator.running:
            await orchestrator.stop()
        return teardown_virtual_audio()

    @app.post("/api/transcripts/clear")
    async def clear_transcripts() -> dict[str, str]:
        await orchestrator.clear_transcripts()
        return {"status": "cleared"}

    @app.get("/api/transcripts/export")
    async def export_transcripts() -> PlainTextResponse:
        md = orchestrator.export_markdown()
        return PlainTextResponse(
            content=md,
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="meet-transcript.md"'},
        )

    @app.post("/api/summary")
    async def summarize_meeting() -> dict[str, str]:
        try:
            summary = await orchestrator.generate_summary()
            return {"summary": summary}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            logger.exception("Failed to generate summary: %s", exc)
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @app.websocket("/ws")
    async def websocket_endpoint(ws: WebSocket) -> None:
        await ws.accept()
        queue = orchestrator.subscribe()
        try:
            await ws.send_json({"type": "state", "data": orchestrator.get_snapshot()})
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=20.0)
                    await ws.send_json(event)
                except asyncio.TimeoutError:
                    await ws.send_json({"type": "ping"})
        except WebSocketDisconnect:
            pass
        except Exception as exc:
            logger.debug("WebSocket closed: %s", exc)
        finally:
            orchestrator.unsubscribe(queue)

    return app


app = create_app()
