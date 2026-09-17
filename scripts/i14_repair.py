"""I14r1 single-candidate replay: exact existing cohorts, one campaign budget."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
from unittest.mock import patch

from scripts import i14_continue as shared
from scripts.i14_eval import profile, runner, analysis
from experiments.independent_entry_i11 import common
from experiments.independent_entry_i11.common import ROOT, checked, read, save, sealed, file_hash, append

ARM = "I14R1_PC1"
ARMS = {ARM: "i11"}
LIFECYCLE = {ARM: "i14"}
PARENT = "127e8050"
SCHEMA = "i14r1-candidate-campaign.1"
COUNTS = {"main19": (19,75), "heldout5": (5,8), "batch2": (2,5), "notice1": (1,3), "boundary6": (6,18)}
LIMITS = {"main19": (260,1800000), "heldout5": (50,900000), "batch2": (20,900000),
          "notice1": (24,900000), "boundary6": (80,900000)}


def sources():
    result = profile.sources()
    for file in (Path(__file__).resolve(), Path(shared.__file__).resolve(), ROOT/"tests/test_i14_repair.py", ROOT/"tests/test_i14_continue.py"):
        result[str(file)] = file_hash(file)
    return result


def source_plan(path, suite):
    original = checked(path)
    if original["suite"] != suite or original["repeat_index"] != 1:
        raise ValueError("wrong_original_suite")
    if suite == "batch2":
        cohort = original["diagnostic_cases"]
        if cohort != profile.cohort(suite):
            raise ValueError("original_batch_changed")
        ids = [case["id"] for case in cohort]
        messages = sum(len(case["messages"]) for case in cohort)
    else:
        cohort = checked(original["bundle"])
        if cohort != profile.cohort(suite) or cohort["sha256"] != original["bundle_sha256"]:
            raise ValueError("original_case_contract_clock_changed")
        ids = cohort["case_ids"]
        messages = sum(len(cohort["cases"][cid]["messages"]) for cid in ids)
    if (len(ids),messages) != COUNTS[suite] or original["case_ids"] != ids:
        raise ValueError("original_population_changed")
    return original


def entries_for(campaign, originals):
    return [{"suite":suite,"arm":ARM,"case_id":cid,"ledger_key":suite,
        "output":str(campaign/"repair_r1"/suite/ARM/f"c{index:03}")}
        for suite in COUNTS for index,cid in enumerate(originals[suite]["case_ids"],1)]


def prepare(path, campaign):
    campaign = campaign.resolve()
    if (campaign/"i14_suite.lock").exists():
        raise ValueError("campaign_still_running")
    output = campaign/"repair_r1"
    if output.exists() and any(output.iterdir()):
        raise ValueError("fresh_repair_output_required")
    originals = {suite:source_plan(campaign/"preregister"/f"{suite}_r1.json",suite) for suite in COUNTS}
    budgets = {}
    for file in sorted(campaign.rglob("budget.json")):
        value = read(file)
        if value["charged_tokens"] != value["reported_total_tokens"]:
            raise ValueError("prior_request_unsettled")
        budgets[str(file)] = {"sha256":file_hash(file),"tokens":value["reported_total_tokens"],
            "posts":value["physical_requests"],"stop_reason":value.get("stop_reason")}
    if not budgets:
        raise ValueError("prior_campaign_usage_required")
    with patch.object(common,"PARENT",PARENT):
        runtime, delta = common.source_manifest(ROOT), common.runtime_delta()
    if runtime["status"]:
        raise ValueError("runtime_must_be_frozen_clean")
    payload = {"schema":SCHEMA,"campaign":str(campaign),"parent":PARENT,"runtime":runtime,"runtime_delta":delta,
        "source_hashes":sources(),"tool_sources":sources(),
        "source_plans":{suite:{"path":str(campaign/"preregister"/f"{suite}_r1.json"),"sha256":old["sha256"]} for suite,old in originals.items()},
        "base_ledgers":budgets,"base_tokens":sum(v["tokens"] for v in budgets.values()),
        "base_posts":sum(v["posts"] for v in budgets.values()),
        "new_ledgers":{s:str(output/s/"budget.json") for s in COUNTS},
        "maximum_campaign_tokens":shared.TOTAL_TOKENS,"maximum_campaign_posts":shared.TOTAL_POSTS,
        "limits":{s:list(v) for s,v in LIMITS.items()},"entries":entries_for(campaign,originals),
        "arms":ARMS,"lifecycle_versions":LIFECYCLE,"concurrency":1,
        "expected_conversations":33,"expected_messages":109,
        "comparison":"Candidate-only I14r1, new frozen runtime. Saved I14/I13R1 and historical best are not same-time causal latency controls.",
        "failure_policy":"All first attempts retained. Classified model negatives continue; network, source, budget and unknown partial attempt stop. Prior failures never overwritten.",
        "score_contract":"Original gold unchanged. main19/heldout5 scored; batch/notice/boundary are diagnostic semantic review, not golden accuracy."}
    plan = sealed(payload)
    if plan["base_tokens"] >= shared.TOTAL_TOKENS or plan["base_posts"] >= shared.TOTAL_POSTS:
        raise ValueError("campaign_budget_spent")
    save(path,plan,exclusive=True)
    return plan


def validate(path, *, archived=False):
    plan = checked(path)
    if (plan["schema"] != SCHEMA or plan["arms"] != ARMS or plan["lifecycle_versions"] != LIFECYCLE
            or plan["concurrency"] != 1 or plan["limits"] != {s:list(v) for s,v in LIMITS.items()}
            or (plan["maximum_campaign_tokens"],plan["maximum_campaign_posts"]) != (shared.TOTAL_TOKENS,shared.TOTAL_POSTS)
            or (plan["expected_conversations"],plan["expected_messages"]) != (33,109)):
        raise ValueError("repair_contract_changed")
    originals = {}
    for suite in COUNTS:
        source = plan["source_plans"][suite]
        old = source_plan(source["path"],suite)
        if old["sha256"] != source["sha256"]:
            raise ValueError("registered_original_changed")
        originals[suite]=old
    campaign = Path(plan["campaign"])
    if (plan["entries"] != entries_for(campaign,originals)
            or plan["new_ledgers"] != {s:str(campaign/"repair_r1"/s/"budget.json") for s in COUNTS}):
        raise ValueError("repair_population_or_output_changed")
    for file,evidence in plan["base_ledgers"].items():
        if file_hash(file) != evidence["sha256"]:
            raise ValueError("prior_campaign_budget_changed")
    prior = {str(p) for p in campaign.rglob("budget.json") if str(p) not in plan["new_ledgers"].values()}
    if prior != set(plan["base_ledgers"]):
        raise ValueError("prior_campaign_ledger_population_changed")
    if (plan["base_tokens"] != sum(v["tokens"] for v in plan["base_ledgers"].values())
            or plan["base_posts"] != sum(v["posts"] for v in plan["base_ledgers"].values())):
        raise ValueError("prior_campaign_usage_changed")
    if not archived:
        with patch.object(common,"PARENT",PARENT):common.validate_sources(plan)
        if plan["tool_sources"] != plan["source_hashes"]:
            raise ValueError("repair_guard_sources_changed")
    return plan


def effective(plan, entry):
    suite = entry["suite"]
    old = checked(plan["source_plans"][suite]["path"])
    return {**old,"schema":"i14r1-candidate-suite.1","sha256":plan["sha256"],"suite":suite,
        "arms":ARMS,"lifecycle_versions":LIFECYCLE,"runtime":plan["runtime"],"runtime_delta":plan["runtime_delta"],
        "source_hashes":plan["source_hashes"],"output":str(Path(plan["campaign"])/"repair_r1"/suite),
        "ledger":plan["new_ledgers"][suite],"arm_ledgers":{ARM:plan["new_ledgers"][suite]},
        "maximum_posts":LIMITS[suite][0],"maximum_tokens":LIMITS[suite][1],
        "maximum_total_posts":LIMITS[suite][0],"maximum_total_tokens":LIMITS[suite][1],
        "expected_conversations":COUNTS[suite][0],"expected_messages":COUNTS[suite][1],
        "schedule":[{k:e[k] for k in ("arm","case_id","output")} for e in plan["entries"] if e["suite"]==suite],
        "concurrency":1,"comparison":plan["comparison"],"source_plan_sha256":old["sha256"]}


async def run_case(args):
    # Borrow the already tested Windows nonce handshake and aggregate reservation guard.
    with patch.object(shared,"validate",validate), patch.object(shared,"effective",effective), patch.object(profile,"ARMS",ARMS):
        return await shared.run_case(args)


def run_all(args):
    plan = validate(args.plan)
    if not args.paid_authorized:raise ValueError("paid_authorization_required")
    root=Path(plan["campaign"]); lock=root/"i14_suite.lock"
    fd=os.open(lock,os.O_CREAT|os.O_EXCL|os.O_WRONLY)
    try:
        token=secrets.token_hex(32)
        os.write(fd,json.dumps({"pid":os.getpid(),"token":token,"plan_sha256":plan["sha256"]}).encode())
        for index,entry in enumerate(plan["entries"]):
            validate(args.plan); shared.usage(plan)
            row={k:entry[k] for k in ("arm","case_id","output")}
            if Path(entry["output"]).exists():
                runner.verify_row(effective(plan,entry),row)
                print("RETAIN",index+1,"/33",entry["suite"],entry["case_id"],flush=True)
                continue
            print("START",index+1,"/33",entry["suite"],entry["case_id"],flush=True)
            code=subprocess.call([sys.executable,"-B","-X","utf8","-m","scripts.i14_repair","run-case",
                "--plan",str(args.plan.resolve()),"--index",str(index),"--env-file",str(args.env_file),"--paid-authorized"],
                cwd=ROOT,env={**os.environ,shared.SCHEDULER_TOKEN_ENV:token})
            append(root/"repair_r1_schedule.jsonl",{**entry,"plan_sha256":plan["sha256"],"process_exit_code":code})
            if code not in (0,1):return code
            shared.usage(plan);runner.verify_row(effective(plan,entry),row)
        validate(args.plan)
        print("COMPLETE 33 first attempts; negatives retained, not automatic semantic passes.",flush=True)
        return 0
    finally:os.close(fd);lock.unlink()


def analyze(args):
    registered=validate(args.plan,archived=True)
    entry=next(e for e in registered["entries"] if e["suite"]==args.suite)
    plan=effective(registered,entry)
    targets={k:Path(str(args.report_prefix)+f"_{k}.json") for k in ("STATS","REVIEW")}
    if args.suite in ("main19","heldout5"):targets["RESULT"]=Path(str(args.report_prefix)+"_RESULT.json")
    if any(p.exists() for p in targets.values()):raise ValueError("fresh_reports_required")
    def schedule(root,ids,repeat):return [{"arm":ARM,"case_id":cid,"output":str(root/ARM/f"c{i:03}")} for i,cid in enumerate(ids,1)]
    with patch.multiple(analysis,SCHEMA=plan["schema"],ARMS=ARMS,LIFECYCLE=LIFECYCLE,schedule=schedule),patch.object(profile,"ARMS",ARMS):
        stats,review=analysis.analyze(plan),analysis.review(plan)
    if "RESULT" in targets:
        history={**analysis.old.HISTORY,"saved_I13R1":ROOT/f"eval_i13_r1_20260917/{args.suite}/I13R1_PC1"}
        for label in ("I13R1_PC1","I14_PC1"):
            history["saved_I14_campaign_"+label]=Path(registered["campaign"])/f"{args.suite}_r1"/label
        with patch.object(analysis.old,"HISTORY",history):command=analysis.old.score_command(plan,targets["RESULT"])
        command[command.index("--reference")+1]=ARM
        subprocess.run(command,cwd=ROOT,check=True)
    save(targets["STATS"],stats,exclusive=True);save(targets["REVIEW"],review,exclusive=True)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("command",choices=("prepare","run-all","run-case","analyze"))
    p.add_argument("--plan",type=Path,required=True)
    p.add_argument("--campaign",type=Path,default=Path("eval_i14_20260917"))
    p.add_argument("--index",type=int)
    p.add_argument("--suite",choices=tuple(COUNTS))
    p.add_argument("--report-prefix",type=Path)
    p.add_argument("--env-file",type=Path,default=Path("D:/dev/MAOS/gmagent/.env"))
    p.add_argument("--paid-authorized",action="store_true");p.add_argument("--dry-run",action="store_true")
    args=p.parse_args()
    if args.command=="prepare":print(prepare(args.plan,args.campaign)["sha256"])
    elif args.command=="run-case":
        if args.index is None or args.index not in range(33):p.error("run-case needs index 0..32")
        raise SystemExit(asyncio.run(run_case(args)))
    elif args.command=="analyze":
        if not args.suite or not args.report_prefix:p.error("analyze needs suite and report-prefix")
        analyze(args)
    else:raise SystemExit(run_all(args))


if __name__=="__main__":main()
