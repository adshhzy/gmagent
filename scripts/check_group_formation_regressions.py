"""Offline, per-turn nonregression gate. Never updates or blesses a baseline."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.evaluate_participant_conversations import evaluate_conversations, load_scenarios

BASELINE = ROOT / "group_formation_eval/nonregression_baseline_20260911.json"
SIGNATURE_FIELDS = ("errors", "mismatches", "stateMismatches", "routeActual", "unauthorizedStateFields",
                    "persistedFieldsChanged", "businessFieldsChanged", "falseMutationAttempt", "unexpectedCreation")


def failure_signature(row):
    snapshot = {key: row.get(key) for key in SIGNATURE_FIELDS}
    return hashlib.sha256(json.dumps(snapshot, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def verify_corpus(path, expected_hash):
    if hashlib.sha256(path.read_bytes()).hexdigest() != expected_hash:
        raise ValueError(f"Frozen corpus changed: {path.name}; review a new version, do not rewrite gold for a pass")


def review_report(report, entry, scenarios):
    """Catch equal-score case swaps, missing turns, expanded skips and new failure modes."""
    problems, known = [], []
    skipped = report.get("skippedScenarios", [])
    if skipped != entry.get("skippedScenarios", []):
        problems.append({"reason": "skipped_scenarios_changed"})
    skipped_ids = {s["id"] for s in entry.get("skippedScenarios", [])}
    expected = {f'{s["id"]}:{i}' for s in scenarios if s["id"] not in skipped_ids
                for i in range(1, len(s["turns"]) + 1)}
    rows = report.get("turns", [])
    keys = [f'{row["scenarioId"]}:{row["turn"]}' for row in rows]
    if set(keys) != expected or len(keys) != len(expected):
        problems.append({"reason": "missing_extra_or_duplicate_turns"})
    if not report.get("experiment", {}).get("sourceUnchangedAtEnd"):
        problems.append({"reason": "implementation_changed_during_evaluation"})
    if report.get("providerMode") != "offline" or report.get("mode") != "replay":
        problems.append({"reason": "incomparable_evaluation_mode"})
    for row, key in zip(rows, keys):
        if row.get("passed") is True:
            continue
        previous = entry.get("knownFailures", {}).get(key)
        if previous and previous["signature"] == failure_signature(row):
            known.append({"turn": key, "reason": previous["reason"]})
        else:
            problems.append({"turn": key, "reason": "new_or_changed_failure",
                             "errors": row.get("errors", []), "stateMismatches": row.get("stateMismatches", [])})
    return {"noRegressions": not problems, "problems": problems, "knownFailures": known,
            "strictPassed": report.get("passed") is True, "turns": len(rows),
            "passedTurns": sum(row.get("passed") is True for row in rows), "skippedScenarios": skipped}


async def run_gate():
    manifest = json.loads(BASELINE.read_text(encoding="utf-8"))
    if manifest.get("schemaVersion") != "participant-nonregression/1":
        raise ValueError("unsupported baseline version")
    suites = []
    for entry in manifest["suites"]:
        path = ROOT / "group_formation_eval" / entry["file"]
        verify_corpus(path, entry["sha256"])
        _, scenarios = load_scenarios(path)
        report = await evaluate_conversations(scenarios, live=False, mode="replay")
        verify_corpus(path, entry["sha256"])
        suites.append({"file": entry["file"], **review_report(report, entry, scenarios)})
    return {"schemaVersion": "participant-nonregression-report/1", "providerMode": "offline",
            "noRegressions": bool(suites) and all(s["noRegressions"] for s in suites),
            "allSuitesPassed": bool(suites) and all(s["strictPassed"] and not s["skippedScenarios"] for s in suites),
            "productionReadinessEvidence": False, "languageAccuracy": None, "suites": suites}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--require-clean", action="store_true", help="also fail on unchanged known failures")
    args = parser.parse_args(argv)
    try:
        report = asyncio.run(run_gate())
    except (ValueError, OSError, KeyError) as exc:
        print(json.dumps({"noRegressions": False, "error": str(exc)}, ensure_ascii=False))
        return 1
    encoded = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        destination = args.output.resolve()
        protected = BASELINE.parent.resolve()
        if destination.is_relative_to(protected):
            parser.error("reports cannot overwrite corpus or baseline files")
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(encoded + "\n", encoding="utf-8")
    print(encoded)
    return 0 if report["noRegressions"] and (not args.require_clean or report["allSuitesPassed"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
