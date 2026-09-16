"""Small I12 profile adapter around unchanged I11 continuous replay and receipts."""
import argparse
import asyncio
from contextlib import contextmanager
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

from .profile import ARMS, LIMITS, ROOT, prepare, validate
from experiments.independent_entry_i11 import runner as inherited, receipt as receipts
from experiments.independent_entry_i11.common import SOURCE, append, read

_INSPECT = receipts.inspect_attempt


def inspect_attempt(plan, row):
    audit = _INSPECT(plan, row)
    policy = read(Path(row["output"]) / "preflight.json")["common_configuration"]
    wanted = plan["lifecycle_versions"][row["arm"]]
    if policy.get("GM_AGENT_LIFECYCLE_CONTRACT_VERSION") != wanted:
        raise ValueError("actual_lifecycle_contract_flag_mismatch")
    return {**audit, "lifecycle_contract_version": wanted}


@contextmanager
def profile_scope(plan, arm):
    sys.path.insert(0, str(SOURCE / "scripts"))
    import calibration_run
    original = calibration_run.configure

    def configure(path, model_arm):
        policy = original(path, model_arm)
        policy.update(GM_AGENT_LIFECYCLE_CONTRACT_VERSION=plan["lifecycle_versions"][arm],
            GM_AGENT_INDEPENDENT_ENTRY_VERSION="i11", GM_AGENT_PROTOCOL_COMPAT_ENABLED="1",
            GM_AGENT_ONESHOT_ENTRY_VERSION="legacy")
        os.environ.update(policy)
        return policy

    with patch.object(calibration_run, "configure", configure), \
         patch.object(inherited, "validate", validate), \
         patch.object(receipts, "inspect_attempt", inspect_attempt):
        yield


def verify_row(plan, row):
    if plan["suite"] == "batch2":
        from .batch import verify
        return verify(plan, row)
    with patch.object(receipts, "inspect_attempt", inspect_attempt):
        return receipts.verify_resume(plan, row)


async def run_case(args):
    plan = validate(args.plan)
    row = inherited.selected_row(plan, args.arm, args.case_id)
    inherited.hard_stop_check(plan)
    with profile_scope(plan, args.arm):
        if plan["suite"] == "batch2":
            from .batch import run_case as run_batch
            return await run_batch(args, plan, row)
        return await inherited.run_case(args)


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
            inherited.hard_stop_check(plan)
            directory = Path(row["output"])
            if directory.exists() and any(directory.iterdir()):
                verify_row(plan, row)
                print(f"RETAIN {index}/{len(plan['schedule'])} {row['arm']} {row['case_id']}", flush=True)
                continue
            command = [sys.executable, "-B", "-X", "utf8", "-m", __package__ + ".runner", "run-case",
                "--plan", str(args.plan.resolve()), "--arm", row["arm"], "--case-id", row["case_id"],
                "--env-file", str(args.env_file), "--paid-authorized"]
            print(f"START {index}/{len(plan['schedule'])} {row['arm']} {row['case_id']}", flush=True)
            code = subprocess.call(command, cwd=ROOT)
            append(output / "schedule.jsonl", {**row, "process_exit_code": code})
            if code not in (0, 1):
                return code
            inherited.hard_stop_check(plan)
            verify_row(plan, row)
        print(f"COMPLETE {len(plan['schedule'])} archived first attempts; negative model results retained.", flush=True)
        return 0
    finally:
        os.close(descriptor)
        lock.unlink()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "run-case", "run-all"))
    parser.add_argument("--plan", required=True, type=Path)
    parser.add_argument("--suite", choices=tuple(LIMITS), default="main19")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--arm", choices=tuple(ARMS))
    parser.add_argument("--case-id")
    parser.add_argument("--env-file", type=Path, default=Path("D:/dev/MAOS/gmagent/.env"))
    parser.add_argument("--paid-authorized", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if args.command == "prepare":
        if not args.output:
            parser.error("prepare requires fresh short --output")
        print(prepare(args.plan, args.output, args.suite)["sha256"])
    elif args.command == "run-case":
        if not args.arm or not args.case_id:
            parser.error("run-case requires arm/case-id")
        raise SystemExit(asyncio.run(run_case(args)))
    else:
        raise SystemExit(run_all(args))


if __name__ == "__main__":
    main()
