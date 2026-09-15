"""Pinned, sequentially interleaved version comparison; no product changes.

Prepare source exports first. Each child gets a clean Python process and only
synthetic temporary state; this orchestrator never restarts an application.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
VERSIONS = {"historical_peak": "eeab3487", "faithful_best": "480a4bc3", "current": "f3d04fad"}
PRIMARY = {"core": "conversations_core_20260915_reviewed_v1.json",
           "followup": "conversations_followup_semantics_20260915_reviewed_v1.json"}


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def verify_export(root, snapshot, revision):
    commit = subprocess.check_output(["git", "rev-parse", revision + "^{commit}"], cwd=root, text=True).strip()
    entries = subprocess.check_output(["git", "ls-tree", "-r", "-z", commit, "--", "gmagent"], cwd=root)
    hashes, line_ending_only = {}, []
    for entry in entries.split(b"\0"):
        if not entry:
            continue
        metadata, raw_path = entry.split(b"\t", 1)
        mode, kind, expected = metadata.decode().split()
        relative = raw_path.decode("utf-8")
        if kind != "blob" or mode not in {"100644", "100755"}:
            raise ValueError("unsupported source export entry: " + relative)
        raw = (snapshot / relative).read_bytes()
        actual = hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()
        if actual != expected:
            normalized = raw.replace(b"\r\n", b"\n")
            normalized_id = hashlib.sha1(b"blob " + str(len(normalized)).encode() + b"\0" + normalized).hexdigest()
            if normalized_id != expected:
                raise ValueError("export does not match declared commit: " + relative)
            line_ending_only.append(relative)
        hashes[relative] = hashlib.sha256(raw).hexdigest()
    actual_files = {str(p.relative_to(snapshot)).replace("\\", "/")
                    for p in (snapshot / "gmagent").rglob("*") if p.is_file()
                    and "__pycache__" not in p.parts and p.suffix != ".pyc"}
    if actual_files != set(hashes):
        raise ValueError("snapshot contains missing or extra business files")
    return {"commit": commit, "businessFilesVerified": len(hashes), "sourceHashes": hashes,
            "lineEndingOnlyFiles": line_ending_only,
            "verification": "Git blob identity, with explicitly recorded CRLF-to-LF-only representation differences"}


def make_plan(root):
    result = []
    labels = list(VERSIONS)
    for repetition in (1, 2, 3):
        order = labels[repetition - 1:] + labels[:repetition - 1]
        for suite, file in PRIMARY.items():
            for label in order:
                result.append(dict(suite=suite, file=file, repetition=repetition,
                                   label=label, protocol="typed_repair", phase="primary"))
    extra = sorted(p for p in (root / "group_formation_eval").glob("*_20260915_reviewed_v1.json")
                   if p.name not in PRIMARY.values())
    for index, path in enumerate(extra):
        order = labels[index % 3:] + labels[:index % 3]
        suite = path.name.removesuffix("_20260915_reviewed_v1.json")
        protocol = "legacy" if path.name.startswith("participant_") else "typed_repair"
        for label in order:
            result.append(dict(suite=suite, file=path.name, repetition=1,
                               label=label, protocol=protocol, phase="extended"))
    result.append(dict(suite="core", file=PRIMARY["core"], repetition=1,
                       label="current", protocol="legacy", phase="default_protocol"))
    return result


def write_new(path, value):
    with path.open("x", encoding="utf-8") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2)
        handle.write("\n")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot-parent", type=Path, required=True)
    parser.add_argument("--env-file", type=Path)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--prefix", default="20260915_reviewed_live")
    args = parser.parse_args(argv)
    parent = args.snapshot_parent.resolve()
    if not parent.is_relative_to(ROOT / ".tmp"):
        parser.error("snapshot parent must be inside delivery .tmp")
    if not args.prefix or any(c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-" for c in args.prefix):
        parser.error("prefix must be a simple report name")
    if args.env_file and not args.live:
        parser.error("env-file requires live")
    env_file = args.env_file.resolve() if args.env_file else None
    plan = make_plan(ROOT)
    for index, job in enumerate(plan, 1):
        job["sequence"] = index
        job["output"] = f"{args.prefix}_{job['suite']}_r{job['repetition']}_{job['label']}_{job['protocol']}.json"
        job["goldSha256"] = digest(ROOT / "group_formation_eval" / job["file"])
    outputs = [ROOT / "reports" / job["output"] for job in plan]
    manifest_path = ROOT / "reports" / (args.prefix + "_plan.json")
    events_path = ROOT / "reports" / (args.prefix + "_events.jsonl")
    summary_path = ROOT / "reports" / (args.prefix + "_completed.json")
    if any(p.exists() for p in [*outputs, manifest_path, events_path, summary_path]):
        parser.error("refuse to replace existing comparison evidence; choose a new prefix")
    provenance = {label: verify_export(ROOT, parent / label, commit) for label, commit in VERSIONS.items()}
    wrapper = ROOT / "scripts/run_participant_reviewed_snapshot.py"
    wrapper_hash = digest(wrapper)
    manifest = dict(schemaVersion="participant-reviewed-matrix-plan/1", createdAt=datetime.now(timezone.utc).isoformat(),
        live=args.live, model="deepseek:deepseek-v4-flash", timeoutSeconds=3, maxOutputTokens=256,
        sourceVersions=provenance, wrapperSha256=wrapper_hash, plan=plan,
        limits=["Primary core/followup repeated three times; extended suites once, not a stability claim.",
                "Version order rotates between suites/repetitions; versions never call concurrently.",
                "Conversation concurrency 2; isolated operations are serial legacy protocol.",
                "Old source behavior is observed, not approved or deployed; no actual IM creation.",
                "Excluded compiler-only cases and unsupported capabilities remain explicit."])
    write_new(manifest_path, manifest)
    completed = []
    with events_path.open("x", encoding="utf-8") as events:
        for job, output in zip(plan, outputs):
            if digest(wrapper) != wrapper_hash or digest(ROOT / "group_formation_eval" / job["file"]) != job["goldSha256"]:
                raise RuntimeError("runner or gold changed during comparison")
            command = [sys.executable, "-X", "utf8", str(wrapper), "--snapshot-root", str(parent / job["label"]),
                       "--harness-root", str(ROOT), "--cases", str(ROOT / "group_formation_eval" / job["file"]),
                       "--output", str(output), "--snapshot-commit", provenance[job["label"]]["commit"],
                       "--parser-protocol", job["protocol"], "--model", manifest["model"],
                       "--timeout", "3", "--concurrency", "2", "--repeat", "1"]
            if args.live:
                command.append("--live")
                if env_file:
                    command += ["--env-file", str(env_file)]
            child = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
            event = {**job, "returncode": child.returncode, "completedAt": datetime.now(timezone.utc).isoformat()}
            if not output.exists():
                event["harnessError"] = True
                events.write(json.dumps(event, ensure_ascii=False) + "\n"); events.flush()
                raise RuntimeError("comparison child produced no report: " + job["output"])
            report = json.loads(output.read_text(encoding="utf-8"))
            rows = report.get("turns", report.get("results", report.get("cases", [])))
            event.update(runs=len(rows), passed=sum(row["passed"] is True for row in rows),
                         reportSha256=digest(output), sourceUnchanged=report["snapshotComparison"]["businessSourcesUnchanged"],
                         summary=report["summary"])
            completed.append(event)
            events.write(json.dumps(event, ensure_ascii=False) + "\n"); events.flush()
            print(json.dumps({k: event[k] for k in ("sequence", "suite", "repetition", "label", "protocol", "runs", "passed", "sourceUnchanged")}), flush=True)
            if child.returncode not in (0, 1) or not event["sourceUnchanged"]:
                raise RuntimeError("invalid comparison execution: " + job["output"])
    write_new(summary_path, dict(schemaVersion="participant-reviewed-matrix-completion/1", completedJobs=len(completed),
        scheduledJobs=len(plan), completed=completed, allJobsMeasured=len(completed) == len(plan),
        productAcceptance=False, live=args.live))
    return 0  # Audit completion only, never product acceptance.


if __name__ == "__main__":
    raise SystemExit(main())
