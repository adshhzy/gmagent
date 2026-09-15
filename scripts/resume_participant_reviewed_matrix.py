"""Continue an interrupted immutable plan without rerunning or hiding results."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from scripts.run_participant_reviewed_matrix import digest, verify_export, write_new


def completed_report_matches(report, job, plan):
    snapshot = report.get("snapshotComparison", {})
    source = plan["sourceVersions"][job["label"]]
    configuration = report.get("configuration", {})
    # Source identity alone cannot distinguish the typed comparison from the
    # legacy control, or a run with a different provider/cost/latency budget.
    # This guard checks already-recorded evidence; it never replays an LLM.
    if (plan.get("live") is not True or not isinstance(plan.get("model"), str) or not plan["model"]
            or type(plan.get("timeoutSeconds")) is not int or plan["timeoutSeconds"] <= 0
            or type(plan.get("maxOutputTokens")) is not int or plan["maxOutputTokens"] <= 0
            or configuration.get("model") != plan["model"]
            or type(configuration.get("timeoutSeconds")) not in (int, float)
            or configuration["timeoutSeconds"] != plan["timeoutSeconds"]
            or type(configuration.get("repeat")) is not int or configuration["repeat"] != 1
            or type(configuration.get("retryLimit")) is not int or configuration["retryLimit"] != 0):
        return False
    operations = job["file"].startswith("participant_")
    if operations:
        configuration_matches = (
            report.get("schemaVersion") == "participant-operations-evaluation/1"
            and report.get("mode") == "live"
            and report.get("evaluationScope") == "isolated_operation_parser"
            and job["protocol"] == "legacy"
            and configuration.get("parserProtocol", "legacy") == "legacy"
            and type(configuration.get("maxOutputTokensOverride")) is int
            and configuration["maxOutputTokensOverride"] == plan["maxOutputTokens"]
            and type(snapshot.get("actualConcurrency")) is int and snapshot["actualConcurrency"] == 1
            and snapshot.get("evaluationLayer") == "isolated_operation_compiler"
            and snapshot.get("freshStatefulReplay") is False
            and snapshot.get("actualPriorTurnStateConsumed") is False)
    else:
        configuration_matches = (
            report.get("schemaVersion") == "participant-conversations-evaluation/1"
            and report.get("mode") == "replay" and report.get("providerMode") == "live"
            and configuration.get("parserProtocol") == job["protocol"]
            and type(configuration.get("maxOutputTokens")) is int
            and configuration["maxOutputTokens"] == plan["maxOutputTokens"]
            and type(configuration.get("concurrency")) is int and configuration["concurrency"] == 2
            and type(snapshot.get("actualConcurrency")) is int and snapshot["actualConcurrency"] == 2
            and configuration.get("realRecommender") is False
            and snapshot.get("evaluationLayer") == "continuous_stateful_replay"
            and snapshot.get("freshStatefulReplay") is True
            and snapshot.get("actualPriorTurnStateConsumed") is True)
    return (report.get("dataset", {}).get("sha256") == job["goldSha256"]
            and configuration_matches
            and snapshot.get("declaredSnapshotCommit") == source["commit"]
            and snapshot.get("businessSourceHashes") == {k: v for k, v in source["sourceHashes"].items() if k.endswith(".py")}
            and snapshot.get("businessSourcesUnchanged") is True
            and report.get("experiment", {}).get("sourceUnchangedAtEnd") is True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", required=True, type=Path)
    parser.add_argument("--snapshot-parent", required=True, type=Path)
    parser.add_argument("--env-file", required=True, type=Path)
    parser.add_argument("--unavailable-sequence", type=int, action="append", default=[])
    parser.add_argument("--unavailable-reason", required=True)
    parser.add_argument("--live", action="store_true")
    args = parser.parse_args(argv)
    plan_path, parent = args.plan.resolve(), args.snapshot_parent.resolve()
    if plan_path.parent != ROOT / "reports" or not parent.is_relative_to(ROOT / ".tmp"):
        parser.error("use only this delivery's plan and isolated snapshots")
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    if not args.live or plan.get("live") is not True:
        parser.error("resuming this live evaluation requires explicit --live")
    jobs = plan["plan"]
    unavailable = set(args.unavailable_sequence)
    if not unavailable or not unavailable <= {j["sequence"] for j in jobs} or not args.unavailable_reason.strip():
        parser.error("explicit unavailable job and reason required")
    wrapper = ROOT / "scripts/run_participant_reviewed_snapshot.py"
    if digest(wrapper) != plan["wrapperSha256"]:
        parser.error("pinned wrapper changed")
    for label, provenance in plan["sourceVersions"].items():
        checked = verify_export(ROOT, parent / label, provenance["commit"])
        if checked["sourceHashes"] != provenance["sourceHashes"]:
            parser.error("source export changed since original plan")
    for job in jobs:
        if Path(job["file"]).name != job["file"] or Path(job["output"]).name != job["output"]:
            parser.error("invalid planned child path")
        if digest(ROOT / "group_formation_eval" / job["file"]) != job["goldSha256"]:
            parser.error("planned gold changed")
        output = ROOT / "reports" / job["output"]
        if output.exists():
            if job["sequence"] in unavailable:
                parser.error("cannot mark an already measured job unavailable")
            if not completed_report_matches(json.loads(output.read_text(encoding="utf-8")), job, plan):
                parser.error("existing report does not match immutable plan")
    stem = plan_path.stem.removesuffix("_plan")
    resume_path = plan_path.parent / (stem + "_resume_plan.json")
    events_path = plan_path.parent / (stem + "_resume_events.jsonl")
    completion_path = plan_path.parent / (stem + "_resumed_completion.json")
    if any(p.exists() for p in (resume_path, events_path, completion_path)):
        parser.error("refuse to overwrite continuation evidence")
    record = dict(schemaVersion="participant-reviewed-matrix-resume/1", originalPlan=plan_path.name,
        originalPlanSha256=digest(plan_path), createdAt=datetime.now(timezone.utc).isoformat(),
        unavailableJobs=[dict(sequence=j["sequence"], output=j["output"], label=j["label"], suite=j["suite"],
            reason=args.unavailable_reason, score=None, status="unmeasured_incompatible_fixture",
            originalAbortedJobUsage="unknown; no completed report, not assumed zero")
            for j in jobs if j["sequence"] in unavailable],
        rule="Measured reports remain byte-identical; unavailable jobs are unknown, never successes or model failures.")
    write_new(resume_path, record)
    resumed = []
    with events_path.open("x", encoding="utf-8") as events:
        for job in jobs:
            output = ROOT / "reports" / job["output"]
            if output.exists() or job["sequence"] in unavailable:
                continue
            command = [sys.executable, "-X", "utf8", str(wrapper), "--snapshot-root", str(parent / job["label"]),
                "--harness-root", str(ROOT), "--cases", str(ROOT / "group_formation_eval" / job["file"]),
                "--output", str(output), "--snapshot-commit", plan["sourceVersions"][job["label"]]["commit"],
                "--parser-protocol", job["protocol"], "--model", plan["model"], "--timeout", "3",
                "--concurrency", "2", "--repeat", "1", "--live", "--env-file", str(args.env_file.resolve())]
            child = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
            event = {**job, "returncode": child.returncode, "completedAt": datetime.now(timezone.utc).isoformat()}
            if not output.exists():
                event["harnessError"] = True
                events.write(json.dumps(event, ensure_ascii=False) + "\n"); events.flush()
                raise RuntimeError("continued job produced no report: " + job["output"])
            report = json.loads(output.read_text(encoding="utf-8"))
            if not completed_report_matches(report, job, plan):
                raise RuntimeError("continued report mismatches plan")
            rows = report.get("turns", report.get("cases", []))
            event.update(runs=len(rows), passed=sum(r["passed"] is True for r in rows), reportSha256=digest(output))
            events.write(json.dumps(event, ensure_ascii=False) + "\n"); events.flush()
            resumed.append(event)
            print(json.dumps({k: event[k] for k in ("sequence", "suite", "label", "protocol", "runs", "passed")}), flush=True)
            if child.returncode not in (0, 1):
                raise RuntimeError("continued job ended unexpectedly")
    measured = [j for j in jobs if (ROOT / "reports" / j["output"]).exists()]
    write_new(completion_path, dict(schemaVersion="participant-reviewed-matrix-resumed-completion/1",
        plannedJobs=len(jobs), measuredJobs=len(measured), unavailableJobs=record["unavailableJobs"],
        resumedJobs=len(resumed), allMeasurableJobsFinished=len(measured) + len(unavailable) == len(jobs),
        allOriginalJobsMeasured=False, productAcceptance=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
