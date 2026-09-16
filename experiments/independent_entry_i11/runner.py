"""Fresh I1.1 first-attempt replay. Model failures do not truncate the 19-case population."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import patch

from .budget import DiagnosticCircuit
from .common import ARMS, ROOT, SOURCE, append, focus, read, save
from .plan import prepare, validate
from .receipt import finalize, identity_for, verify_resume


def selected_row(plan, arm, case_id):
    matches = [row for row in plan["schedule"] if (row["arm"], row["case_id"]) == (arm, case_id)]
    if len(matches) != 1:
        raise ValueError("unregistered_case_arm")
    return matches[0]


def hard_stop_check(plan):
    ledger = Path(plan["ledger"])
    if ledger.exists() and read(ledger).get("stop_reason"):
        raise ValueError("existing_hard_stop_requires_review_no_budget_reset")


async def run_case(args):
    plan = validate(args.plan)
    hard_stop_check(plan)
    row = selected_row(plan, args.arm, args.case_id)
    if not args.paid_authorized and not args.dry_run:
        raise ValueError("paid_authorization_required")
    sys.path.insert(0, str(SOURCE / "scripts"))
    import calibration_run
    original_configure = calibration_run.configure

    def configure(path, arm):
        policy = original_configure(path, arm)
        policy.update(GM_AGENT_INDEPENDENT_ENTRY_VERSION=plan["arms"][args.arm],
                      GM_AGENT_PROTOCOL_COMPAT_ENABLED="1", GM_AGENT_ONESHOT_ENTRY_VERSION="legacy")
        os.environ.update(policy)
        return policy

    focus.MAX_REQUESTS, focus.MAX_TOKENS = plan["maximum_posts"], plan["maximum_tokens"]
    os.environ["NO_PROXY"] = "api.deepseek.com"
    output, ledger = Path(row["output"]), Path(plan["ledger"])
    options = SimpleNamespace(arm="OFF", case_id=args.case_id, commit=plan["runtime"]["head"],
        bundle=Path(plan["bundle"]), run_id="I11_19_" + plan["sha256"][:12],
        env_file=args.env_file, output=output, ledger=ledger,
        paid_authorized=args.paid_authorized, dry_run=args.dry_run)
    lock = ledger.with_suffix(".worker.lock")
    ledger.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    try:
        os.write(descriptor, str(os.getpid()).encode())
        with patch.object(calibration_run, "configure", configure), patch.object(focus, "FocusBudgetCircuit", DiagnosticCircuit):
            code = await focus.run_one(options)
        if not args.dry_run:
            save(output / "paired_identity.json", identity_for(plan, row), exclusive=True)
            if code in (0, 1):
                finalize(plan, row, code)
        return code
    finally:
        os.close(descriptor)
        lock.unlink()


def run_all(args):
    plan = validate(args.plan)
    if not args.paid_authorized:
        raise ValueError("paid_authorization_required")
    output = Path(plan["output"])
    output.mkdir(parents=True, exist_ok=True)
    lock = output / "scheduler.lock"
    descriptor = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    try:
        os.write(descriptor, str(os.getpid()).encode())
        for index, row in enumerate(plan["schedule"], 1):
            validate(args.plan)
            hard_stop_check(plan)
            directory = Path(row["output"])
            if directory.exists() and any(directory.iterdir()):
                verify_resume(plan, row)
                print(f"RETAIN {index}/38 {row['arm']} {row['case_id']}", flush=True)
                continue
            command = [sys.executable, "-B", "-X", "utf8", "-m", __package__ + ".runner", "run-case",
                "--plan", str(args.plan.resolve()), "--arm", row["arm"], "--case-id", row["case_id"],
                "--env-file", str(args.env_file), "--paid-authorized"]
            print(f"START {index}/38 {row['arm']} {row['case_id']}", flush=True)
            code = subprocess.call(command, cwd=ROOT)
            append(output / "schedule.jsonl", {**row, "process_exit_code": code})
            if code not in (0, 1):
                return code
            hard_stop_check(plan)
            receipt = verify_resume(plan, row)
            print("RECORDED " + json.dumps({"arm": row["arm"], "case_id": row["case_id"],
                "model_run_valid": receipt["audit"]["model_run_valid"],
                "conversation_complete": receipt["audit"]["conversation_complete"]}), flush=True)
        print("COMPLETE: 38 archived first attempts; model failures retained, not automatically passes.", flush=True)
        return 0
    finally:
        os.close(descriptor)
        lock.unlink()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "run-case", "run-all"))
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--arm", choices=tuple(ARMS))
    parser.add_argument("--case-id")
    parser.add_argument("--env-file", type=Path, default=Path("D:/dev/MAOS/gmagent/.env"))
    parser.add_argument("--paid-authorized", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if args.command == "prepare":
        if not args.output:
            parser.error("prepare requires a fresh short --output directory")
        print(prepare(args.plan, args.output)["sha256"])
    elif args.command == "run-case":
        if not args.arm or not args.case_id:
            parser.error("run-case requires --arm and --case-id")
        raise SystemExit(asyncio.run(run_case(args)))
    else:
        raise SystemExit(run_all(args))


if __name__ == "__main__":
    main()
