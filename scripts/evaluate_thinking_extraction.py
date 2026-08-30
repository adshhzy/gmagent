from __future__ import annotations

"""Compare DeepSeek thinking modes on oracle-routed task fact extraction.

This diagnostic deliberately supplies the golden track-to-message boundary but
never supplies golden field values.  It therefore isolates contract/fact
extraction from upstream track discovery and downstream action arbitration.
Full-chain evaluation remains the source of truth for end-to-end quality.
"""

import argparse
import asyncio
import json
import os
import statistics
import sys
import time
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gmagent.evaluation import _score_track_fields
from gmagent.intent_v65.task_contract_compiler import compile_task_contracts
from gmagent.presets import load_preset


DEFAULT_CASES = (
    "extreme_production_chat_release_cancellation",
    "extreme_ambiguous_reference_resolution",
    "medium_interleaved_release_and_pricing",
    "medium_deadline_conflict_with_authority",
    "extreme_four_track_incident_and_planning",
    "hard_production_chat_retracted_customer_notice",
    "hard_production_chat_refund_recovery_and_notice",
)


def _load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def _human_directory(case: dict[str, Any]) -> tuple[list[dict[str, str]], list[str]]:
    directory: list[dict[str, str]] = []
    refs: list[str] = []
    for raw in case.get("group_members") or []:
        actor_type = str(
            raw.get("actorType") or raw.get("actor_type") or "human"
        ).casefold()
        if actor_type == "agent":
            continue
        item = {
            "id": str(raw.get("id") or ""),
            "name": str(raw.get("name") or ""),
            "display_name": str(
                raw.get("displayName") or raw.get("display_name") or ""
            ),
            "role": str(raw.get("role") or ""),
        }
        directory.append(item)
        for value in (item["id"], item["name"], item["display_name"]):
            if value and value not in refs:
                refs.append(value)
    return directory, refs


def _payload(case: dict[str, Any]) -> tuple[dict[str, Any], list[int], list[str], list[str]]:
    messages = [
        {
            "id": str(item["id"]),
            "author": str(item.get("author") or ""),
            "text": str(item.get("text") or "")[:1200],
        }
        for item in case.get("messages") or []
    ][-24:]
    evidence_ids = [item["id"] for item in messages]
    evidence_set = set(evidence_ids)
    tracks = case.get("tracks") or case.get("evaluation", {}).get("tracks") or []
    indexes = list(range(len(tracks)))
    target_deltas = []
    for index, track in enumerate(tracks):
        target_evidence = [
            str(value)
            for value in (track.get("final_task") or {}).get("evidence_message_ids") or []
            if str(value) in evidence_set
        ]
        target_deltas.append({
            "delta_index": index,
            "identity": {
                "link_type": "none",
                "link_id": None,
                # Opaque identity prevents an English track key from leaking
                # field meaning while preserving deterministic coverage.
                "intent_key": f"oracle_track_{index}",
            },
            "task_kind": "general",
            "field_ops": [],
            "evidence_message_ids": target_evidence,
        })
    directory, member_refs = _human_directory(case)
    current = messages[-1] if messages else {"id": "none", "author": "", "text": ""}
    return ({
        "message": current,
        "target_deltas": target_deltas,
        "current_work": [],
        "evidence_messages": messages,
        "human_directory": directory,
    }, indexes, evidence_ids, member_refs)


def _actual_contract(contract: Any) -> dict[str, Any]:
    data: dict[str, Any] = defaultdict(list)
    evidence: list[str] = []

    def remember(values: Any) -> None:
        for value in values or ():
            if value not in evidence:
                evidence.append(value)

    for field in ("objective", "deliverable", "deadline", "priority"):
        fact = getattr(contract, field)
        if fact is not None:
            data[field] = fact.value
            remember(fact.evidence_message_ids)
    title = contract.title.value if contract.title is not None else ""
    if contract.title is not None:
        remember(contract.title.evidence_message_ids)
    for field in ("accountable_owner", "execution_owner"):
        fact = getattr(contract, field)
        if fact is not None:
            data[field] = fact.member_ref
            remember(fact.evidence_message_ids)
    facet_map = {"dependency": "dependencies", "risk": "risks"}
    for fact in contract.requirement_facts:
        remember(fact.evidence_message_ids)
        for facet in fact.facets:
            key = facet_map.get(facet, facet)
            if key in {"title", "objective", "deliverable", "deadline"}:
                data.setdefault(key, fact.value)
            elif fact.value not in data[key]:
                data[key].append(fact.value)
    for fact in contract.role_facts:
        remember(fact.evidence_message_ids)
        for role in fact.roles:
            if fact.member_ref not in data[role]:
                data[role].append(fact.member_ref)
    data["evidence_message_ids"] = evidence
    return {"title": title, "data": dict(data)}


def _percentile(values: list[float], ratio: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round((len(ordered) - 1) * ratio)))
    return round(ordered[index], 1)


def _summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    successful = [row for row in rows if row.get("status") == "succeeded"]
    scores = [float(track["score"]) for row in successful for track in row["tracks"]]
    latencies = [float(row["latency_ms"]) for row in rows]
    successful_latencies = [float(row["latency_ms"]) for row in successful]
    input_tokens = sum(int(row.get("input_tokens") or 0) for row in rows)
    output_tokens = sum(int(row.get("output_tokens") or 0) for row in rows)
    fields: dict[str, list[float]] = defaultdict(list)
    for row in successful:
        for track in row["tracks"]:
            for item in track["field_details"]:
                fields[item["field"]].append(float(item["ratio"]))
    return {
        "calls": len(rows),
        "successful_calls": len(successful),
        "structured_success_rate": round(len(successful) / len(rows), 4) if rows else 0,
        "mean_track_score": round(statistics.fmean(scores), 4) if scores else 0,
        "field_ratios": {
            key: round(statistics.fmean(values), 4)
            for key, values in sorted(fields.items())
        },
        "latency_ms": {
            "mean": round(statistics.fmean(latencies), 1) if latencies else 0,
            "p50": _percentile(latencies, 0.50),
            "p90": _percentile(latencies, 0.90),
            "max": round(max(latencies), 1) if latencies else 0,
            "successful_mean": (
                round(statistics.fmean(successful_latencies), 1)
                if successful_latencies else 0
            ),
        },
        "tokens": {
            "input": input_tokens,
            "output": output_tokens,
            "total": input_tokens + output_tokens,
            "mean_input_per_call": round(input_tokens / len(rows), 1) if rows else 0,
            "mean_output_per_call": round(output_tokens / len(rows), 1) if rows else 0,
        },
    }


async def _run(args: argparse.Namespace) -> dict[str, Any]:
    os.environ["DEEPSEEK_THINKING_MODE"] = args.thinking
    if args.thinking == "enabled":
        os.environ["DEEPSEEK_REASONING_EFFORT"] = args.effort
    rows: list[dict[str, Any]] = []
    for repeat in range(1, args.repeats + 1):
        for case_id in args.cases:
            case = load_preset(case_id, source="golden")
            payload, indexes, evidence_ids, member_refs = _payload(case)
            started = time.perf_counter()
            try:
                result, meta = await compile_task_contracts(
                    payload,
                    delta_indexes=indexes,
                    evidence_ids=evidence_ids,
                    member_refs=member_refs,
                    model=args.model,
                    force_mock=False,
                )
                contracts = {item.delta_index: item for item in result.contracts}
                track_rows = []
                for index, expected in enumerate(case.get("tracks") or []):
                    actual = _actual_contract(contracts[index])
                    score, details, diagnostics = _score_track_fields(expected, actual)
                    track_rows.append({
                        "track_key": expected.get("track_key"),
                        "score": round(score, 4),
                        "field_details": details,
                        "diagnostics": diagnostics,
                        "actual": actual,
                    })
                usage = meta.get("usage") or {}
                row = {
                    "case_id": case_id,
                    "repeat": repeat,
                    "status": "succeeded",
                    "latency_ms": round((time.perf_counter() - started) * 1000, 1),
                    "input_tokens": int(usage.get("input_tokens") or 0),
                    "output_tokens": int(usage.get("output_tokens") or 0),
                    "thinking_mode": meta.get("thinking_mode"),
                    "reasoning_effort": meta.get("reasoning_effort"),
                    "attempt_count": meta.get("attempt_count"),
                    "reasoning_content_length": meta.get("reasoning_content_length"),
                    "assistant_content_length": meta.get("assistant_content_length"),
                    "tool_call_count": meta.get("tool_call_count"),
                    "tracks": track_rows,
                }
            except Exception as exc:
                failure_meta = getattr(exc, "planner_meta", {}) or {}
                usage = failure_meta.get("usage") or {}
                row = {
                    "case_id": case_id,
                    "repeat": repeat,
                    "status": "failed",
                    "latency_ms": round((time.perf_counter() - started) * 1000, 1),
                    "input_tokens": int(usage.get("input_tokens") or 0),
                    "output_tokens": int(usage.get("output_tokens") or 0),
                    "attempt_count": failure_meta.get("attempt_count"),
                    "finish_reason": failure_meta.get("finish_reason"),
                    "error": f"{type(exc).__name__}: {exc}",
                    "tracks": [],
                }
            rows.append(row)
            print(json.dumps({
                "case_id": case_id,
                "repeat": repeat,
                "status": row["status"],
                "latency_ms": row["latency_ms"],
            }, ensure_ascii=False), flush=True)
    return {
        "experiment": "deepseek_thinking_oracle_task_extraction",
        "created_at": datetime.now(UTC).isoformat(),
        "model": args.model,
        "thinking_mode": args.thinking,
        "reasoning_effort": args.effort if args.thinking == "enabled" else None,
        "cases": args.cases,
        "repeats": args.repeats,
        "oracle_contract": {
            "track_boundary": "golden evidence_message_ids",
            "golden_field_values_exposed": False,
            "purpose": "isolate field extraction from track discovery and action arbitration",
        },
        "summary": _summary(rows),
        "runs": rows,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--thinking", choices=("disabled", "enabled"), required=True)
    parser.add_argument("--effort", choices=("low", "high", "max"), default="high")
    parser.add_argument("--model", default="deepseek:deepseek-v4-flash")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--cases", nargs="+", default=list(DEFAULT_CASES))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    _load_dotenv(root / ".env")
    result = asyncio.run(_run(args))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(result, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(json.dumps(result["summary"], ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
