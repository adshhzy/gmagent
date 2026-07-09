from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parent.parent
PRESET_DIR = ROOT / "presets"
PRESET_ID_PATTERN = re.compile(r"^[a-zA-Z0-9_-]+$")


def list_presets() -> list[dict[str, Any]]:
    presets: list[dict[str, Any]] = []
    for path in sorted(PRESET_DIR.glob("*.json")):
        preset = _read_preset(path)
        presets.append(
            {
                "id": preset.get("id") or path.stem,
                "title": preset.get("title") or path.stem,
                "description": preset.get("description") or "",
                "tags": preset.get("tags") or [],
                "message_count": len(preset.get("messages") or []),
            }
        )
    return presets


def load_preset(preset_id: str | None = None) -> dict[str, Any]:
    presets = list_presets()
    if not presets:
        return {"id": "empty", "title": "No presets", "messages": []}

    selected_id = preset_id or presets[0]["id"]
    if not PRESET_ID_PATTERN.match(selected_id):
        raise KeyError(selected_id)

    path = PRESET_DIR / f"{selected_id}.json"
    if not path.is_file():
        raise KeyError(selected_id)

    preset = _read_preset(path)
    preset["id"] = preset.get("id") or selected_id
    preset["messages"] = preset.get("messages") or []
    return preset


def _read_preset(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))
