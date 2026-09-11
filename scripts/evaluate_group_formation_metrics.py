"""Standalone, opt-in evaluation CLI; defaults never contact an LLM or IM."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gmagent.group_formation.metric_evaluation import (
    CALCULATORS, evaluate_metric_fixtures, evaluate_quality_single_turns, read_metric_json,
)


def _positive(value: str) -> int:
    result = int(value)
    if result < 1:
        raise argparse.ArgumentTypeError("must be positive")
    return result


def _dataset(path: Path, limit: int | None) -> tuple[dict, list[dict]]:
    payload = read_metric_json(path)
    if (payload.get("schemaVersion") != "quality-v1" or payload.get("split") != "dev"
            or payload.get("provenance") != "synthetic_curated"
            or not isinstance(payload.get("cases"), list) or not payload["cases"]):
        raise ValueError("dataset: expected_public_quality_v1_development_corpus")
    cases = payload["cases"]
    identifiers = [case.get("id") if isinstance(case, dict) else None for case in cases]
    if any(not isinstance(value, str) or not value for value in identifiers) or len(set(identifiers)) != len(cases):
        raise ValueError("dataset: invalid_or_duplicate_case_id")
    return payload, cases[:limit] if limit else cases


def _scenarios(args: argparse.Namespace) -> dict:
    from gmagent.group_formation.evaluation_manifest import build_evaluation_manifest, content_fingerprint
    from gmagent.group_formation.replay_evaluation import evaluate_group_formation_replays_isolated
    from gmagent.group_formation.service import create_default_group_formation_service
    from gmagent.integration_store import IntegrationStore

    if args.env_file:
        if args.mode != "live":
            raise ValueError("cli: env_file_requires_explicit_live_mode")
        # No server import, persistent environment edits, or credential output.
        for raw in args.env_file.read_text(encoding="utf-8-sig").splitlines():
            line = raw.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                if key.strip():
                    os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))
    if args.protocol:
        os.environ["GM_GROUP_FORMATION_LLM_PROTOCOL"] = args.protocol
    paths = {}
    if args.kind in {"single-turn", "all"}:
        paths["single-turn"] = args.single_turn_cases
    if args.kind in {"replay", "all"}:
        paths["replay"] = args.replay_cases
    selected = {kind: _dataset(path, args.limit) for kind, path in paths.items()}
    force_mock = args.mode == "mock"
    with TemporaryDirectory(prefix="group-formation-metric-eval-") as temporary:
        def factory():
            return create_default_group_formation_service(
                store=IntegrationStore(Path(temporary) / f"case-{uuid4().hex}.sqlite3"))
        manifest_service = factory()
        try:
            manifest = build_evaluation_manifest(manifest_service, ROOT, force_mock=force_mock,
                                                 concurrency=1, corpus_paths=list(paths.values()))
            cli_hash = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
            results = {}
            for kind, (_dataset_payload, cases) in selected.items():
                if kind == "single-turn":
                    results[kind] = asyncio.run(evaluate_quality_single_turns(
                        factory, cases, force_mock=force_mock, repeat=args.repeat, top_k=args.top_k))
                else:
                    results[kind] = asyncio.run(evaluate_group_formation_replays_isolated(
                        factory, cases, force_mock=force_mock, repeat=args.repeat, concurrency=1))
            ending = build_evaluation_manifest(manifest_service, ROOT, force_mock=force_mock,
                                               concurrency=1, corpus_paths=list(paths.values()))
        finally:
            manifest_service.store.close()
    unchanged = (manifest["configurationFingerprint"] == ending["configurationFingerprint"]
                 and cli_hash == hashlib.sha256(Path(__file__).read_bytes()).hexdigest())
    return {"schemaVersion": "1.0", "evaluationType": "public_development_scenarios",
            "requestedMode": args.mode, "provenance": "synthetic_curated", "split": "dev",
            "productionReadinessEvidence": False, "repeat": args.repeat,
            "passed": unchanged and all(result["passed"] for result in results.values()),
            "passMeaning": "selected_development_assertions_only_not_release_acceptance",
            "experiment": {**manifest, "metricCliSha256": cli_hash,
                           "configurationUnchangedAtEnd": unchanged,
                           "selectedCasesFingerprints": {kind: content_fingerprint(cases)
                                                         for kind, (_, cases) in selected.items()},
                           "datasets": {kind: {"datasetVersion": payload.get("datasetVersion"),
                                                "fullCaseCount": len(payload["cases"]),
                                                "selectedCaseCount": len(cases)}
                                        for kind, (payload, cases) in selected.items()}},
            "results": results,
            "limitations": ["Public development data, not a blind acceptance set.",
                            "Requested live mode is not proof of real model invocation; inspect measurements.",
                            "Temporary SQLite only. No real IM creation, invitations, or delivery are exercised."]}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    fixtures = commands.add_parser("fixtures", help="verify metric arithmetic against synthetic gold")
    fixtures.add_argument("--suite", choices=("all", *CALCULATORS), default="all")
    for name in CALCULATORS:
        command = commands.add_parser(name, help="compute metrics from normalized offline observations")
        command.add_argument("--input", type=Path, required=True)
    scenarios = commands.add_parser("scenarios", help="exercise the isolated formation module")
    scenarios.add_argument("--kind", choices=("single-turn", "replay", "all"), default="all")
    scenarios.add_argument("--mode", choices=("mock", "live"), default="mock")
    scenarios.add_argument("--protocol", choices=("v1", "v2"))
    scenarios.add_argument("--env-file", type=Path)
    scenarios.add_argument("--repeat", type=_positive, default=1)
    scenarios.add_argument("--limit", type=_positive)
    scenarios.add_argument("--top-k", type=_positive, default=3)
    scenarios.add_argument("--single-turn-cases", type=Path, default=ROOT / "group_formation_eval/quality_v1_cases.json")
    scenarios.add_argument("--replay-cases", type=Path, default=ROOT / "group_formation_eval/quality_v1_replay_cases.json")
    for command in (fixtures, scenarios, *(commands.choices[name] for name in CALCULATORS)):
        command.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.output:
            inputs = [getattr(args, name, None) for name in ("input", "single_turn_cases", "replay_cases", "env_file")]
            protected = list((ROOT / "group_formation_eval").glob("*.json"))
            if any(path and path.resolve() == args.output.resolve() for path in inputs + protected):
                raise ValueError("cli: output_must_not_overwrite_input_or_gold")
        if args.command == "fixtures":
            suites = list(CALCULATORS) if args.suite == "all" else [args.suite]
            reports = {suite: evaluate_metric_fixtures(read_metric_json(
                ROOT / f"group_formation_eval/{suite}_metric_cases_v1.json"), suite) for suite in suites}
            result = {"schemaVersion": "1.0", "evaluationType": "calculation_contract_validation",
                      "provenance": "synthetic", "productionReadinessEvidence": False,
                      "passed": all(item["passed"] for item in reports.values()),
                      "caseCount": sum(item["caseCount"] for item in reports.values()),
                      "assertionCount": sum(item["assertionCount"] for item in reports.values()), "suites": reports}
        elif args.command == "scenarios":
            if args.top_k > 100:
                raise ValueError("cli: top_k_exceeds_100")
            result = _scenarios(args)
        else:
            result = CALCULATORS[args.command](read_metric_json(args.input))
        rendered = json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False)
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(rendered + "\n", encoding="utf-8")
        # Select encoding before printing to avoid partial / duplicate JSON.
        try:
            rendered.encode(sys.stdout.encoding or "utf-8")
        except UnicodeEncodeError:
            rendered = json.dumps(result, ensure_ascii=True, indent=2, allow_nan=False)
        print(rendered)
        return 0 if result.get("passed", True) else 1
    except (ValueError, OSError, KeyError, TypeError):
        # Never serialize arbitrary validation messages, file paths or user values.
        print(json.dumps({"error": "invalid_input_or_io", "productionReadinessEvidence": False}), file=sys.stderr)
        return 2
    except Exception:
        # Construction/cleanup/provider failures outside a per-case runner must
        # not print a traceback containing supplied configuration or credentials.
        print(json.dumps({"error": "evaluation_execution_error", "productionReadinessEvidence": False}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
