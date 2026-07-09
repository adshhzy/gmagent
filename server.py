from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from gmagent.engine import GMAgentEngine
from gmagent.presets import list_presets, load_preset
from gmagent.schema import ChatMessageIn, DemoRequest


ROOT = Path(__file__).resolve().parent
WEB_ROOT = ROOT / "web"

app = FastAPI(
    title="GM Agent Intent Recognition",
    version="0.1.0",
)

engine = GMAgentEngine(
    group_members=[
        {"name": "Alice", "role": "decision_maker"},
        {"name": "Bob", "role": "owner_candidate"},
        {"name": "Carol", "role": "legal_reviewer"},
        {"name": "Dave", "role": "project_manager"},
    ]
)

app.mount("/assets", StaticFiles(directory=WEB_ROOT), name="assets")


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(WEB_ROOT / "index.html")


@app.get("/api/state")
async def get_state() -> dict[str, Any]:
    return engine.snapshot()


@app.get("/api/presets")
async def get_presets() -> dict[str, Any]:
    return {"presets": list_presets()}


@app.get("/api/preset-messages")
async def get_preset_messages(presetId: str | None = None) -> dict[str, Any]:
    try:
        preset = load_preset(presetId)
    except KeyError:
        raise HTTPException(status_code=404, detail="preset_not_found") from None

    return {
        "preset": {
            "id": preset.get("id"),
            "title": preset.get("title"),
            "description": preset.get("description"),
            "tags": preset.get("tags") or [],
        },
        "messages": [
            {
                **item,
                "groupId": preset.get("id") or "preset",
            }
            for item in preset.get("messages", [])
        ]
    }


@app.post("/api/messages")
async def post_message(message: ChatMessageIn) -> dict[str, Any]:
    if not message.text.strip():
        raise HTTPException(status_code=400, detail="text_required")
    return await engine.ingest_message(message)


@app.post("/api/demo")
async def load_demo(request: DemoRequest | None = None) -> dict[str, Any]:
    request = request or DemoRequest()
    try:
        preset = load_preset(request.preset_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="preset_not_found") from None

    engine.reset()
    results = []
    for item in preset.get("messages", []):
        results.append(
            await engine.ingest_message(
                {
                    **item,
                    "groupId": preset.get("id") or "demo",
                    "timestamp": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                },
                force_mock=request.force_mock,
            )
        )
    return {
        "preset": {
            "id": preset.get("id"),
            "title": preset.get("title"),
        },
        "loaded": len(preset.get("messages", [])),
        "results": results,
        "snapshot": engine.snapshot(),
    }


@app.post("/api/reset")
async def reset() -> dict[str, Any]:
    engine.reset()
    return engine.snapshot()


@app.get("/{file_name:path}")
async def web_file(file_name: str) -> FileResponse:
    if file_name.startswith("api/"):
        raise HTTPException(status_code=404, detail="Not found")
    target = (WEB_ROOT / file_name).resolve()
    if not target.is_file() or WEB_ROOT.resolve() not in target.parents:
        raise HTTPException(status_code=404, detail="Not found")
    return FileResponse(target)
