"""Fresh, bounded I14r7 campaign. Reuses real runners, immutable gold and receipts."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
from unittest.mock import patch

from scripts import i14_continue as shared, i14_repair as previous
from scripts.i14_eval import profile, runner, analysis
from experiments.independent_entry_i11 import common
from experiments.independent_entry_i11.common import ROOT, checked, read, save, sealed, file_hash, append

ARM = "I14R7_PC1"
ARMS = {ARM: "i11"}
LIFECYCLE = {ARM: "i14"}
PARENT = "f0ad41a9"
SCHEMA = "i14r7-bounded-campaign.1"
COUNTS = {**{s: previous.COUNTS[s] for s in ("main19", "heldout5", "batch2", "notice1")},
          **{f"boundary6_r{r}": (6, 18) for r in (1,)}}
LIMITS = {key: (280, 2000000) if key == "main19" else (90, 1000000) for key in COUNTS}
TOTAL_TOKENS, TOTAL_POSTS = 2900000, 420
SOURCE = ROOT / "eval_i14_20260917/preregister"


def sources():
    result = previous.sources()
    for file in (Path(__file__).resolve(), ROOT/"tests/test_i14r7_eval.py", ROOT/"docs/v696-lifecycle-i14r7.md", ROOT/"scripts/interaction_acceptability_eval.py", ROOT/"tests/test_interaction_acceptability_eval.py", ROOT/"docs/interaction-acceptability-evaluation-v1.md"):
        result[str(file)] = file_hash(file)
    return result


def originals():
    return {key: previous.source_plan(SOURCE/f"{key.split('_r')[0]}_r1.json", key.split('_r')[0]) for key in COUNTS}


def entries_for(root):
    return [{"suite": key, "arm": ARM, "case_id": cid, "ledger_key": key,
             "output": str(root/key/ARM/f"c{i:03}")}
            for key, old in originals().items() for i, cid in enumerate(old["case_ids"], 1)]


def prepare(path, root):
    root = root.resolve()
    if root.exists() and any(root.iterdir()):
        raise ValueError("fresh_campaign_required")
    with patch.object(common, "PARENT", PARENT):
        runtime, delta = common.source_manifest(ROOT), common.runtime_delta()
    if runtime["status"]:
        raise ValueError("runtime_must_be_frozen_clean")
    plan = sealed({"schema": SCHEMA, "campaign": str(root), "parent": PARENT,
        "runtime": runtime, "runtime_delta": delta, "source_hashes": sources(), "tool_sources": sources(),
        "original_hashes": {k: v["sha256"] for k, v in originals().items()},
        "base_ledgers": {}, "base_tokens": 0, "base_posts": 0,
        "new_ledgers": {k: str(root/k/"budget.json") for k in COUNTS}, "entries": entries_for(root),
        "maximum_campaign_tokens": TOTAL_TOKENS, "maximum_campaign_posts": TOTAL_POSTS,
        "candidate_flags": {"GM_AGENT_RECEIPT_CONTRACT":"1","GM_AGENT_CHAT_CONNECTION_POOL_SCOPE":"worker"},
        "limits": {k: list(v) for k, v in LIMITS.items()}, "arms": ARMS, "lifecycle_versions": LIFECYCLE,
        "concurrency": 1, "expected_conversations": 33, "expected_messages": 109,
        "comparison": "Single candidate serial; saved I14r6/I14r5/I14r4/I14r3/I14r2/I14r1/I14/I13r1 and historical best on identical case intersections. Not a causal latency comparison.",
        "failure_policy": "Complete all 33 first attempts, including model negatives. Retain every attempt; uncertain, source, provider or budget errors stop without replay.",
        "score_contract": "Frozen main19/heldout5 gold unchanged. Diagnostics are semantic audits, not accuracy. No external IM/Agent/Dispatcher effects."})
    save(path, plan, exclusive=True)
    return plan


def validate(path, *, archived=False):
    p = checked(path); root = Path(p["campaign"])
    expected = {"schema": SCHEMA, "parent": PARENT, "arms": ARMS, "lifecycle_versions": LIFECYCLE,
        "concurrency": 1, "expected_conversations": 33, "expected_messages": 109,
        "maximum_campaign_tokens": TOTAL_TOKENS, "maximum_campaign_posts": TOTAL_POSTS,
        "limits": {k: list(v) for k, v in LIMITS.items()}, "base_ledgers": {}, "base_tokens": 0, "base_posts": 0,
        "candidate_flags": {"GM_AGENT_RECEIPT_CONTRACT":"1","GM_AGENT_CHAT_CONNECTION_POOL_SCOPE":"worker"},
        "entries": entries_for(root), "original_hashes": {k:v["sha256"] for k,v in originals().items()},
        "new_ledgers": {k:str(root/k/"budget.json") for k in COUNTS}}
    if any(p.get(k) != v for k, v in expected.items()):
        raise ValueError("campaign_contract_changed")
    if any(str(f) not in p["new_ledgers"].values() for f in root.rglob("budget.json")):
        raise ValueError("unknown_budget_ledger")
    if not archived:
        with patch.object(common, "PARENT", PARENT): common.validate_sources(p)
        if p["tool_sources"] != p["source_hashes"]:
            raise ValueError("guard_sources_changed")
    return p


def effective(p, entry):
    key = entry["suite"]; old = originals()[key]
    return {**old, "schema": SCHEMA, "sha256": p["sha256"], "arms": ARMS, "lifecycle_versions": LIFECYCLE,
        "runtime": p["runtime"], "runtime_delta": p["runtime_delta"], "source_hashes": p["source_hashes"],
        "output": str(Path(p["campaign"])/key), "ledger": p["new_ledgers"][key],
        "arm_ledgers": {ARM:p["new_ledgers"][key]}, "concurrency": 1,
        "maximum_posts": LIMITS[key][0], "maximum_tokens": LIMITS[key][1],
        "maximum_total_posts": LIMITS[key][0], "maximum_total_tokens": LIMITS[key][1],
        "expected_conversations": COUNTS[key][0], "expected_messages": COUNTS[key][1],
        "repeat_index": int(key[-1]) if key.startswith("boundary6_r") else 1,
        "schedule": [{k:e[k] for k in ("arm", "case_id", "output")} for e in p["entries"] if e["suite"] == key]}


async def run_case(args):
    from gmagent.llm_http_pool import llm_http_session
    sys.path.insert(0, str(common.SOURCE / "scripts"))
    import calibration_run
    original = calibration_run.configure
    def configure(path, arm):
        policy = original(path, arm)
        policy.update(GM_AGENT_RECEIPT_CONTRACT="1", GM_AGENT_CHAT_CONNECTION_POOL_SCOPE="worker")
        os.environ.update(policy)
        return policy
    os.environ.update(GM_AGENT_CHAT_CONNECTION_REUSE="1", GM_AGENT_CHAT_CONNECTION_POOL_SCOPE="worker")
    with patch.multiple(shared, validate=validate, effective=effective, TOTAL_TOKENS=TOTAL_TOKENS, TOTAL_POSTS=TOTAL_POSTS), patch.object(profile, "ARMS", ARMS), patch.object(calibration_run, "configure", configure):
        async with llm_http_session():
            return await shared.run_case(args)


def run_all(args):
    p = validate(args.plan)
    if not args.paid_authorized: raise ValueError("paid_authorization_required")
    root = Path(p["campaign"]); lock = root/"i14_suite.lock"
    root.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock, os.O_CREAT|os.O_EXCL|os.O_WRONLY)
    try:
        token = secrets.token_hex(32)
        os.write(fd, json.dumps({"pid":os.getpid(), "token":token, "plan_sha256":p["sha256"]}).encode())
        for i, entry in enumerate(p["entries"]):
            validate(args.plan); shared.usage(p)
            row = {k:entry[k] for k in ("arm", "case_id", "output")}
            if Path(entry["output"]).exists():
                runner.verify_row(effective(p, entry), row)
                print("RETAIN", i+1, "/33", entry["suite"], entry["case_id"], flush=True)
                continue
            print("START", i+1, "/33", entry["suite"], entry["case_id"], flush=True)
            code = subprocess.call([sys.executable, "-B", "-X", "utf8", "-m", "scripts.i14r7_eval", "run-case",
                "--plan", str(args.plan.resolve()), "--index", str(i), "--env-file", str(args.env_file), "--paid-authorized"],
                cwd=ROOT, env={**os.environ, shared.SCHEDULER_TOKEN_ENV:token})
            append(root/"schedule.jsonl", {**entry, "plan_sha256":p["sha256"], "process_exit_code":code})
            if code not in (0, 1): return code
            shared.usage(p); runner.verify_row(effective(p, entry), row)
        validate(args.plan)
        print("COMPLETE 33 first attempts; negatives retained.", flush=True)
        return 0
    finally:
        os.close(fd); lock.unlink()


def analyze(args):
    p = validate(args.plan, archived=True)
    plan = effective(p, next(e for e in p["entries"] if e["suite"] == args.suite))
    targets = {k: Path(str(args.report_prefix)+f"_{k}.json") for k in ("STATS", "REVIEW")}
    if args.suite in ("main19", "heldout5"): targets["RESULT"] = Path(str(args.report_prefix)+"_RESULT.json")
    if any(f.exists() for f in targets.values()): raise ValueError("fresh_reports_required")
    def schedule(root, ids, repeat):
        return [{"arm":ARM, "case_id":cid, "output":str(root/ARM/f"c{i:03}")} for i,cid in enumerate(ids,1)]
    with patch.multiple(analysis, SCHEMA=SCHEMA, ARMS=ARMS, LIFECYCLE=LIFECYCLE, schedule=schedule), patch.object(profile,"ARMS",ARMS):
        stats, review = analysis.analyze(plan), analysis.review(plan)
    if "RESULT" in targets:
        history = {**analysis.old.HISTORY, "saved_I13R1":ROOT/f"eval_i13_r1_20260917/{args.suite}/I13R1_PC1",
            "saved_I14R1":ROOT/f"eval_i14_20260917/repair_r1/{args.suite}/I14R1_PC1",
            "saved_I14R2":ROOT/f"eval_i14_r2_20260917/{args.suite}/I14R2_PC1",
            "saved_I14R3":ROOT/f"eval_i14_r3_20260917/{args.suite}/I14R3_PC1",
            "saved_I14R4":ROOT/f"eval_i14_r4_20260917/{args.suite}/I14R4_PC1",
            "I14R5_PC1":ROOT/f"eval_i14_r5_20260918/{args.suite}/I14R5_PC1",
            "I14R6_PC1":ROOT/f"eval_i14_r6_20260918/{args.suite}/I14R6_PC1"}
        for arm in ("I13R1_PC1", "I14_PC1"):
            history["saved_campaign_"+arm] = ROOT/f"eval_i14_20260917/{args.suite}_r1/{arm}"
        with patch.object(analysis.old,"HISTORY",history): command = analysis.old.score_command(plan, targets["RESULT"])
        command[command.index("--reference")+1] = ARM
        subprocess.run(command, cwd=ROOT, check=True)
    save(targets["STATS"], stats, exclusive=True); save(targets["REVIEW"], review, exclusive=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "run-all", "run-case", "analyze"))
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--campaign", type=Path, default=Path("eval_i14_r7_20260918"))
    parser.add_argument("--index", type=int)
    parser.add_argument("--suite", choices=tuple(COUNTS))
    parser.add_argument("--report-prefix", type=Path)
    parser.add_argument("--env-file", type=Path, default=Path("D:/dev/MAOS/gmagent/.env"))
    parser.add_argument("--paid-authorized", action="store_true"); parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if args.command == "prepare": print(prepare(args.plan, args.campaign)["sha256"])
    elif args.command == "run-case":
        if args.index not in range(33): parser.error("run-case needs index 0..32")
        raise SystemExit(asyncio.run(run_case(args)))
    elif args.command == "analyze":
        if not args.suite or not args.report_prefix: parser.error("analyze needs suite and report-prefix")
        analyze(args)
    else: raise SystemExit(run_all(args))


if __name__ == "__main__": main()


