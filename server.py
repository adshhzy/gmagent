from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from gmagent.batch_evaluation import BatchEvaluationManager
from gmagent.engine import GMAgentEngine
from gmagent.evaluation import evaluate_case, resolve_pending_candidate_for_track
from gmagent.presets import list_presets, load_evaluation_contract, load_preset
from gmagent.schema import (
    CandidateActionRequest,
    BatchEvaluationRequest,
    ChatMessageIn,
    DemoRequest,
    GoldenHumanActionRequest,
    ModelSelectionRequest,
    ScenarioContextRequest,
)


ROOT = Path(__file__).resolve().parent
WEB_ROOT = ROOT / "web"


def _load_dotenv() -> None:
    env_path = ROOT / ".env"
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


_load_dotenv()

app = FastAPI(
    title="GM Agent Intent Recognition",
    version="0.1.0",
)

DEFAULT_GROUP_MEMBERS = [
    {"name": "Alice", "role": "decision_maker"},
    {"name": "Bob", "role": "owner_candidate"},
    {"name": "Carol", "role": "legal_reviewer"},
    {"name": "Dave", "role": "project_manager"},
]

engine = GMAgentEngine(group_members=DEFAULT_GROUP_MEMBERS)
batch_evaluations = BatchEvaluationManager(ROOT / "evaluation_runs")

app.mount("/assets", StaticFiles(directory=WEB_ROOT), name="assets")


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(WEB_ROOT / "index.html")


@app.get("/api/state")
async def get_state() -> dict[str, Any]:
    return engine.snapshot()


@app.get("/api/presets")
async def get_presets(source: str = "regular") -> dict[str, Any]:
    try:
        presets = list_presets(source)
    except KeyError:
        raise HTTPException(status_code=400, detail="invalid_preset_source") from None
    return {"source": source, "presets": presets}


@app.get("/api/models")
async def get_models() -> dict[str, Any]:
    return engine.get_model_config()


@app.get("/api/evaluation")
async def get_evaluation(presetId: str) -> dict[str, Any]:
    try:
        case = load_preset(presetId, "golden")
    except KeyError:
        raise HTTPException(status_code=404, detail="golden_case_not_found") from None
    return evaluate_case(
        case,
        engine.snapshot(),
        load_evaluation_contract(str(case.get("id") or "")),
    )


@app.get("/api/evaluation/batch")
async def list_batch_evaluations(limit: int = 20) -> dict[str, Any]:
    return {"jobs": batch_evaluations.list_jobs(limit)}


@app.post("/api/evaluation/batch")
async def start_batch_evaluation(request: BatchEvaluationRequest) -> dict[str, Any]:
    try:
        return await batch_evaluations.start_job(
            model=request.model,
            difficulties=request.difficulties,
            case_ids=request.case_ids,
            repeats=request.repeats,
            force_mock=request.force_mock,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@app.get("/api/evaluation/batch/{job_id}")
async def get_batch_evaluation(job_id: str) -> dict[str, Any]:
    try:
        return batch_evaluations.get_job(job_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="batch_evaluation_not_found") from None


@app.post("/api/evaluation/batch/{job_id}/cancel")
async def cancel_batch_evaluation(job_id: str) -> dict[str, Any]:
    try:
        return batch_evaluations.cancel_job(job_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="batch_evaluation_not_found") from None


@app.post("/api/evaluation/human-action")
async def apply_golden_human_action(request: GoldenHumanActionRequest) -> dict[str, Any]:
    try:
        case = load_preset(request.preset_id, "golden")
    except KeyError:
        raise HTTPException(status_code=404, detail="golden_case_not_found") from None

    checkpoint = next(
        (
            item for item in case.get("checkpoints") or []
            if item.get("after_message_id") == request.after_message_id
        ),
        None,
    )
    action = checkpoint.get("human_action") if isinstance(checkpoint, dict) else None
    if not isinstance(action, dict):
        return {
            "applied": False,
            "reason": "checkpoint_has_no_human_action",
            "snapshot": engine.snapshot(),
        }

    track = next(
        (
            item for item in case.get("tracks") or []
            if item.get("track_key") == action.get("track_key")
        ),
        None,
    )
    if not isinstance(track, dict):
        raise HTTPException(status_code=409, detail="golden_track_not_found")

    candidate_id, match_score = resolve_pending_candidate_for_track(track, engine.snapshot())
    if not candidate_id:
        return {
            "applied": False,
            "action": action.get("type"),
            "track_key": action.get("track_key"),
            "match_score": match_score,
            "reason": "candidate_not_pending_or_match_ambiguous",
            "snapshot": engine.snapshot(),
        }

    actor = str(action.get("actor") or "golden-evaluator")
    reason = str(action.get("reason") or "测评集预设人工动作（自动应用）")
    try:
        if action.get("type") == "confirm_track":
            outcome = engine.confirm_candidate(candidate_id, actor=actor, reason=reason)
        elif action.get("type") == "reject_track":
            outcome = engine.reject_candidate(candidate_id, actor=actor, reason=reason)
        else:
            raise HTTPException(status_code=400, detail="unsupported_golden_human_action")
    except KeyError:
        raise HTTPException(status_code=404, detail="candidate_not_found") from None
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None

    return {
        "applied": True,
        "action": action.get("type"),
        "human_action": action,
        "candidate_id": candidate_id,
        "match_score": round(match_score, 4),
        "outcome": outcome,
        "snapshot": engine.snapshot(),
    }


@app.post("/api/scenario-context")
async def set_scenario_context(request: ScenarioContextRequest) -> dict[str, Any]:
    group_members = request.group_members or DEFAULT_GROUP_MEMBERS
    return {"groupMembers": engine.set_group_members(group_members)}


@app.post("/api/models")
async def set_model(request: ModelSelectionRequest) -> dict[str, Any]:
    try:
        return engine.set_model(request.model)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@app.post("/api/candidates/{candidate_id}/confirm")
async def confirm_candidate(
    candidate_id: str,
    request: CandidateActionRequest | None = None,
) -> dict[str, Any]:
    request = request or CandidateActionRequest()
    try:
        return engine.confirm_candidate(candidate_id, actor=request.actor, reason=request.reason)
    except KeyError:
        raise HTTPException(status_code=404, detail="candidate_not_found") from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@app.post("/api/candidates/{candidate_id}/reject")
async def reject_candidate(
    candidate_id: str,
    request: CandidateActionRequest | None = None,
) -> dict[str, Any]:
    request = request or CandidateActionRequest()
    try:
        return engine.reject_candidate(candidate_id, actor=request.actor, reason=request.reason)
    except KeyError:
        raise HTTPException(status_code=404, detail="candidate_not_found") from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@app.get("/api/preset-messages")
async def get_preset_messages(
    presetId: str | None = None,
    source: str = "regular",
) -> dict[str, Any]:
    try:
        preset = load_preset(presetId, source)
    except KeyError:
        detail = "invalid_preset_source" if source not in {"regular", "golden"} else "preset_not_found"
        raise HTTPException(status_code=404, detail=detail) from None

    return {
        "preset": {
            "id": preset.get("id"),
            "title": preset.get("title"),
            "description": preset.get("description"),
            "tags": preset.get("tags") or [],
            "source": preset.get("source") or source,
            "difficulty": preset.get("difficulty"),
        },
        "evaluation": preset.get("evaluation"),
        "group_members": preset.get("group_members") or [],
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
        preset = load_preset(request.preset_id, request.preset_source)
    except KeyError:
        raise HTTPException(status_code=404, detail="preset_not_found") from None

    engine.set_group_members(preset.get("group_members") or DEFAULT_GROUP_MEMBERS)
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
            "source": preset.get("source") or request.preset_source,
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
