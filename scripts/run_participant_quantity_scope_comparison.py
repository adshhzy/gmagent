"""Paired quantity-scope iteration audit against pinned, read-only exports.

Offline is the default: 13 reviewed corpora plus the new regression corpus,
legacy protocol, once per version. Explicit live mode schedules three primary
core/followup repeats and separate single-run scope/default-protocol checks.
Each child is a fresh process; failing product scores do not abort the audit.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.analyze_participant_reviewed_matrix import dataset_layout, validate_report
from scripts.run_participant_reviewed_matrix import digest, verify_export, write_new
from scripts.run_participant_reviewed_snapshot import validate_paths

PRIMARY = {"core": "conversations_core_20260915_reviewed_v1.json",
           "followup": "conversations_followup_semantics_20260915_reviewed_v1.json"}
SCOPE_FILE = "conversations_quantity_scope_20260915_v1.json"
REVIEWED_FILES = (
    *PRIMARY.values(),
    "conversations_assignment_policy_20260912_20260915_reviewed_v1.json",
    "conversations_boundaries_20260915_reviewed_v1.json",
    "conversations_consistency_20260915_reviewed_v1.json",
    "conversations_format_recovery_20260912_20260915_reviewed_v1.json",
    "conversations_holdout_20260915_reviewed_v1.json",
    "conversations_proposal_execution_20260914_20260915_reviewed_v1.json",
    "conversations_regressions_20260911_20260915_reviewed_v1.json",
    "conversations_semantic_guard_20260913_20260915_reviewed_v1.json",
    "participant_operations_cases_20260915_reviewed_v1.json",
    "participant_operations_holdout_20260915_reviewed_v1.json",
    "participant_simulator_repairs_20260915_reviewed_v1.json",
)
MODEL = "deepseek:deepseek-v4-flash"


def make_plan(root, *, live=False, extra_corpora=()):
    root = Path(root)
    result = []
    labels = ("baseline", "current")
    extras = list(extra_corpora)
    if len(set(extras)) != len(extras):
        raise ValueError("duplicate extra corpus")
    for filename in extras:
        if (not re.fullmatch(r"[a-zA-Z0-9_-]+\.json", filename)
                or filename in (*REVIEWED_FILES, SCOPE_FILE)):
            raise ValueError("extra corpus must be a unique local JSON filename")
        if not (root / "group_formation_eval" / filename).resolve().is_relative_to(
                (root / "group_formation_eval").resolve()):
            raise ValueError("extra corpus escapes dataset directory")

    def append_pair(suite, filename, protocol, phase, repetition, order):
        if not (root / "group_formation_eval" / filename).is_file():
            raise ValueError("required corpus missing: " + filename)
        for label in order:
            result.append(dict(suite=suite, file=filename, protocol=protocol, phase=phase,
                               repetition=repetition, label=label))

    def append_extras():
        for index, filename in enumerate(extras):
            for offset, protocol in enumerate(("legacy", "typed_repair") if live else ("legacy",)):
                append_pair("extra_" + filename.removesuffix(".json"), filename, protocol,
                            "extra_single_run" if live else "offline", 1,
                            labels[::1 if (index + offset) % 2 == 0 else -1])

    if not live:
        names = {filename: suite for suite, filename in PRIMARY.items()}
        for index, filename in enumerate((*REVIEWED_FILES, SCOPE_FILE)):
            suite = names.get(filename, "quantity_scope" if filename == SCOPE_FILE else
                              filename.removesuffix("_20260915_reviewed_v1.json"))
            append_pair(suite, filename, "legacy", "offline", 1, labels[::1 if index % 2 == 0 else -1])
        append_extras()
        return result
    for repetition in (1, 2, 3):
        for index, (suite, filename) in enumerate(PRIMARY.items()):
            append_pair(suite, filename, "typed_repair", "primary", repetition,
                        labels[::1 if (repetition + index) % 2 else -1])
    for index, protocol in enumerate(("legacy", "typed_repair")):
        append_pair("quantity_scope", SCOPE_FILE, protocol, "extended", 1, labels[::1 if index % 2 == 0 else -1])
    append_pair("core", PRIMARY["core"], "legacy", "default_protocol", 1, labels)
    append_extras()
    return result


def check_business(snapshot, expected):
    """Before/after each child, verify all exported business bytes, not just .py."""
    actual = {}
    for path in (snapshot / "gmagent").rglob("*"):
        if not path.is_file() or "__pycache__" in path.parts or path.suffix == ".pyc":
            continue
        if not path.resolve().is_relative_to(snapshot.resolve()):
            raise RuntimeError("business file escapes isolated snapshot")
        actual[path.relative_to(snapshot).as_posix()] = digest(path)
    if actual != expected:
        raise RuntimeError("business export changed after commit verification")


def report_rows(report, layout):
    """A valid failing report is evidence; absent or malformed rows are not."""
    rows = report.get("turns" if layout["scenarios"] else "cases")
    if not isinstance(rows, list) or type(report.get("passed")) is not bool or not isinstance(report.get("summary"), dict):
        raise ValueError("child report lacks observed results")
    seen = set()
    for row in rows:
        if not isinstance(row, dict) or row.get("id") not in layout["rows"] or row["id"] in seen:
            raise ValueError("child report contains unknown or duplicate rows")
        gold = layout["rows"][row["id"]]
        if (type(row.get("passed")) is not bool or row.get("repeat") != 1 or row.get("text") != gold["text"]
                or (layout["scenarios"] and (row.get("scenarioId") != gold["scenarioId"] or row.get("turn") != gold["turn"]))):
            raise ValueError("child row is not a complete observed single-repeat result")
        seen.add(row["id"])
    skipped = report.get("skippedScenarios", [])
    if not isinstance(skipped, list) or any(not isinstance(s, dict) or s.get("id") not in layout["scenarios"] for s in skipped):
        raise ValueError("child report contains unknown skipped scenarios")
    skipped_rows = {case for scenario in skipped for case in layout["scenarios"][scenario["id"]]}
    if skipped_rows & seen or seen | skipped_rows != set(layout["rows"]):
        raise ValueError("child report has undeclared missing or executed skipped rows")
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-commit", default="70148cd1")
    parser.add_argument("--candidate-commit", required=True)
    parser.add_argument("--snapshot-parent", type=Path, required=True)
    parser.add_argument("--prefix")
    parser.add_argument("--mode", choices=("offline", "live"))
    parser.add_argument("--live", action="store_true", help="Explicit opt-in alias for --mode live")
    parser.add_argument("--env-file", type=Path)
    parser.add_argument("--extra-corpus", action="append", default=[],
                        help="Additional local dataset filename; paired once per protocol, never replaces the old matrix")
    args = parser.parse_args(argv)
    if args.live and args.mode == "offline":
        parser.error("--live conflicts with explicit --mode offline")
    live = args.live or args.mode == "live"
    if args.env_file and not live:
        parser.error("env-file requires explicit live mode")
    if any(not re.fullmatch(r"[0-9a-fA-F]{7,40}", value) for value in (args.baseline_commit, args.candidate_commit)):
        parser.error("versions must be explicit hexadecimal commit IDs")
    parent = args.snapshot_parent.resolve()
    if not parent.is_relative_to((ROOT / ".tmp").resolve()):
        parser.error("snapshot parent must be inside delivery .tmp")
    prefix = args.prefix or "20260915_quantity_scope_" + ("live" if live else "offline")
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", prefix):
        parser.error("prefix must be a simple report name")
    env_file = args.env_file.resolve() if args.env_file else None
    if env_file is not None and not env_file.is_file():
        parser.error("env-file must be an existing file")
    jobs = make_plan(ROOT, live=live, extra_corpora=args.extra_corpus)
    outputs = []
    for sequence, job in enumerate(jobs, 1):
        job.update(sequence=sequence, goldSha256=digest(ROOT / "group_formation_eval" / job["file"]),
                   output=f"{prefix}_{job['suite']}_r{job['repetition']}_{job['label']}_{job['protocol']}.json")
        outputs.append(ROOT / "reports" / job["output"])
    plan_path, events_path, summary_path = [ROOT / "reports" / (prefix + suffix)
        for suffix in ("_plan.json", "_events.jsonl", "_completed.json")]
    if any(path.exists() for path in [*outputs, plan_path, events_path, summary_path]):
        parser.error("refusing to overwrite comparison evidence; use a new prefix")
    revisions = {"baseline": args.baseline_commit, "current": args.candidate_commit}
    snapshots = {label: (parent / label).resolve() for label in revisions}
    if any(path == parent or not path.is_relative_to(parent) for path in snapshots.values()):
        parser.error("each snapshot must remain inside its isolated parent")
    provenance = {label: verify_export(ROOT, snapshots[label], revision) for label, revision in revisions.items()}
    shared_harness = None
    for label, snapshot in snapshots.items():
        check_business(snapshot, provenance[label]["sourceHashes"])
        *_, hashes = validate_paths(snapshot, ROOT, ROOT / "group_formation_eval" / jobs[0]["file"], outputs[0])
        if shared_harness is not None and hashes != shared_harness:
            raise ValueError("versions do not share the same evaluation harness")
        shared_harness = hashes
    wrapper = ROOT / "scripts/run_participant_reviewed_snapshot.py"
    locks = {**shared_harness, **{relative: digest(ROOT / relative) for relative in (
        "scripts/run_participant_quantity_scope_comparison.py", "scripts/run_participant_reviewed_matrix.py",
        "scripts/run_participant_reviewed_snapshot.py", "scripts/analyze_participant_reviewed_matrix.py")}}
    layouts = {}
    for job in jobs:
        filename = job["file"]
        if filename in layouts:
            continue
        path = ROOT / "group_formation_eval" / filename
        layouts[filename] = dataset_layout(path, live=live)
        locks[path.relative_to(ROOT).as_posix()] = digest(path)
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
        if payload.get("schemaVersion") == "participant-gold-revision/1":
            # dataset_layout has already verified the versioned base contract.
            base = path.parent / payload["baseFile"]
            locks[base.relative_to(ROOT).as_posix()] = digest(base)
    manifest = dict(schemaVersion="participant-reviewed-matrix-plan/1", createdAt=datetime.now(timezone.utc).isoformat(),
        live=live, model=MODEL, timeoutSeconds=3, maxOutputTokens=256, sourceVersions=provenance,
        wrapperSha256=digest(wrapper), runnerSha256=digest(Path(__file__)), pinnedInputHashes=locks, plan=jobs,
        limits=["Same reviewed gold and scoring harness for both versions; no historical score rewriting.",
                "Live primary core/followup repeats three times; new scope/default protocol checks are single-run.",
                "Explicit extra corpora append paired single runs; they neither replace old suites nor prove stability.",
                "Offline fixed proposals test workflow, not LLM accuracy; one pass is not stability evidence.",
                "Version order interleaves sequentially; each job repeat=1 in a fresh process.",
                "Conversation concurrency 2; isolated operation cases are serial legacy, all at 3s/256 tokens.",
                "Synthetic temporary state, stub recommendations and Mock registration; no real IM or service changes.",
                "Unsupported scenarios and excluded compiler-only live cases remain explicitly unmeasured."])
    ROOT.joinpath("reports").mkdir(parents=True, exist_ok=True)
    write_new(plan_path, manifest)
    completed = []
    with events_path.open("x", encoding="utf-8") as events:
        for job, output in zip(jobs, outputs):
            event = {**job, "status": "harness_error", "usageIfReportUnavailable": "unknown"}
            try:
                if any(digest(ROOT / relative) != expected for relative, expected in locks.items()):
                    raise RuntimeError("pinned runner, harness or gold changed during comparison")
                snapshot = snapshots[job["label"]]
                check_business(snapshot, provenance[job["label"]]["sourceHashes"])
                if output.exists():
                    raise FileExistsError("comparison output appeared after preflight")
                command = [sys.executable, "-X", "utf8", str(wrapper), "--snapshot-root", str(snapshot),
                    "--harness-root", str(ROOT), "--cases", str(ROOT / "group_formation_eval" / job["file"]),
                    "--output", str(output), "--snapshot-commit", provenance[job["label"]]["commit"],
                    "--parser-protocol", job["protocol"], "--model", MODEL,
                    "--timeout", "3", "--concurrency", "2", "--repeat", "1"]
                if live:
                    command.append("--live")
                    if env_file:
                        command += ["--env-file", str(env_file)]
                child = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
                event.update(returncode=child.returncode, capturedChildOutputPersisted=False,
                    stdoutSha256=hashlib.sha256(child.stdout.encode()).hexdigest(),
                    stderrSha256=hashlib.sha256(child.stderr.encode()).hexdigest())
                if not output.is_file():
                    raise RuntimeError("comparison child produced no report")
                event["reportSha256"] = digest(output)
                if child.returncode not in (0, 1):
                    raise RuntimeError("comparison child exited abnormally")
                if any(digest(ROOT / relative) != expected for relative, expected in locks.items()):
                    raise RuntimeError("pinned runner, harness or gold changed during child execution")
                check_business(snapshot, provenance[job["label"]]["sourceHashes"])
                report = json.loads(output.read_text(encoding="utf-8"))
                layout = layouts[job["file"]]
                validate_report(report, job, manifest, layout, ROOT, shared_harness)
                rows = report_rows(report, layout)
                if child.returncode != (0 if report["passed"] else 1):
                    raise ValueError("child exit and reported product outcome disagree")
                event.update(status="measured", runs=len(rows), passed=sum(row["passed"] for row in rows),
                    sourceUnchanged=True, summary=report["summary"], productPassed=report["passed"])
                completed.append(event)
            except Exception as error:
                event.update(harnessError=True, errorType=type(error).__name__,
                    error="Pinned execution/report validation failed; child output is not persisted, usage may be unknown.")
                raise
            finally:
                event["completedAt"] = datetime.now(timezone.utc).isoformat()
                events.write(json.dumps(event, ensure_ascii=False) + "\n")
                events.flush()
            print(json.dumps({key: event[key] for key in ("sequence", "suite", "repetition", "label", "protocol",
                                                         "runs", "passed", "sourceUnchanged")}), flush=True)
    write_new(summary_path, dict(schemaVersion="participant-reviewed-matrix-completion/1", live=live,
        scheduledJobs=len(jobs), completedJobs=len(completed), completed=completed, allJobsMeasured=True,
        productAcceptance=False, productFailedJobs=sum(not event["productPassed"] for event in completed)))
    return 0  # Successful audit completion is not successful product acceptance.


if __name__ == "__main__":
    raise SystemExit(main())
