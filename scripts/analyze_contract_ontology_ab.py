from __future__ import annotations

"""Compare task-contract runs through an ontology-neutral requirements view."""

import argparse
import json
import statistics
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from gmagent.evaluation import _semantic_list_metrics, _semantic_similarity


FACT_FIELDS = ("constraints", "dependencies", "risks", "acceptance_criteria")


def _case_index(root: Path) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for path in root.rglob("*.json"):
        if path.name in {"manifest.json", "cohorts.json", "evaluation_contracts.json"}:
            continue
        try:
            case = json.loads(path.read_text(encoding="utf-8-sig"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            continue
        if case.get("id"):
            result[str(case["id"])] = case
    return result


def _task_map(run: dict[str, Any]) -> dict[str, dict[str, Any]]:
    snapshot = run.get("snapshot") or {}
    items = [*(snapshot.get("tasks") or []), *(snapshot.get("candidates") or [])]
    return {str(item.get("id")): item for item in items if item.get("id")}


def _dedupe_semantic(values: list[Any]) -> list[str]:
    result: list[str] = []
    for value in map(str, values):
        if not any(_semantic_similarity(value, existing) >= 0.75 for existing in result):
            result.append(value)
    return result


def _fact_view(task: dict[str, Any]) -> dict[str, list[str]]:
    return {
        "requirements": _dedupe_semantic([
            *(task.get("constraints") or []),
            *(task.get("acceptance_criteria") or []),
        ]),
        "prerequisites": list(map(str, task.get("dependencies") or [])),
        "risks": list(map(str, task.get("risks") or [])),
    }


def _cross_facet_overlap(task: dict[str, Any]) -> tuple[int, int]:
    exact = 0
    semantic = 0
    for left_index, left_field in enumerate(FACT_FIELDS):
        for right_field in FACT_FIELDS[left_index + 1:]:
            for left in map(str, task.get(left_field) or []):
                for right in map(str, task.get(right_field) or []):
                    similarity = _semantic_similarity(left, right)
                    exact += int(similarity == 1.0)
                    semantic += int(similarity >= 0.5)
    return exact, semantic


def _mean(values: list[float]) -> float:
    return round(statistics.fmean(values), 4) if values else 0.0


def analyze(
    job_dir: Path,
    cases: dict[str, dict[str, Any]],
    *,
    case_ids: set[str] | None = None,
) -> dict[str, Any]:
    runs = [
        json.loads(path.read_text(encoding="utf-8-sig"))
        for path in sorted((job_dir / "cases").glob("*.json"))
        if case_ids is None or path.stem.rsplit("__r", 1)[0] in case_ids
    ]
    dimensions = {name: {"p": [], "r": [], "f1": []} for name in (
        "requirements", "prerequisites", "risks",
    )}
    exact_duplicates = 0
    semantic_overlaps = 0
    task_count = 0
    contract_latencies: list[float] = []
    contract_input_tokens = 0
    contract_output_tokens = 0
    ontology_versions: dict[str, int] = {}
    standard_scores: list[float] = []
    strict_passes = commercial_passes = valid_runs = 0
    per_run: list[dict[str, Any]] = []

    for run in runs:
        summary = run.get("summary") or {}
        if not summary.get("model_run_valid"):
            continue
        valid_runs += 1
        standard_scores.append(float(summary.get("total_score") or 0))
        strict_passes += int(bool(summary.get("strict_gold_pass")))
        commercial_passes += int(bool(summary.get("commercial_case_pass")))
        case_id = str(summary.get("case_id") or "")
        expected_tracks = {
            str(track.get("track_key")): track.get("final_task") or {}
            for track in (cases.get(case_id) or {}).get("tracks") or []
        }
        actual_tasks = _task_map(run)
        run_f1: list[float] = []
        matches = (((summary.get("sections") or {}).get("final_outcome") or {}).get("matches") or [])
        for match in matches:
            expected = _fact_view(expected_tracks.get(str(match.get("track_key")), {}))
            actual_task = actual_tasks.get(str(match.get("actual_id")), {})
            actual = _fact_view(actual_task)
            for name in dimensions:
                precision, recall, f1 = _semantic_list_metrics(expected[name], actual[name])
                dimensions[name]["p"].append(precision)
                dimensions[name]["r"].append(recall)
                dimensions[name]["f1"].append(f1)
                run_f1.append(f1)
            exact, semantic = _cross_facet_overlap(actual_task)
            exact_duplicates += exact
            semantic_overlaps += semantic
            task_count += 1

        for call in (run.get("snapshot") or {}).get("llm_calls") or []:
            contract_meta = call.get("task_contract_compiler_meta") or {}
            if not contract_meta:
                continue
            contract_latencies.append(float(contract_meta.get("latency_ms") or 0))
            usage = contract_meta.get("usage") or {}
            contract_input_tokens += int(usage.get("input_tokens") or 0)
            contract_output_tokens += int(usage.get("output_tokens") or 0)
            version = str(call.get("task_contract_ontology_version") or "unknown")
            ontology_versions[version] = ontology_versions.get(version, 0) + 1
        per_run.append({
            "run_id": summary.get("run_id"),
            "score": summary.get("total_score"),
            "orthogonal_fact_f1": _mean(run_f1),
        })

    flat_f1 = [score for item in dimensions.values() for score in item["f1"]]
    return {
        "job_dir": str(job_dir),
        "valid_runs": valid_runs,
        "standard": {
            "average_score": _mean(standard_scores),
            "strict_pass_rate": round(strict_passes / valid_runs, 4) if valid_runs else 0.0,
            "commercial_pass_rate": round(commercial_passes / valid_runs, 4) if valid_runs else 0.0,
        },
        "orthogonal_contract": {
            name: {metric: _mean(values) for metric, values in scores.items()}
            for name, scores in dimensions.items()
        } | {"macro_fact_f1": _mean(flat_f1)},
        "cross_facet": {
            "matched_tasks": task_count,
            "exact_duplicate_pairs": exact_duplicates,
            "semantic_overlap_pairs_at_0_5": semantic_overlaps,
            "semantic_overlap_pairs_per_task": round(semantic_overlaps / task_count, 4) if task_count else 0.0,
        },
        "contract_compiler": {
            "calls_by_ontology_version": ontology_versions,
            "input_tokens": contract_input_tokens,
            "output_tokens": contract_output_tokens,
            "latency_p50_ms": round(statistics.median(contract_latencies), 1) if contract_latencies else 0.0,
        },
        "runs": per_run,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("job_dirs", nargs="+", type=Path)
    parser.add_argument("--golden-root", type=Path, default=Path("golden_test"))
    parser.add_argument("--cohort")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    cases = _case_index(args.golden_root)
    case_ids = None
    if args.cohort:
        cohorts = json.loads(
            (args.golden_root / "cohorts.json").read_text(encoding="utf-8-sig")
        )["cohorts"]
        case_ids = set(cohorts[args.cohort]["case_ids"])
    reports = [
        analyze(path, cases, case_ids=case_ids) for path in args.job_dirs
    ]
    payload = {"schema_version": "1.0", "reports": reports}
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    if args.output:
        args.output.write_text(text + "\n", encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
