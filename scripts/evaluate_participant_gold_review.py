"""Offline old/reviewed gold comparison; never a product or LLM improvement score."""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.evaluate_participant_conversations import evaluate_conversations, load_scenarios
from scripts.evaluate_participant_operations import evaluate_cases, load_cases
from scripts.participant_gold_revision import load_gold_dataset


async def evaluate(path):
    dataset = load_gold_dataset(path)
    if "scenarios" in dataset:
        _, cases = load_scenarios(path)
        report = await evaluate_conversations(cases, live=False, mode="replay")
    else:
        _, cases = load_cases(path)
        report = await evaluate_cases(cases, live=False)
    rows = report.get("turns", report.get("cases", []))
    # The isolated operations report calls its per-case list "results".
    if not rows:
        rows = report.get("results", [])
    return report, rows


def compact(report, rows):
    return {"runs": len(rows), "passed": sum(r["passed"] is True for r in rows), "enginePassed": report.get("passed"),
        "failed": [{k: r.get(k) for k in ("id", "scenarioId", "turn", "errors", "mismatches",
            "stateMismatches", "routeActual", "rejectionCode", "upstreamContaminated")} for r in rows if not r["passed"]],
        "skipped": report.get("skippedScenarios", []),
        "sourceUnchanged": report.get("experiment", {}).get("sourceUnchangedAtEnd")}


def review_is_clean(suites):
    return bool(suites) and all(
        s.get("revisionUnchanged") is True and s.get("frozenSourceUnchanged") is True
        and s["old"].get("sourceUnchanged") is True and s["reviewed"].get("sourceUnchanged") is True
        and s["reviewed"].get("enginePassed") is True
        and not s["reviewed"]["failed"] and not s["reviewed"]["skipped"] for s in suites)


async def run():
    revisions = sorted((ROOT / "group_formation_eval").glob("*_20260915_reviewed_v1.json"))
    suites = []
    for path in revisions:
        revision_bytes = path.read_bytes()
        revision = json.loads(revision_bytes)
        source = path.parent / revision["baseFile"]
        original_bytes = source.read_bytes()
        # Validate the reviewed content pins before either run. Git may convert
        # only line endings; the source must still remain byte-identical in-run.
        load_gold_dataset(path)
        old, old_rows = await evaluate(source)
        new, new_rows = await evaluate(path)
        if not old_rows or not new_rows:
            raise ValueError("evaluation produced no rows: " + path.name)
        old_by = {r["id"]: r for r in old_rows}
        new_by = {r["id"]: r for r in new_rows}
        if set(old_by) != set(new_by) or len(old_rows) != len(new_rows):
            raise ValueError("review changed executed case coverage")
        unchanged = source.read_bytes() == original_bytes
        if not unchanged:
            raise ValueError("frozen source changed during review")
        if path.read_bytes() != revision_bytes:
            raise ValueError("reviewed oracle changed during evaluation")
        suites.append({"file": path.name, "baseFile": source.name, "baseSha256": revision["baseSha256"],
            "baseLfSha256": revision.get("baseLfSha256"), "sourceSha256": hashlib.sha256(original_bytes).hexdigest(),
            "revisionSha256": hashlib.sha256(revision_bytes).hexdigest(), "revisionUnchanged": True,
            "frozenSourceUnchanged": unchanged,
            "goldChanges": len(revision["changes"]), "fixtureCorrections": len(revision.get("fixtureCorrections", [])),
            "old": compact(old, old_rows), "reviewed": compact(new, new_rows),
            "scoreGains": [key for key in old_by if not old_by[key]["passed"] and new_by[key]["passed"]],
            "scoreLosses": [key for key in old_by if old_by[key]["passed"] and not new_by[key]["passed"]]})
        print(json.dumps({"completed": path.name, "old": suites[-1]["old"]["passed"],
            "reviewed": suites[-1]["reviewed"]["passed"], "runs": len(new_rows)}, ensure_ascii=False), file=sys.stderr)
    return {"schemaVersion": "participant-gold-review-report/1", "evaluatedAt": datetime.now(timezone.utc).isoformat(),
        "providerMode": "offline", "languageAccuracy": None, "productImprovementEvidence": False,
        "productionReadinessEvidence": False, "allFrozenSourcesUnchanged": all(s["frozenSourceUnchanged"] for s in suites),
        "reviewedAllSuitesPassed": review_is_clean(suites),
        "reviewedSuiteCount": len(suites), "goldChanges": sum(s["goldChanges"] for s in suites),
        "fixtureCorrections": sum(s["fixtureCorrections"] for s in suites), "suites": suites,
        "note": "Same product, different reviewed oracle/fixture versions. Gains are NOT model improvements. Historical gate remains separate."}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--require-clean", action="store_true", help="exit 1 on any reviewed failure or unsupported scenario")
    args = parser.parse_args(argv)
    destination = args.output.resolve()
    if not destination.is_relative_to((ROOT / "reports").resolve()):
        parser.error("output must be inside this checkout's reports directory")
    if destination.exists():
        parser.error("refuse to overwrite historical review evidence; choose a new report name")
    report = asyncio.run(run())
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: report[k] for k in ("reviewedSuiteCount", "goldChanges", "fixtureCorrections", "allFrozenSourcesUnchanged")}, ensure_ascii=False))
    # This exit code describes successful audit execution, not product acceptance.
    return 0 if not args.require_clean or report["reviewedAllSuitesPassed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
