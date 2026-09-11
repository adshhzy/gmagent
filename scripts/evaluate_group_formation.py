from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gmagent.group_formation.evaluation import (
    evaluate_group_formation_cases,
    evaluate_group_formation_cases_async,
)
from gmagent.group_formation.service import create_default_group_formation_service
from gmagent.group_formation.replay_evaluation import evaluate_group_formation_replays_isolated
from gmagent.group_formation.evaluation_manifest import (
    build_evaluation_manifest, content_fingerprint, enforce_configuration_lock,
)
from gmagent.integration_store import IntegrationStore


def semantic_corpus_paths(root: Path, holdout_file: Path | None = None) -> dict[str, Path]:
    """Resolve the full experiment corpus without opening holdout contents."""
    return {
        "dev": root / "group_formation_eval/live_replay_cases.json",
        "blind": (holdout_file if holdout_file is not None
                  else root / "group_formation_eval/blind_replay_cases.json"),
    }


def load_selected_datasets(corpus_paths: dict[str, Path], split: str) -> dict[str, dict]:
    """Only explicit blind/all selection deserializes holdout case contents."""
    selected = corpus_paths.values() if split == "all" else [corpus_paths[split]]
    return {str(path.resolve()): json.loads(path.read_text(encoding="utf-8")) for path in selected}


def print_report(result: dict, rendered: str) -> None:
    """Keep JSON stdout valid even on legacy Windows console encodings.

    The UTF-8 artifact is already saved by the caller. ASCII JSON escapes
    preserve all Unicode values without changing the measurements or gates.
    """
    try:
        print(rendered)
    except UnicodeEncodeError:
        print(json.dumps(result, ensure_ascii=True, indent=2))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--env-file", type=Path, help="load provider configuration without importing server.py")
    parser.add_argument(
        "--llm",
        action="store_true",
        help="run recommendations through the structured-LLM path",
    )
    parser.add_argument(
        "--force-mock",
        action="store_true",
        help="use the deterministic development mock for --llm or --multi-turn",
    )
    parser.add_argument("--multi-turn", action="store_true", help="replay persisted 3-6 turn sessions")
    parser.add_argument("--semantic-suite", action="store_true", help="run free-form semantic replay cases; requires real LLM turns")
    parser.add_argument("--split", choices=("dev", "blind", "all"), default="dev",
                        help="semantic split; blind is not loaded by the default development run")
    parser.add_argument("--holdout-file", type=Path,
                        help="explicit semantic holdout corpus; omitted preserves the original exposed baseline holdout")
    parser.add_argument("--experiment-version", choices=("stage6", "stage7"), default="stage6",
                        help="report label only; stage7 runs must explicitly choose stage7; acceptance thresholds are unchanged")
    parser.add_argument("--case-id", action="append", default=[], help="select a golden case id; repeat to select several")
    parser.add_argument("--limit", type=int, help="limit the number of unique golden cases")
    parser.add_argument("--repeat", type=int, help="repeat each selected case; default 3 for semantic, otherwise 1")
    parser.add_argument("--config-lock", type=Path, help="create or verify a nonsecret frozen experiment configuration")
    parser.add_argument("--concurrency", type=int, default=1, help="isolated case/repeat workers; default serial; included in configuration lock")
    parser.add_argument("--gate", choices=("quality", "performance", "release"), default="quality",
                        help="exit verdict: scoped core quality, quality plus 8s p95, or full 60-case/3-repeat release")
    parser.add_argument("--output", type=Path, help="write the JSON report to this path")
    parser.add_argument("--progress", action="store_true", help="emit per-case replay progress as JSON lines to stderr")
    args = parser.parse_args()
    if args.env_file:
        for raw_line in args.env_file.read_text(encoding="utf-8-sig").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            if key:
                os.environ.setdefault(key, value.strip().strip('"').strip("'"))
    if args.semantic_suite:
        args.multi_turn = True
    elif args.split != "dev" or args.holdout_file is not None:
        parser.error("--split and --holdout-file require --semantic-suite")
    args.repeat = args.repeat if args.repeat is not None else (3 if args.semantic_suite else 1)
    if args.force_mock and not (args.llm or args.multi_turn):
        parser.error("--force-mock requires --llm or --multi-turn")
    if args.repeat < 1 or args.concurrency < 1 or (args.limit is not None and args.limit < 1):
        parser.error("--limit, --repeat and --concurrency must be positive")
    if not args.multi_turn and (args.concurrency != 1 or args.gate != "quality"):
        parser.error("--concurrency and --gate require --multi-turn or --semantic-suite")
    corpus_paths = (semantic_corpus_paths(ROOT, args.holdout_file) if args.semantic_suite else {
        "regression": ROOT / "group_formation_eval" / ("replay_cases.json" if args.multi_turn else "cases.json"),
    })
    if any(not path.is_file() for path in corpus_paths.values()):
        parser.error("all full experiment corpus files must exist, including the configured holdout")
    loaded = load_selected_datasets(corpus_paths, args.split if args.semantic_suite else "regression")
    # Keep familiar basename keys for in-repository corpora. Absolute paths are
    # retained only when colliding external filenames would otherwise hide one.
    basenames = [Path(path).name for path in loaded]
    datasets = {(Path(path).name if basenames.count(Path(path).name) == 1 else path): dataset
                for path, dataset in loaded.items()}
    cases = [case for dataset in datasets.values() for case in dataset["cases"]]
    if args.case_id:
        selected_ids = set(args.case_id)
        unknown = selected_ids - {case["id"] for case in cases}
        if unknown:
            parser.error("unknown --case-id: " + ", ".join(sorted(unknown)))
        cases = [case for case in cases if case["id"] in selected_ids]
    cases = cases[:args.limit] if args.limit else cases
    # Never write replay sessions to the application's data directory.
    with TemporaryDirectory(prefix="group-formation-eval-") as directory:
        store = IntegrationStore(Path(directory) / "evaluation.sqlite3")
        service = create_default_group_formation_service(store=store)
        try:
            manifest = build_evaluation_manifest(service, ROOT, force_mock=args.force_mock,
                                                 concurrency=args.concurrency,
                                                 corpus_paths=list(corpus_paths.values()))
            if args.config_lock:
                try:
                    manifest["configurationLockStatus"] = enforce_configuration_lock(args.config_lock, manifest)
                except ValueError as exc:
                    parser.error(str(exc))
            else:
                manifest["configurationLockStatus"] = "not_requested"
            if args.multi_turn:
                def service_factory():
                    return create_default_group_formation_service(
                        store=IntegrationStore(Path(directory) / f"case-{uuid4().hex}.sqlite3"),
                    )
                result = asyncio.run(evaluate_group_formation_replays_isolated(
                    service_factory, cases, force_mock=args.force_mock, repeat=args.repeat,
                    concurrency=args.concurrency,
                    progress=(
                        lambda event: print(json.dumps(event, ensure_ascii=False), file=sys.stderr, flush=True)
                    ) if args.progress else None,
                ))
            else:
                repeated_cases = [
                    {**case, "id": f"{case['id']}#{repetition + 1}"}
                    if args.repeat > 1 else case
                    for repetition in range(args.repeat) for case in cases
                ]
                result = (
                    asyncio.run(evaluate_group_formation_cases_async(
                        service, repeated_cases, force_mock=args.force_mock,
                    ))
                    if args.llm else evaluate_group_formation_cases(service, repeated_cases)
                )
            result["experiment"] = {
                **manifest,
                "split": args.split if args.semantic_suite else "regression",
                "experimentVersion": args.experiment_version,
                "holdoutFile": str(corpus_paths["blind"].resolve()) if args.semantic_suite else None,
                "datasetFingerprints": {name: content_fingerprint(dataset) for name, dataset in datasets.items()},
                "datasetVersions": {name: dataset.get("datasetVersion", dataset.get("schemaVersion"))
                                    for name, dataset in datasets.items()},
                "selectedCaseIds": [case["id"] for case in cases],
                "selectedCasesFingerprint": content_fingerprint(cases),
                "repeat": args.repeat,
            }
            ending_manifest = build_evaluation_manifest(service, ROOT, force_mock=args.force_mock,
                                                        concurrency=args.concurrency,
                                                        corpus_paths=list(corpus_paths.values()))
            unchanged_configuration = (
                manifest["configurationFingerprint"] == ending_manifest["configurationFingerprint"]
            )
            result["experiment"]["configurationUnchangedAtEnd"] = unchanged_configuration
            result["experiment"]["endingConfigurationFingerprint"] = ending_manifest["configurationFingerprint"]
            if args.multi_turn:
                result["qualityGates"]["configurationUnchangedAtEnd"] = unchanged_configuration
                result["coreQualityPassed"] = all(result["qualityGates"].values())
                result["releaseEvidenceGates"]["coreQuality"] = result["coreQualityPassed"]
                result["releaseEvidenceGates"]["configurationFrozen"] = bool(args.config_lock)
                result["releaseEvidencePassed"] = all(result["releaseEvidenceGates"].values())
                result["llmReleaseEvidencePassed"] = result["releaseEvidencePassed"]
                result["productionReadinessEvidence"] = False
                result["exitGate"] = args.gate
                result["passed"] = (
                    result["releaseEvidencePassed"] if args.gate == "release"
                    else result["coreQualityPassed"] and result["performancePassed"] if args.gate == "performance"
                    else result["coreQualityPassed"]
                )
        finally:
            store.close()
    rendered = json.dumps(result, ensure_ascii=False, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered + "\n", encoding="utf-8")
    print_report(result, rendered)
    if not result["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
