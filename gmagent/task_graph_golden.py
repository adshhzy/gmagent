from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1] / "task_graph_golden"
MANIFEST_PATH = ROOT / "manifest.json"
DIFFICULTIES = ("easy", "medium", "hard", "extreme")
SPLITS = ("regression", "dev", "held_out")


class TaskGraphGoldenValidationError(ValueError):
    def __init__(self, issues: list[str]) -> None:
        self.issues = issues
        super().__init__("task graph golden validation failed: " + "; ".join(issues))


def load_task_graph_manifest() -> dict[str, Any]:
    return _read_json(MANIFEST_PATH)


def list_task_graph_cases(
    *,
    difficulties: list[str] | None = None,
    dataset_splits: list[str] | None = None,
) -> list[dict[str, Any]]:
    manifest = load_task_graph_manifest()
    requested_difficulties = set(difficulties or DIFFICULTIES)
    requested_splits = set(dataset_splits or SPLITS)
    cases = [
        _resolve_case(raw)
        for raw in _raw_cases(manifest)
        if raw.get("difficulty") in requested_difficulties
        and raw.get("dataset_split") in requested_splits
    ]
    return sorted(cases, key=lambda item: str(item.get("id") or ""))


def load_task_graph_case(case_id: str) -> dict[str, Any]:
    for case in list_task_graph_cases():
        if case.get("id") == case_id:
            return copy.deepcopy(case)
    raise KeyError(case_id)


def validate_task_graph_golden_suite() -> dict[str, Any]:
    manifest = load_task_graph_manifest()
    raw_cases = _raw_cases(manifest)
    issues: list[str] = []
    ids = [str(case.get("id") or "") for case in raw_cases]
    if any(not value for value in ids):
        issues.append("every case must have a non-empty id")
    if len(ids) != len(set(ids)):
        issues.append("case ids must be unique")
    expected_count = int(manifest.get("case_count") or 0)
    if len(raw_cases) != expected_count:
        issues.append(f"manifest expects {expected_count} cases, found {len(raw_cases)}")

    difficulty_counts = {difficulty: 0 for difficulty in DIFFICULTIES}
    split_counts = {split: 0 for split in SPLITS}
    for raw in raw_cases:
        case_id = str(raw.get("id") or "<missing>")
        difficulty = str(raw.get("difficulty") or "")
        split = str(raw.get("dataset_split") or "")
        if difficulty not in DIFFICULTIES:
            issues.append(f"{case_id}: invalid difficulty {difficulty}")
        else:
            difficulty_counts[difficulty] += 1
        if split not in SPLITS:
            issues.append(f"{case_id}: invalid dataset_split {split}")
        else:
            split_counts[split] += 1
        issues.extend(_validate_case(raw))
        try:
            resolved = _resolve_case(raw)
        except (TypeError, ValueError) as exc:
            issues.append(f"{case_id}: {exc}")
            continue
        if not resolved.get("group_members"):
            issues.append(f"{case_id}: resolved group_members is empty")

    declared_difficulties = manifest.get("difficulty_counts") or {}
    for difficulty, count in difficulty_counts.items():
        if int(declared_difficulties.get(difficulty) or 0) != count:
            issues.append(
                f"difficulty {difficulty}: manifest declares "
                f"{declared_difficulties.get(difficulty)}, found {count}"
            )
    declared_splits = manifest.get("split_counts") or {}
    for split, count in split_counts.items():
        if int(declared_splits.get(split) or 0) != count:
            issues.append(
                f"split {split}: manifest declares {declared_splits.get(split)}, found {count}"
            )
    if issues:
        raise TaskGraphGoldenValidationError(issues)
    return {
        "schema_version": manifest.get("schema_version"),
        "evaluation_schema_version": manifest.get("evaluation_schema_version"),
        "case_count": len(raw_cases),
        "difficulty_counts": difficulty_counts,
        "split_counts": split_counts,
        "suite_hash": task_graph_suite_hash(),
    }


def task_graph_suite_hash(cases: list[dict[str, Any]] | None = None) -> str:
    payload = {
        "manifest": load_task_graph_manifest(),
        "cases": cases or list_task_graph_cases(),
    }
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return f"sha256:{hashlib.sha256(encoded).hexdigest()}"


def task_graph_case_expects_llm(case: dict[str, Any]) -> bool:
    task = case.get("task") if isinstance(case.get("task"), dict) else {}
    status = str(task.get("status") or "active").casefold()
    if task.get("has_unresolved_conflicts") or status in {
        "cancelled",
        "completed",
        "failed",
    }:
        return False
    user_plan = (
        task.get("user_execution_plan")
        if isinstance(task.get("user_execution_plan"), dict)
        else {}
    )
    if user_plan.get("mode") == "user_defined":
        return False
    if user_plan.get("mode") == "user_guided":
        subtasks = [
            item
            for item in user_plan.get("subtasks") or []
            if isinstance(item, dict)
        ]
        return any(not item.get("required_capabilities") for item in subtasks)
    return True


def _raw_cases(manifest: dict[str, Any]) -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []
    for relative in manifest.get("case_files") or []:
        bundle = _read_json(ROOT / str(relative))
        values = bundle.get("cases") if isinstance(bundle, dict) else None
        if not isinstance(values, list):
            raise TaskGraphGoldenValidationError([
                f"{relative}: case bundle must contain a cases array"
            ])
        cases.extend(item for item in values if isinstance(item, dict))
    return cases


def _resolve_case(raw: dict[str, Any]) -> dict[str, Any]:
    case = copy.deepcopy(raw)
    input_data = case.get("input") if isinstance(case.get("input"), dict) else {}
    agents = input_data.pop("agents", [])
    group_members = input_data.get("group_members")
    if not isinstance(group_members, list):
        group_members = [_agent_member(item) for item in agents if isinstance(item, dict)]
    case["task"] = copy.deepcopy(input_data.get("task") or {})
    case["group_members"] = group_members
    case["group_key"] = str(input_data.get("group_key") or f"tg_{case.get('id')}")
    case["source_agent_task_id"] = str(
        input_data.get("source_agent_task_id") or f"agent_task_{case.get('id')}"
    )
    case["source_task_id"] = input_data.get("source_task_id")
    return case


def _agent_member(agent: dict[str, Any]) -> dict[str, Any]:
    agent_id = str(agent.get("id") or "").strip()
    if not agent_id:
        raise ValueError("Agent fixture requires id")
    metadata: dict[str, Any] = {
        "enabled": bool(agent.get("enabled", True)),
        "capabilities": [
            item
            if isinstance(item, dict)
            else {"id": str(item), "name": str(item)}
            for item in agent.get("capabilities") or []
        ],
    }
    backend = agent.get("backend", "hermes")
    if backend:
        metadata["execution"] = {
            "backend": str(backend),
            "agent_key": str(agent.get("agent_key") or agent_id),
            "agent_name": str(agent.get("name") or agent_id),
            "context_policy": "provided_context_only",
            "runtime_profile": str(agent.get("runtime_profile") or "golden_oneshot"),
            "execution_mode": str(agent.get("execution_mode") or "golden_oneshot"),
            "artifact_transfer_mode": "inline",
            "timeout_seconds": 1800,
            "max_concurrency": int(agent.get("max_concurrency") or 1),
        }
    return {
        "id": agent_id,
        "displayName": str(agent.get("name") or agent_id),
        "actorType": "agent",
        "roles": [str(item) for item in agent.get("roles") or ["specialist"]],
        "metadata": metadata,
    }


def _validate_case(case: dict[str, Any]) -> list[str]:
    case_id = str(case.get("id") or "<missing>")
    issues: list[str] = []
    input_data = case.get("input")
    expectation = case.get("expectation")
    if not isinstance(input_data, dict) or not isinstance(input_data.get("task"), dict):
        issues.append(f"{case_id}: input.task is required")
    if not isinstance(expectation, dict):
        return [*issues, f"{case_id}: expectation is required"]
    outcome = expectation.get("outcome")
    if outcome not in {"ready", "blocked"}:
        issues.append(f"{case_id}: expectation.outcome must be ready or blocked")
    work_units = expectation.get("work_units") or []
    keys = [str(item.get("key") or "") for item in work_units if isinstance(item, dict)]
    if outcome == "ready" and not keys:
        issues.append(f"{case_id}: ready case requires work_units")
    if len(keys) != len(set(keys)) or any(not key for key in keys):
        issues.append(f"{case_id}: work unit keys must be unique and non-empty")
    known = set(keys)
    topology = expectation.get("topology") or {}
    for field in ("must_reach", "must_not_reach", "parallel_pairs"):
        for pair in topology.get(field) or []:
            if not isinstance(pair, list) or len(pair) != 2:
                issues.append(f"{case_id}: topology.{field} entries must be pairs")
            elif not set(str(item) for item in pair).issubset(known):
                issues.append(f"{case_id}: topology.{field} references unknown work unit")
    node_range = expectation.get("node_count_range")
    if outcome == "ready" and (
        not isinstance(node_range, list)
        or len(node_range) != 2
        or int(node_range[0]) < 1
        or int(node_range[1]) < int(node_range[0])
        or int(node_range[1]) > 8
    ):
        issues.append(f"{case_id}: ready case requires valid node_count_range within 1..8")
    return issues


def _read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise TaskGraphGoldenValidationError([f"missing file: {path}"]) from exc
    except json.JSONDecodeError as exc:
        raise TaskGraphGoldenValidationError([f"invalid JSON {path}: {exc}"]) from exc
    if not isinstance(value, dict):
        raise TaskGraphGoldenValidationError([f"{path}: root must be an object"])
    return value


__all__ = [
    "DIFFICULTIES",
    "SPLITS",
    "TaskGraphGoldenValidationError",
    "list_task_graph_cases",
    "load_task_graph_case",
    "load_task_graph_manifest",
    "task_graph_suite_hash",
    "task_graph_case_expects_llm",
    "validate_task_graph_golden_suite",
]
