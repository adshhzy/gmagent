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
V2_FACT_FIELDS = {
    "requirements": "statement",
    "prerequisites": "condition",
    "risks": "scenario",
}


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
    items = [
        *[dict(item, __work_type="task") for item in snapshot.get("tasks") or []],
        *[dict(item, __work_type="candidate") for item in snapshot.get("candidates") or []],
    ]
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


def _v2_gold_index(payload: dict[str, Any]) -> dict[str, dict[str, dict[str, Any]]]:
    """Index independently reviewed V2 truth without projecting legacy fields."""
    return {
        str(case["case_id"]): {
            str(track["track_key"]): track
            for track in case.get("tracks") or []
        }
        for case in payload.get("cases") or []
    }


def _v2_gold_fact_view(track: dict[str, Any]) -> dict[str, list[str]]:
    return {
        facet: [
            str(item[value_key])
            for item in track.get(facet) or []
        ]
        for facet, value_key in V2_FACT_FIELDS.items()
    }


def _native_v2_contracts(run: dict[str, Any]) -> list[dict[str, Any]]:
    contracts: list[dict[str, Any]] = []
    for call in (run.get("snapshot") or {}).get("llm_calls") or []:
        if str(call.get("task_contract_ontology_version")) != "2":
            continue
        compilation = call.get("task_contract_compilation") or {}
        contracts.extend(
            item.get("canonical") or {}
            for item in compilation.get("contracts") or []
        )
    return contracts


def _native_v2_fact_view(
    contracts: list[dict[str, Any]],
    actual_task: dict[str, Any],
) -> dict[str, list[str]]:
    """Select the latest native canonical snapshot for one final work item."""
    actual_title = str(actual_task.get("title") or "")
    best: tuple[float, int, dict[str, Any]] | None = None
    for index, canonical in enumerate(contracts):
        title = str(((canonical.get("title") or {}).get("value")) or "")
        similarity = _semantic_similarity(actual_title, title)
        candidate = (similarity, index, canonical)
        if similarity >= 0.35 and (best is None or candidate[:2] >= best[:2]):
            best = candidate
    return _v2_gold_fact_view(best[2] if best else {})


def _native_v7_fact_view(
    run: dict[str, Any],
    actual_id: str | None,
    actual_task: dict[str, Any],
) -> dict[str, list[str]] | None:
    """Read the authoritative persisted V7 state by exact work identity."""

    if actual_id is None:
        return None
    snapshot = run.get("snapshot") or {}
    states = (
        snapshot.get("native_task_contracts")
        or snapshot.get("nativeTaskContracts")
        or {}
    )
    aliases = (
        snapshot.get("native_task_contract_aliases")
        or snapshot.get("nativeTaskContractAliases")
        or {}
    )
    work_ref = f"{actual_task.get('__work_type')}:{actual_id}"
    seen: set[str] = set()
    while work_ref in aliases and work_ref not in seen:
        seen.add(work_ref)
        work_ref = str(aliases[work_ref])
    state = states.get(work_ref)
    if not isinstance(state, dict):
        return None
    result = {"requirements": [], "prerequisites": [], "risks": []}
    for stored in state.get("facts") or []:
        if not isinstance(stored, dict) or not stored.get("active"):
            continue
        fact = stored.get("fact") or {}
        kind = str(fact.get("kind") or "")
        value = fact.get("value")
        if kind == "requirement" and value:
            result["requirements"].append(str(value))
        elif kind == "prerequisite" and value:
            result["prerequisites"].append(str(value))
        elif kind == "risk" and value:
            result["risks"].append(str(value))
    return result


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


def _track_pairs(
    summary: dict[str, Any],
    expected_tracks: dict[str, dict[str, Any]],
    actual_tasks: dict[str, dict[str, Any]],
) -> list[tuple[str | None, str | None]]:
    """Preserve scorer matches, then pair remaining tracks by their titles."""
    final_outcome = (summary.get("sections") or {}).get("final_outcome") or {}
    matches = final_outcome.get("matches") or []
    result = [
        (str(match.get("track_key")), str(match.get("actual_id")))
        for match in matches
        if match.get("track_key") and match.get("actual_id")
    ]
    used_expected = {item[0] for item in result}
    used_actual = {item[1] for item in result}
    remaining_expected = [key for key in expected_tracks if key not in used_expected]
    scored_unmatched_actual = [
        str(key) for key in final_outcome.get("unmatched_actual") or []
    ]
    remaining_actual = [
        key
        for key in scored_unmatched_actual
        if key in actual_tasks and key not in used_actual
    ]

    candidates = sorted(
        [
            (
            _semantic_similarity(
                str(expected_tracks[track_key].get("canonical_title") or track_key),
                str(actual_tasks[actual_id].get("title") or actual_id),
            ),
            track_key,
            actual_id,
            )
            for track_key in remaining_expected
            for actual_id in remaining_actual
        ],
        reverse=True,
    )
    for similarity, track_key, actual_id in candidates:
        if similarity < 0.35 or track_key in used_expected or actual_id in used_actual:
            continue
        result.append((track_key, actual_id))
        used_expected.add(track_key)
        used_actual.add(actual_id)

    result.extend((key, None) for key in expected_tracks if key not in used_expected)
    result.extend((None, key) for key in remaining_actual if key not in used_actual)
    return result


def analyze(
    job_dir: Path,
    cases: dict[str, dict[str, Any]],
    *,
    case_ids: set[str] | None = None,
    v2_gold: dict[str, Any] | None = None,
) -> dict[str, Any]:
    runs = [
        json.loads(path.read_text(encoding="utf-8-sig"))
        for path in sorted((job_dir / "cases").glob("*.json"))
        if case_ids is None or path.stem.rsplit("__r", 1)[0] in case_ids
    ]
    dimensions = {name: {"p": [], "r": [], "f1": []} for name in (
        "requirements", "prerequisites", "risks",
    )}
    supported_dimensions = {name: {"p": [], "r": [], "f1": []} for name in (
        "requirements", "prerequisites", "risks",
    )}
    native_dimensions = {name: {"p": [], "r": [], "f1": []} for name in (
        "requirements", "prerequisites", "risks",
    )}
    fact_counts = {
        name: {"expected": 0, "actual": 0, "supported_tracks": 0}
        for name in dimensions
    }
    native_fact_counts = {
        name: {"expected": 0, "actual": 0, "supported_tracks": 0}
        for name in dimensions
    }
    native_contract_tracks = 0
    native_contract_versions: dict[str, int] = {}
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
    v2_tracks = _v2_gold_index(v2_gold or {})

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
            str(track.get("track_key")): track
            for track in (cases.get(case_id) or {}).get("tracks") or []
        }
        actual_tasks = _task_map(run)
        native_contracts = _native_v2_contracts(run)
        run_f1: list[float] = []
        for track_key, actual_id in _track_pairs(summary, expected_tracks, actual_tasks):
            if v2_gold is not None:
                expected = _v2_gold_fact_view(
                    (v2_tracks.get(case_id) or {}).get(str(track_key), {})
                )
            else:
                expected = _fact_view(
                    (expected_tracks.get(str(track_key)) or {}).get("final_task") or {}
                )
            actual_task = actual_tasks.get(str(actual_id), {})
            actual = _fact_view(actual_task)
            for name in dimensions:
                precision, recall, f1 = _semantic_list_metrics(expected[name], actual[name])
                dimensions[name]["p"].append(precision)
                dimensions[name]["r"].append(recall)
                dimensions[name]["f1"].append(f1)
                run_f1.append(f1)
                fact_counts[name]["expected"] += len(expected[name])
                fact_counts[name]["actual"] += len(actual[name])
                if expected[name] or actual[name]:
                    fact_counts[name]["supported_tracks"] += 1
                    supported_dimensions[name]["p"].append(precision)
                    supported_dimensions[name]["r"].append(recall)
                    supported_dimensions[name]["f1"].append(f1)
            native_v7 = _native_v7_fact_view(run, actual_id, actual_task)
            native = (
                native_v7
                if native_v7 is not None
                else _native_v2_fact_view(native_contracts, actual_task)
                if native_contracts and track_key is not None
                else None
            )
            if native is not None and track_key is not None:
                version = "7" if native_v7 is not None else "2"
                native_contract_versions[version] = (
                    native_contract_versions.get(version, 0) + 1
                )
                if any(native.values()):
                    native_contract_tracks += 1
                for name in dimensions:
                    precision, recall, f1 = _semantic_list_metrics(
                        expected[name], native[name]
                    )
                    native_fact_counts[name]["expected"] += len(expected[name])
                    native_fact_counts[name]["actual"] += len(native[name])
                    if expected[name] or native[name]:
                        native_fact_counts[name]["supported_tracks"] += 1
                        native_dimensions[name]["p"].append(precision)
                        native_dimensions[name]["r"].append(recall)
                        native_dimensions[name]["f1"].append(f1)
            if actual_id is not None:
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
    supported_flat_f1 = [
        score for item in supported_dimensions.values() for score in item["f1"]
    ]
    native_flat_f1 = [
        score for item in native_dimensions.values() for score in item["f1"]
    ]
    return {
        "job_dir": str(job_dir),
        "gold_source": (
            "independent_v2_contract"
            if v2_gold is not None
            else "legacy_projected_view"
        ),
        "valid_runs": valid_runs,
        "standard": {
            "average_score": _mean(standard_scores),
            "strict_pass_rate": round(strict_passes / valid_runs, 4) if valid_runs else 0.0,
            "commercial_pass_rate": round(commercial_passes / valid_runs, 4) if valid_runs else 0.0,
        },
        "orthogonal_contract": {
            name: {metric: _mean(values) for metric, values in scores.items()}
            for name, scores in dimensions.items()
        } | {
            "macro_fact_f1": _mean(flat_f1),
            "interpretation": "includes empty-empty agreement",
        },
        "supported_orthogonal_contract": {
            name: {
                **{metric: _mean(values) for metric, values in scores.items()},
                **fact_counts[name],
            }
            for name, scores in supported_dimensions.items()
        } | {
            "macro_fact_f1": _mean(supported_flat_f1),
            "interpretation": "excludes facets where expected and actual are both empty",
        },
        "native_contract": ({
            name: {
                **{metric: _mean(values) for metric, values in scores.items()},
                **native_fact_counts[name],
            }
            for name, scores in native_dimensions.items()
        } | {
            "macro_fact_f1": _mean(native_flat_f1),
            "mapped_tracks": native_contract_tracks,
            "versions": native_contract_versions,
            "interpretation": "authoritative native V7 state, falling back to V2 snapshots for historical runs",
        }) if native_contract_versions or native_contract_tracks else None,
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
    parser.add_argument(
        "--v2-gold",
        type=Path,
        help="independently reviewed V2 contract truth",
    )
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    cases = _case_index(args.golden_root)
    case_ids = None
    if args.cohort:
        cohorts = json.loads(
            (args.golden_root / "cohorts.json").read_text(encoding="utf-8-sig")
        )["cohorts"]
        case_ids = set(cohorts[args.cohort]["case_ids"])
    v2_gold = (
        json.loads(args.v2_gold.read_text(encoding="utf-8-sig"))
        if args.v2_gold
        else None
    )
    reports = [
        analyze(path, cases, case_ids=case_ids, v2_gold=v2_gold)
        for path in args.job_dirs
    ]
    payload = {"schema_version": "1.0", "reports": reports}
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    if args.output:
        args.output.write_text(text + "\n", encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
