from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .evaluation import build_evaluation_contract


ROOT = Path(__file__).resolve().parent.parent
PRESET_DIR = ROOT / "presets"
GOLDEN_TEST_DIR = ROOT / "golden_test"
EVALUATION_CONTRACTS_PATH = GOLDEN_TEST_DIR / "evaluation_contracts.json"
PRESET_ID_PATTERN = re.compile(r"^[a-zA-Z0-9_-]+$")
SCENARIO_SOURCES = {"regular", "golden"}


def list_presets(source: str = "regular") -> list[dict[str, Any]]:
    normalized_source = _normalize_source(source)
    return [_scenario_summary(path, normalized_source) for path in _scenario_paths(normalized_source)]


def load_preset(preset_id: str | None = None, source: str = "regular") -> dict[str, Any]:
    normalized_source = _normalize_source(source)
    paths_by_id = {
        (_read_preset(path).get("id") or path.stem): path
        for path in _scenario_paths(normalized_source)
    }
    if not paths_by_id:
        return {"id": "empty", "title": "No presets", "messages": []}

    selected_id = preset_id or next(iter(paths_by_id))
    if not PRESET_ID_PATTERN.match(selected_id):
        raise KeyError(selected_id)

    path = paths_by_id.get(selected_id)
    if path is None:
        raise KeyError(selected_id)

    preset = _read_preset(path)
    preset["id"] = preset.get("id") or selected_id
    preset["messages"] = preset.get("messages") or []
    preset["source"] = normalized_source
    if normalized_source == "golden":
        preset["evaluation"] = _golden_evaluation_payload(preset)
    return preset


def _read_preset(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _normalize_source(source: str | None) -> str:
    normalized = str(source or "regular").strip().lower()
    if normalized not in SCENARIO_SOURCES:
        raise KeyError(normalized)
    return normalized


def _scenario_paths(source: str) -> list[Path]:
    if source == "regular":
        return sorted(PRESET_DIR.glob("*.json"))
    return sorted(
        path
        for level in ("easy", "medium", "hard", "extreme")
        for path in (GOLDEN_TEST_DIR / level).glob("*.json")
    )


def _scenario_summary(path: Path, source: str) -> dict[str, Any]:
    preset = _read_preset(path)
    summary = {
        "id": preset.get("id") or path.stem,
        "title": preset.get("title") or path.stem,
        "description": preset.get("description") or "",
        "tags": preset.get("tags") or [],
        "message_count": len(preset.get("messages") or []),
        "source": source,
    }
    if source == "golden":
        summary["difficulty"] = preset.get("difficulty") or path.parent.name
        summary["track_count"] = len(preset.get("tracks") or [])
    return summary


def _golden_evaluation_payload(case: dict[str, Any]) -> dict[str, Any]:
    tracks = case.get("tracks") or []
    contract_overrides = load_evaluation_contract(str(case.get("id") or ""))
    return {
        "case_id": case.get("id"),
        "difficulty": case.get("difficulty"),
        "tracks": [
            {
                "track_key": track.get("track_key"),
                "canonical_title": track.get("canonical_title"),
                "expected_final_state": track.get("expected_final_state"),
                "final_task": track.get("final_task") or {},
            }
            for track in tracks
        ],
        "message_expectations": case.get("message_expectations") or [],
        "checkpoints": case.get("checkpoints") or [],
        "final_expectation": case.get("final_expectation") or {},
        "score_weights": case.get("score_weights") or {},
        "evaluation_contract": build_evaluation_contract(case, contract_overrides),
    }


def load_evaluation_contract(case_id: str) -> dict[str, Any]:
    if not EVALUATION_CONTRACTS_PATH.exists():
        return {}
    contracts = _read_preset(EVALUATION_CONTRACTS_PATH)
    case_contract = (contracts.get("cases") or {}).get(case_id) or {}
    return {
        "weights": contracts.get("weights") or {},
        "hard_invariants": [
            *(contracts.get("hard_invariants") or []),
            *(case_contract.get("hard_invariants") or []),
        ],
        "opportunity_windows": case_contract.get("opportunity_windows") or [],
        "forbidden_action_windows": case_contract.get("forbidden_action_windows") or [],
    }
