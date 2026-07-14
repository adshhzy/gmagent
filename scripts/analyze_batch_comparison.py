from __future__ import annotations

import argparse
import json
import math
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path
from statistics import mean, median, pstdev
from typing import Any


ROOT = Path(__file__).resolve().parents[1]


def _round(value: float, digits: int = 2) -> float:
    return round(value, digits)


def _percentile(values: list[float], quantile: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = (len(ordered) - 1) * quantile
    low = math.floor(index)
    high = math.ceil(index)
    if low == high:
        return ordered[low]
    return ordered[low] + (ordered[high] - ordered[low]) * (index - low)


def _load_case_metadata() -> dict[str, dict[str, Any]]:
    metadata: dict[str, dict[str, Any]] = {}
    for difficulty in ("easy", "medium", "hard", "extreme"):
        for path in (ROOT / "golden_test" / difficulty).glob("*.json"):
            payload = json.loads(path.read_text(encoding="utf-8"))
            case_id = str(payload.get("id") or "")
            if not case_id:
                continue
            metadata[case_id] = {
                "title": payload.get("title") or case_id,
                "difficulty": payload.get("difficulty") or difficulty,
                "dataset_split": payload.get("dataset_split") or "regression",
                "generated": bool(payload.get("generated_by")),
                "tags": payload.get("tags") or [],
            }
    return metadata


def _score_group(items: list[dict[str, Any]]) -> dict[str, Any]:
    scores = [float(item.get("total_score") or 0) for item in items]
    valid = [item for item in items if item.get("model_run_valid", True)]
    valid_scores = [float(item.get("total_score") or 0) for item in valid]
    return {
        "runs": len(items),
        "average_score": _round(mean(scores)) if scores else 0,
        "score_stddev": _round(pstdev(scores)) if len(scores) > 1 else 0,
        "min_score": _round(min(scores), 1) if scores else 0,
        "max_score": _round(max(scores), 1) if scores else 0,
        "pass_rate": _round(sum(bool(item.get("case_pass")) for item in items) / len(items), 4)
        if items
        else 0,
        "valid_runs": len(valid),
        "valid_rate": _round(len(valid) / len(items), 4) if items else 0,
        "valid_average_score": _round(mean(valid_scores)) if valid_scores else 0,
    }


def _reliability(items: list[dict[str, Any]]) -> dict[str, Any]:
    calls = sum(int((item.get("reliability") or {}).get("llm_calls") or 0) for item in items)
    tokens = sum(int((item.get("reliability") or {}).get("total_tokens") or 0) for item in items)
    fallback = sum(int((item.get("reliability") or {}).get("fallback_calls") or 0) for item in items)
    failed = sum(int((item.get("reliability") or {}).get("failed_calls") or 0) for item in items)
    retries = sum(int((item.get("reliability") or {}).get("retry_count") or 0) for item in items)
    latencies = [
        float(value)
        for item in items
        for value in (item.get("reliability") or {}).get("latencies_ms") or []
    ]
    return {
        "llm_calls": calls,
        "total_tokens": tokens,
        "tokens_per_call": _round(tokens / calls, 1) if calls else 0,
        "fallback_calls": fallback,
        "fallback_rate": _round(fallback / calls, 4) if calls else 0,
        "failed_calls": failed,
        "failed_call_rate": _round(failed / calls, 4) if calls else 0,
        "retry_count": retries,
        "latency_p50_ms": _round(median(latencies), 1) if latencies else 0,
        "latency_p95_ms": _round(_percentile(latencies, 0.95), 1) if latencies else 0,
    }


def analyze_job(job_id: str, metadata: dict[str, dict[str, Any]]) -> dict[str, Any]:
    job_dir = ROOT / "evaluation_runs" / job_id
    path = job_dir / "summary.json"
    if not path.exists():
        path = job_dir / "job.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    results = [item for item in payload.get("case_results") or [] if item.get("status") == "completed"]

    by_repeat: dict[str, Any] = {}
    for repeat in sorted({int(item.get("repeat_index") or 0) for item in results}):
        repeat_items = [item for item in results if int(item.get("repeat_index") or 0) == repeat]
        by_repeat[str(repeat)] = {
            **_score_group(repeat_items),
            "reliability": _reliability(repeat_items),
        }
    repeat_averages = [float(item["average_score"]) for item in by_repeat.values()]

    def grouped(field: str) -> dict[str, Any]:
        groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for item in results:
            case_meta = metadata.get(str(item.get("case_id")), {})
            groups[str(case_meta.get(field) or item.get(field) or "unknown")].append(item)
        return {key: _score_group(value) for key, value in sorted(groups.items())}

    case_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in results:
        case_groups[str(item.get("case_id"))].append(item)
    cases = []
    for case_id, items in case_groups.items():
        metrics = _score_group(items)
        cases.append(
            {
                "case_id": case_id,
                **metadata.get(case_id, {}),
                **metrics,
                "failure_reasons": dict(
                    Counter(reason for item in items for reason in item.get("failure_reasons") or [])
                ),
                "violation_count": sum(len(item.get("violations") or []) for item in items),
            }
        )
    cases.sort(key=lambda item: (item["average_score"], -item["score_stddev"], item["case_id"]))

    section_names = ("final_outcome", "trajectory_safety", "proactive_collaboration", "turn_diagnostics")
    sections = {}
    for section in section_names:
        ratios = [float((item.get("sections") or {}).get(section, {}).get("ratio") or 0) for item in results]
        sections[section] = {
            "average_ratio": _round(mean(ratios), 4) if ratios else 0,
            "stddev": _round(pstdev(ratios), 4) if len(ratios) > 1 else 0,
        }

    return {
        "job_id": job_id,
        "model": payload.get("model"),
        "status": payload.get("status"),
        "started_at": payload.get("started_at"),
        "completed_at": payload.get("completed_at"),
        "overall": _score_group(results),
        "repeat_stability": {
            "completed_repeats": len(by_repeat),
            "mean_of_repeat_averages": _round(mean(repeat_averages)) if repeat_averages else 0,
            "repeat_average_stddev": _round(pstdev(repeat_averages)) if len(repeat_averages) > 1 else 0,
            "worst_repeat_average": _round(min(repeat_averages)) if repeat_averages else 0,
            "best_repeat_average": _round(max(repeat_averages)) if repeat_averages else 0,
        },
        "sections": sections,
        "reliability": _reliability(results),
        "by_repeat": by_repeat,
        "by_difficulty": grouped("difficulty"),
        "by_dataset_split": grouped("dataset_split"),
        "by_origin": {
            "generated": _score_group([item for item in results if metadata.get(str(item.get("case_id")), {}).get("generated")]),
            "original": _score_group([item for item in results if not metadata.get(str(item.get("case_id")), {}).get("generated")]),
        },
        "failure_reasons": dict(Counter(reason for item in results for reason in item.get("failure_reasons") or [])),
        "violation_codes": dict(
            Counter(
                str(violation.get("code") or "unknown")
                for item in results
                for violation in item.get("violations") or []
                if isinstance(violation, dict)
            )
        ),
        "worst_cases": cases[:10],
        "highest_variance_cases": sorted(cases, key=lambda item: (-item["score_stddev"], item["average_score"]))[:10],
        "cases": cases,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Compare durable GM Agent golden-set batch runs.")
    parser.add_argument("job_ids", nargs="+", help="Batch job IDs under evaluation_runs/")
    parser.add_argument("--output", type=Path, required=True, help="Destination JSON path")
    args = parser.parse_args()

    metadata = _load_case_metadata()
    output = {
        "generated_at": datetime.now(UTC).isoformat(),
        "jobs": [analyze_job(job_id, metadata) for job_id in args.job_ids],
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(output, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"output": str(args.output), "jobs": len(output["jobs"])}, ensure_ascii=False))


if __name__ == "__main__":
    main()
