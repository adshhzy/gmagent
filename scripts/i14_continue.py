"""Resume ONLY unstarted I14 diagnostics with new budgets, never replay failures."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
from unittest.mock import patch

from scripts.i14_eval import profile, runner
from experiments.independent_entry_i11.common import ROOT, checked, read, save, sealed, file_hash, append

TOTAL_TOKENS = 8640000
TOTAL_POSTS = 1172
NEW_ARM_TOKENS = 900000
SCHEDULER_TOKEN_ENV = "GM_AGENT_I14_CONTINUATION_TOKEN"


def prepare(path, campaign):
    campaign = campaign.resolve()
    root = campaign / "continuation"
    if root.exists() and any(root.iterdir()):
        raise ValueError("fresh_continuation_required")
    plans = {}
    for source in sorted((campaign / "preregister").glob("*.json")):
        if not source.stem.endswith("_bundle"):
            plans[str(source)] = profile.validate(source)
    if len(plans) != 7:
        raise ValueError("expected_original_seven_plans")
    budgets = {}
    for value in plans.values():
        for ledger in value["arm_ledgers"].values():
            file = Path(ledger)
            if file.exists():
                state = read(file)
                if state["charged_tokens"] != state["reported_total_tokens"]:
                    raise ValueError("original_request_unsettled")
                budgets[str(file)] = {"sha256": file_hash(file), "tokens": state["reported_total_tokens"],
                    "posts": state["physical_requests"], "stop_reason": state.get("stop_reason")}
    entries, ledgers = [], {}
    for source, original in plans.items():
        if original["suite"] != "boundary6":
            continue
        repeat = original["repeat_index"]
        for row in original["schedule"]:
            index = original["case_ids"].index(row["case_id"]) + 1
            if repeat == 1 and index < 4:
                continue
            if Path(row["output"]).exists():
                raise ValueError("selected_attempt_already_started:" + row["output"])
            key = f"r{repeat}_{row['arm']}"
            ledgers[key] = str(root / f"r{repeat}" / row["arm"] / "budget.json")
            entries.append({"source_plan": source, "source_plan_sha256": original["sha256"],
                "repeat_index": repeat, "arm": row["arm"], "case_id": row["case_id"],
                "original_output": row["output"], "output": str(root / f"r{repeat}" / row["arm"] / f"c{index:03}"),
                "ledger_key": key})
    if len(entries) != 30:
        raise ValueError("expected_exactly_30_unstarted_attempts")
    sources = [Path(__file__).resolve(), ROOT / "tests/test_i14_continue.py"]
    result = sealed({"schema": "i14-unstarted-continuation.1", "campaign": str(campaign),
        "source_plans": {source: original["sha256"] for source, original in plans.items()},
        "tool_sources": {str(file): file_hash(file) for file in sources}, "base_ledgers": budgets,
        "base_tokens": sum(x["tokens"] for x in budgets.values()), "base_posts": sum(x["posts"] for x in budgets.values()),
        "maximum_campaign_tokens": TOTAL_TOKENS, "maximum_campaign_posts": TOTAL_POSTS,
        "new_arm_tokens": NEW_ARM_TOKENS, "new_ledgers": ledgers, "entries": entries,
        "concurrency": 1, "timing_scope": "Serial diagnostic continuation, not a new paired-latency experiment.",
        "failure_policy": "Original notice/c003 failures retained and never replaced. Only original not-started entries mapped one-to-one. Classified model negatives continue; source/network/budget stop."})
    if result["base_tokens"] >= TOTAL_TOKENS or result["base_posts"] >= TOTAL_POSTS:
        raise ValueError("campaign_budget_already_spent")
    save(path, result, exclusive=True)
    return result


def validate(path):
    plan = checked(path)
    if (plan["schema"] != "i14-unstarted-continuation.1" or plan["concurrency"] != 1
            or plan["maximum_campaign_tokens"] != TOTAL_TOKENS or plan["maximum_campaign_posts"] != TOTAL_POSTS
            or plan["new_arm_tokens"] != NEW_ARM_TOKENS or len(plan["entries"]) != 30):
        raise ValueError("continuation_contract_changed")
    for source, sha in plan["tool_sources"].items():
        if file_hash(source) != sha:
            raise ValueError("continuation_tool_changed")
    originals = {}
    for source, sha in plan["source_plans"].items():
        original = profile.validate(Path(source))
        if original["sha256"] != sha:
            raise ValueError("original_plan_changed")
        originals[source] = original
    known_ledgers = {p for value in originals.values() for p in value["arm_ledgers"].values() if Path(p).exists()}
    if known_ledgers != set(plan["base_ledgers"]):
        raise ValueError("original_ledger_population_changed")
    expected = []
    for source, original in originals.items():
        if original["suite"] == "boundary6":
            expected += [(source, r["arm"], r["case_id"]) for r in original["schedule"]
                if original["repeat_index"] > 1 or original["case_ids"].index(r["case_id"]) >= 3]
    actual = [(e["source_plan"], e["arm"], e["case_id"]) for e in plan["entries"]]
    if actual != expected:
        raise ValueError("continuation_population_changed")
    if set(plan["new_ledgers"]) != {e["ledger_key"] for e in plan["entries"]} or len(set(plan["new_ledgers"].values())) != 6:
        raise ValueError("continuation_ledger_population_changed")
    for ledger, evidence in plan["base_ledgers"].items():
        if file_hash(ledger) != evidence["sha256"]:
            raise ValueError("original_budget_changed_after_continuation_freeze")
    if (sum(x["tokens"] for x in plan["base_ledgers"].values()) != plan["base_tokens"]
            or sum(x["posts"] for x in plan["base_ledgers"].values()) != plan["base_posts"]):
        raise ValueError("base_usage_inconsistent")
    for entry in plan["entries"]:
        old = originals[entry["source_plan"]]
        row = next(r for r in old["schedule"] if (r["arm"],r["case_id"]) == (entry["arm"],entry["case_id"]))
        if entry["original_output"] != row["output"] or Path(row["output"]).exists():
            raise ValueError("original_attempt_started_or_mapping_changed")
        index = old["case_ids"].index(entry["case_id"]) + 1
        base = Path(plan["campaign"]) / "continuation" / f"r{old['repeat_index']}" / entry["arm"]
        if (entry["output"] != str(base / f"c{index:03}") or plan["new_ledgers"][entry["ledger_key"]] != str(base / "budget.json")
                or entry["repeat_index"] != old["repeat_index"] or entry["source_plan_sha256"] != old["sha256"]):
            raise ValueError("continuation_path_or_source_changed")
    return plan


def effective(plan, entry):
    original = checked(Path(entry["source_plan"]))
    return {**original, "sha256": plan["sha256"], "maximum_tokens": NEW_ARM_TOKENS,
        "ledger": plan["new_ledgers"][entry["ledger_key"]],
        "arm_ledgers": {entry["arm"]: plan["new_ledgers"][entry["ledger_key"]]},
        "schedule": [{key: entry[key] for key in ("arm", "case_id", "output")}],
        "continuation_source_plan_sha256": original["sha256"]}


def usage(plan):
    tokens, posts = plan["base_tokens"], plan["base_posts"]
    for path in plan["new_ledgers"].values():
        if Path(path).exists():
            value = read(path)
            if value.get("stop_reason"):
                raise ValueError("continuation_hard_stop_no_reset")
            tokens += value["charged_tokens"]
            posts += value["physical_requests"]
    return tokens, posts


def reserve_check(plan, reserve):
    for path, sha in plan["tool_sources"].items():
        if file_hash(path) != sha:
            raise ValueError("continuation_tool_changed")
    for path, record in plan["base_ledgers"].items():
        if file_hash(path) != record["sha256"]:
            raise ValueError("original_budget_changed")
    tokens, posts = usage(plan)
    if tokens + reserve > TOTAL_TOKENS or posts + 1 > TOTAL_POSTS:
        raise ValueError("continuation_campaign_reservation_cap")


async def run_case(args):
    plan = validate(args.plan)
    if not args.dry_run:
        lock = Path(plan["campaign"]) / "i14_suite.lock"
        owner = read(lock) if lock.exists() else {}
        token = os.environ.get(SCHEDULER_TOKEN_ENV, "")
        if (not token or not secrets.compare_digest(token, str(owner.get("token", "")))
                or owner.get("plan_sha256") != plan["sha256"]):
            raise ValueError("run_case_requires_serial_parent_scheduler")
    entry = plan["entries"][args.index]
    measured = effective(plan, entry)
    original_class = runner.TimingCircuit
    class CampaignCircuit(original_class):
        async def send(self, original, client, request, **kwargs):
            body = json.loads(request.content)
            reserve = len(request.content) + 4096 + int(body.get("max_tokens") or body.get("max_completion_tokens") or 393216)
            try:
                reserve_check(plan, reserve)
            except ValueError:
                self.stop("continuation_campaign_guard")
                raise
            return await super().send(original, client, request, **kwargs)
    def validate_effective(_):
        validate(args.plan)
        return measured
    args.arm, args.case_id = entry["arm"], entry["case_id"]
    with patch.object(runner, "validate", validate_effective), patch.object(runner, "TimingCircuit", CampaignCircuit):
        return await runner.run_case(args)


def run_all(args):
    plan = validate(args.plan)
    if not args.paid_authorized:
        raise ValueError("paid_authorization_required")
    root = Path(plan["campaign"])
    lock = root / "i14_suite.lock"
    fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    try:
        token = secrets.token_hex(32)
        os.write(fd, json.dumps({"pid": os.getpid(), "token": token, "plan_sha256": plan["sha256"]}).encode())
        for index, entry in enumerate(plan["entries"]):
            validate(args.plan); usage(plan)
            row = {k:entry[k] for k in ("arm","case_id","output")}
            if Path(entry["output"]).exists():
                runner.verify_row(effective(plan,entry),row)
                print("RETAIN",index+1,entry["arm"],entry["case_id"],flush=True)
                continue
            print("START",index+1,"/30",entry["arm"],entry["case_id"],flush=True)
            code = subprocess.call([sys.executable,"-B","-X","utf8","-m","scripts.i14_continue","run-case",
                "--plan",str(args.plan.resolve()),"--index",str(index),"--env-file",str(args.env_file),"--paid-authorized"],
                cwd=ROOT, env={**os.environ, SCHEDULER_TOKEN_ENV: token})
            append(root/"continuation_schedule.jsonl",{**entry,"continuation_plan_sha256":plan["sha256"],"process_exit_code":code})
            if code not in (0,1):return code
            usage(plan)
            runner.verify_row(effective(plan,entry),row)
        validate(args.plan)
        print("COMPLETE 30 originally unstarted attempts; earlier failures remain failures.",flush=True)
        return 0
    finally:
        os.close(fd);lock.unlink()


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("command",choices=("prepare","run-all","run-case"))
    p.add_argument("--plan",type=Path,required=True)
    p.add_argument("--campaign",type=Path,default=Path("eval_i14_20260917"))
    p.add_argument("--index",type=int)
    p.add_argument("--env-file",type=Path,default=Path("D:/dev/MAOS/gmagent/.env"))
    p.add_argument("--paid-authorized",action="store_true")
    p.add_argument("--dry-run",action="store_true")
    args=p.parse_args()
    if args.command=="prepare":print(prepare(args.plan,args.campaign)["sha256"])
    elif args.command=="run-case":
        if args.index is None or args.index not in range(30):p.error("run-case requires index 0..29")
        raise SystemExit(asyncio.run(run_case(args)))
    else:raise SystemExit(run_all(args))


if __name__=="__main__":main()
