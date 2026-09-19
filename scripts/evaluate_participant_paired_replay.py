"""Same-host A/A/B conversation replay, interleaved by complete scenario.

All three arms share the exact repaired host and golds. Change either B's
generation profile or the requester-reference input, never both. This estimates
the selected generation-input effect, not host improvement over an older
revision. No source or gold is rewritten.
"""
from __future__ import annotations

import argparse
import asyncio
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sys
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
DATASETS = [
    ("boundary", "conversations_semantic_boundary_20260916_v2.json", 2),
    ("runtime", "conversations_runtime_failures_20260916_v1.json", 2),
    ("recovery", "conversations_query_recovery_20260916_v1.json", 2),
    ("core", "conversations_core_20260915_reviewed_v1.json", 1),
    ("longzero", "conversations_long_fields_zero_20260918_v2.json", 2),
    ("lifecycle", "conversations_lifecycle_20260918_v1.json", 2),
    ("gf36", "conversations_lifecycle_gf36_20260918_v1.json", 2),
    ("gf37", "conversations_decision_risks_gf37_20260920_v1.json", 2),
]
MODEL = "deepseek:deepseek-v4-flash"


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--snapshot-root", type=Path, required=True)
    p.add_argument("--candidate-profile", choices=("baseline", "control_v1", "members_v1", "decisions_v1"), required=True)
    p.add_argument("--compare-self-reference", action="store_true", help="A1/A2 omit only requesterRef; B uses final context with identical prompts")
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--live", action="store_true")
    p.add_argument("--offline", action="store_true", help="run fixture-only replay instead of just preflight")
    p.add_argument("--env-file", type=Path)
    args = p.parse_args()
    snapshot, output = args.snapshot_root.resolve(), args.output.resolve()
    if not snapshot.is_relative_to(ROOT/".tmp") or not (snapshot/"gmagent/__init__.py").is_file():
        p.error("snapshot must be an existing isolated delivery snapshot")
    if not output.is_relative_to(ROOT/"reports") or output.exists() or output.with_suffix(".jsonl").exists():
        p.error("output must be new and inside delivery reports")
    if args.env_file and not args.live:
        p.error("env-file requires live")
    if args.live and args.offline:
        p.error("choose live or offline")
    if args.compare_self_reference and args.candidate_profile != "baseline":
        p.error("self-reference comparison must not also change the prompt")
    sys.path.insert(0, str(snapshot))
    os.chdir(snapshot)
    from scripts.run_participant_reviewed_snapshot import configure_evaluation_environment, HARNESS_FILES
    from scripts.evaluate_participant_conversations import load_scenarios, evaluate_conversations, summarize
    from gmagent.group_formation import participant_operations
    original_context_builder = participant_operations.build_operation_context
    def without_requester_ref(*positional, **keywords):
        payload = original_context_builder(*positional, **keywords)
        payload.pop("requesterRef", None)
        return payload
    for name in HARNESS_FILES:
        if (snapshot/name).read_bytes() != (ROOT/name).read_bytes():
            p.error("shared scoring harness must be byte-identical: "+name)
    selected = [(label, ROOT/"group_formation_eval"/name, repeat, *load_scenarios(ROOT/"group_formation_eval"/name))
                for label,name,repeat in DATASETS]
    sources = {str(f.relative_to(snapshot)).replace("\\", "/"): sha(f) for f in sorted((snapshot/"gmagent").rglob("*.py"))}
    arms = {"A1": "baseline", "A2": "baseline", "B": args.candidate_profile}
    manifest = dict(schemaVersion="gf37-paired-replay/2", host="GF37 repaired host shared by all arms",
        baselineCommit="21d8f196663718fa1a9e070b4e0060526686fe29", sourceHashes=sources,
        harnessHashes={name: sha(ROOT/name) for name in HARNESS_FILES}, runnerSha256=sha(Path(__file__)),
        model=MODEL, maxOutputTokens=1024, timeoutSeconds=3, retries=0, concurrency=1, arms=arms,
        selfReferenceComparison=args.compare_self_reference,
        requesterContextConfig="requester_v1" if args.compare_self_reference else "baseline",
        sampling={"temperature": "not_sent", "top_p": "not_sent", "seed": "not_sent", "providerDefaults": "unknown"},
        datasets=[dict(label=l, path=f.name, sha256=sha(f), repeat=r) for l,f,r,_,_ in selected],
        interleaving="all repeats of one complete scenario per arm, rotating arm order; no gold resets between turns")
    if not args.live and not args.offline:
        print(json.dumps(dict(preflight="passed", turnsPerArm=sum(r*sum(len(s['turns']) for s in ss) for _,_,r,_,ss in selected))))
        return
    configure_evaluation_environment(args.env_file)
    datasets = {}
    started = time.perf_counter()
    async def run():
        with output.with_suffix(".jsonl").open("x", encoding="utf8") as log:
            for label,path,repeats,data,scenarios in selected:
                per_arm = {a: [] for a in arms}
                for index,scenario in enumerate(scenarios):
                    keys = list(arms)
                    offset = index % len(keys)
                    for arm in keys[offset:]+keys[:offset]:
                        context_builder = (without_requester_ref if args.compare_self_reference and arm in {"A1", "A2"}
                                           else original_context_builder)
                        with patch.dict(os.environ, {"GM_PARTICIPANT_GENERATION_PROFILE": arms[arm],
                                                     "GM_PARTICIPANT_REQUESTER_CONTEXT": "requester_v1" if args.compare_self_reference else "baseline",
                                                     "GM_PARTICIPANT_LIFECYCLE_GUIDANCE": "baseline"}), patch.object(
                                                         participant_operations, "build_operation_context", context_builder):
                            result = await evaluate_conversations([deepcopy(scenario)], live=args.live, model=MODEL,
                                timeout=3, concurrency=1, repeat=repeats, real_recommender=False,
                                parser_protocol="legacy", max_output_tokens=1024)
                        if not result["experiment"]["sourceUnchangedAtEnd"]:
                            raise RuntimeError("host source changed during replay")
                        per_arm[arm].append(result)
                        log.write(json.dumps(dict(dataset=label, arm=arm, scenario=scenario["id"], report=result), ensure_ascii=False)+"\n")
                        log.flush()
                datasets[label] = {}
                for arm,reports in per_arm.items():
                    rows = [row for report in reports for row in report["turns"]]
                    merged = dict(schemaVersion="participant-conversations-evaluation/1", mode="replay", providerMode="live" if args.live else "offline",
                        productionReadinessEvidence=False, evaluatedAt=datetime.now(timezone.utc).isoformat(),
                        passed=all(row["passed"] for row in rows), scoring=reports[0]["scoring"],
                        configuration={**reports[0]["configuration"], "generationProfile": arms[arm],
                            "requesterRefOmitted": args.compare_self_reference and arm in {"A1", "A2"}},
                        dataset=dict(sha256=sha(path), version=data.get("datasetVersion"), provenance=data.get("provenance"),
                            fullScenarioCount=len(scenarios), selectedScenarioCount=len(scenarios)),
                        summary=summarize(rows, live=args.live, mode="replay"), turns=rows,
                        scenarios=[s for report in reports for s in report["scenarios"]],
                        limitations=reports[0]["limitations"]+["Same repaired host A/A/B; this does not measure host fixes against the previous revision."])
                    datasets[label][arm] = merged
                print(json.dumps(dict(dataset=label, scores={a:d['summary']['passedTurns'] for a,d in datasets[label].items()})), flush=True)
    asyncio.run(run())
    if any(sha(snapshot/name) != value for name,value in sources.items()):
        raise RuntimeError("snapshot source changed; retain journal without a comparable final report")
    with output.open("x", encoding="utf8") as f:
        json.dump(dict(manifest=manifest, datasets=datasets, elapsedSeconds=round(time.perf_counter()-started, 3)), f, ensure_ascii=False, indent=2)
    print("COMPLETE", flush=True)


if __name__ == "__main__":
    main()
