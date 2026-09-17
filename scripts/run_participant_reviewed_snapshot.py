"""Run one exported business snapshot with an explicitly pinned review harness.

The parent comparison prepares snapshots; this runner never edits their code.
Only the current, pure report-diagnostics module is injected in memory, because
older business revisions did not contain that reporting-only helper.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import importlib
import importlib.util
import json
import os
from pathlib import Path
import sys


HARNESS_FILES = (
    "scripts/evaluate_participant_conversations.py",
    "scripts/evaluate_participant_operations.py",
    "scripts/participant_gold_revision.py",
    "scripts/participant_raw_proposal_metrics.py",
)
DIAGNOSTIC_FILE = "gmagent/group_formation/participant_decision_diagnostics.py"
DIAGNOSTIC_MODULE = "gmagent.group_formation.participant_decision_diagnostics"
PROVIDER_ENV_KEYS = frozenset({
    "DEEPSEEK_API_KEY", "DEEPSEEK_BASE_URL", "OPENAI_API_KEY", "OPENAI_BASE_URL",
    "MODELARTS_API_KEY", "HUAWEI_MODELARTS_API_KEY", "MODELARTS_BASE_URL",
    "DASHSCOPE_API_KEY", "BAILIAN_API_KEY", "BAILIAN_BASE_URL",
    "VOLCENGINE_ARK_API_KEY", "ARK_API_KEY", "VOLCENGINE_ARK_BASE_URL",
})


def output_budget(value):
    value = int(value)
    if not 128 <= value <= 1024:
        raise argparse.ArgumentTypeError("max output tokens must be from 128 to 1024")
    return value


def configure_evaluation_environment(env_file=None):
    """Read credentials privately, never apply a service's logging/DB settings."""
    if env_file:
        from dotenv import dotenv_values
        values = dotenv_values(env_file, interpolate=False)
        for key in PROVIDER_ENV_KEYS:
            if isinstance(values.get(key), str) and values[key]:
                os.environ.setdefault(key, values[key])
    # Also disable logging inherited from the process, not just from the file.
    os.environ["GM_AGENT_LLM_IO_MODE"] = "off"
    os.environ.pop("GM_AGENT_LLM_IO_LOG", None)


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def validate_paths(snapshot_root, harness_root, cases, output):
    snapshot, harness = Path(snapshot_root).resolve(), Path(harness_root).resolve()
    cases, output = Path(cases).resolve(), Path(output).resolve()
    if snapshot != harness and not snapshot.is_relative_to(harness / ".tmp"):
        raise ValueError("snapshot must be the delivery root or its isolated .tmp descendant")
    if not (snapshot / "gmagent/__init__.py").is_file():
        raise ValueError("snapshot business package missing")
    if not cases.is_relative_to(harness / "group_formation_eval") or not cases.is_file():
        raise ValueError("cases must be an existing delivery corpus")
    if not output.is_relative_to(harness / "reports") or output.suffix != ".json":
        raise ValueError("output must be a new JSON report inside delivery reports")
    if output.exists():
        raise ValueError("refusing to overwrite a historical report")
    hashes = {}
    for relative in HARNESS_FILES:
        target, source = snapshot / relative, harness / relative
        if not target.is_file() or not source.is_file() or target.read_bytes() != source.read_bytes():
            raise ValueError("snapshot must contain the exact shared harness: " + relative)
        hashes[relative] = sha256(source)
    if not (harness / DIAGNOSTIC_FILE).is_file():
        raise ValueError("shared pure diagnostics missing")
    hashes[DIAGNOSTIC_FILE] = sha256(harness / DIAGNOSTIC_FILE)
    return snapshot, harness, cases, output, hashes


def business_hashes(snapshot):
    return {str(path.relative_to(snapshot)).replace("\\", "/"): sha256(path)
            for path in sorted((snapshot / "gmagent").rglob("*.py"))}


def inject_diagnostics(harness):
    spec = importlib.util.spec_from_file_location(DIAGNOSTIC_MODULE, harness / DIAGNOSTIC_FILE)
    if spec is None or spec.loader is None:
        raise ValueError("cannot load shared diagnostics")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    sys.modules[DIAGNOSTIC_MODULE] = module
    return module


def write_new_report(output, report):
    output.parent.mkdir(parents=True, exist_ok=True)
    # Exclusive creation also rejects a race after initial path validation.
    with output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


def select_operation_cases(cases, *, live):
    excluded = [case["id"] for case in cases if live and case.get("compilerOnly")]
    selected = [case for case in cases if case["id"] not in excluded]
    if not selected:
        raise ValueError("no selected language cases; compiler-only proposals are offline")
    return selected, excluded


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot-root", type=Path, required=True)
    parser.add_argument("--harness-root", type=Path, required=True)
    parser.add_argument("--cases", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--snapshot-commit", help="Provenance label; parent manifest verifies exported bytes")
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--env-file", type=Path)
    parser.add_argument("--model")
    parser.add_argument("--parser-protocol", "--protocol", choices=("legacy", "typed", "typed_repair"), default="legacy")
    parser.add_argument("--timeout", type=int, choices=range(1, 9), default=3)
    parser.add_argument("--max-output-tokens", type=output_budget, default=1024,
                        help="parser output budget, 128-1024 (default 1024); explicitly use 256 for historical comparison")
    parser.add_argument("--concurrency", type=int, choices=(1, 2), default=1)
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--scenario-ids", nargs="+")
    parser.add_argument("--case-ids", nargs="+")
    args = parser.parse_args(argv)
    if args.env_file and not args.live:
        parser.error("--env-file requires --live")
    if args.repeat < 1 or (args.limit is not None and args.limit < 1):
        parser.error("repeat and limit must be positive")
    snapshot, harness, cases, output, harness_hashes = validate_paths(
        args.snapshot_root, args.harness_root, args.cases, args.output)
    env_file = args.env_file.resolve() if args.env_file else None
    # One clean process per snapshot avoids an already-imported runtime leaking
    # across revisions. Never silently replace cached business modules.
    if any(name == "gmagent" or name.startswith("gmagent.") or name == "scripts"
           or name.startswith("scripts.") for name in sys.modules):
        raise RuntimeError("snapshot runner requires a fresh process before business/harness imports")
    before = business_hashes(snapshot)
    configure_evaluation_environment(env_file)
    sys.path.insert(0, str(snapshot))
    os.chdir(snapshot)
    inject_diagnostics(harness)
    evaluator = importlib.import_module("scripts.evaluate_participant_conversations")
    if Path(evaluator.__file__).resolve() != snapshot / HARNESS_FILES[0]:
        raise RuntimeError("wrong evaluation harness imported")
    gold_loader = importlib.import_module("scripts.participant_gold_revision")
    dataset = gold_loader.load_gold_dataset(cases)
    conversation = dataset.get("schemaVersion") == "participant-conversations-eval/1"
    if conversation:
        if args.case_ids:
            parser.error("conversation data requires --scenario-ids, not --case-ids")
        ids = [part for item in args.scenario_ids or [] for part in item.split(",") if part]
        dataset, scenarios = evaluator.load_scenarios(cases, limit=args.limit, scenario_ids=ids)
        report = asyncio.run(evaluator.evaluate_conversations(
            scenarios, mode="replay", live=args.live, model=args.model,
            timeout=args.timeout, concurrency=args.concurrency, repeat=args.repeat,
            real_recommender=False, parser_protocol=args.parser_protocol,
            max_output_tokens=args.max_output_tokens))
        selection_metadata = {"fullScenarioCount": len(dataset["scenarios"]),
                              "selectedScenarioCount": len(scenarios)}
    elif dataset.get("schemaVersion") == "participant-operations-eval/1":
        if args.scenario_ids or args.parser_protocol != "legacy" or args.timeout != 3:
            parser.error("isolated operations require --case-ids, legacy protocol and a 3-second budget")
        operations = importlib.import_module("scripts.evaluate_participant_operations")
        ids = [part for item in args.case_ids or [] for part in item.split(",") if part]
        dataset, selected = operations.load_cases(cases, limit=args.limit, case_ids=ids)
        selected, excluded = select_operation_cases(selected, live=args.live)
        report = asyncio.run(operations.evaluate_cases(selected, live=args.live,
            model=args.model, timeout=3, repeat=args.repeat, max_output_tokens=args.max_output_tokens))
        selection_metadata = {"fullCaseCount": len(dataset["cases"]),
            "selectedCaseCount": len(selected), "excludedCompilerOnlyCases": excluded}
    else:
        raise ValueError("unsupported participant dataset schema")
    business = importlib.import_module("gmagent")
    participants = importlib.import_module("gmagent.group_formation.participants")
    if (Path(business.__file__).resolve() != snapshot / "gmagent/__init__.py"
            or Path(participants.__file__).resolve() != snapshot / "gmagent/group_formation/participants.py"):
        raise RuntimeError("wrong business snapshot imported")
    after = business_hashes(snapshot)
    changed = sorted(key for key in set(before) | set(after) if before.get(key) != after.get(key))
    report["dataset"] = {"sha256": sha256(cases), "version": dataset.get("datasetVersion"),
        "provenance": dataset.get("provenance"), **selection_metadata}
    if dataset.get("goldRevision"):
        report["dataset"]["goldRevision"] = dataset["goldRevision"]
    report["snapshotComparison"] = {
        "schemaVersion": "participant-reviewed-snapshot/1",
        "declaredSnapshotCommit": args.snapshot_commit,
        "snapshotRoot": str(snapshot), "harnessRoot": str(harness),
        "businessPackageLoadedFrom": str(Path(business.__file__).resolve()),
        "participantsLoadedFrom": str(Path(participants.__file__).resolve()),
        "harnessHashes": harness_hashes, "businessSourceHashes": before,
        "businessSourcesUnchanged": not changed, "changedBusinessFiles": changed,
        "inMemoryReportingOnlyInjection": DIAGNOSTIC_MODULE,
        "sharedDiagnosticsSha256": harness_hashes[DIAGNOSTIC_FILE],
        "freshStatefulReplay": conversation, "actualPriorTurnStateConsumed": conversation,
        "evaluationLayer": "continuous_stateful_replay" if conversation else "isolated_operation_compiler",
        "actualConcurrency": args.concurrency if conversation else 1,
        "recommendations": "synthetic_stub" if conversation else "not_exercised",
        "registration": "synthetic_mock" if conversation else "not_exercised",
        "realImExercised": False, "businessSourceFilesWritten": False,
        "environmentPolicy": "provider-credentials-and-base-urls-only; LLM_IO_MODE=off; LLM_IO_LOG unset",
        "limitations": ["Reported commit is a provenance label, not byte validation of the git export.",
            "Missing legacy decision audit remains unknown, never a successful fidelity check."]}
    report["passed"] = bool(report["passed"]) and not changed
    write_new_report(output, report)
    print(json.dumps({"output": str(output), "passed": report["passed"],
                      "businessSourcesUnchanged": not changed, "summary": report["summary"]}, ensure_ascii=False))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
