"""I13 CLI adapter; no copy of the continuous engine, transport or receipts."""
import argparse
import asyncio
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

from .profile import ARMS, LIMITS, ROOT, prepare, validate
from experiments.independent_entry_i12 import runner as previous, batch
from experiments.independent_entry_i11.common import append

verify_row = previous.verify_row


async def run_case(args):
    with patch.object(previous, "validate", validate), patch.object(batch, "validate", validate):
        return await previous.run_case(args)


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
            previous.inherited.hard_stop_check(plan)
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
            previous.inherited.hard_stop_check(plan)
            verify_row(plan, row)
        print(f"COMPLETE {len(plan['schedule'])} archived first attempts; negative results retained.", flush=True)
        return 0
    finally:
        os.close(descriptor)
        lock.unlink()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "run-all", "run-case"))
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
            parser.error("prepare requires --output")
        print(prepare(args.plan, args.output, args.suite)["sha256"])
    elif args.command == "run-case":
        if not args.arm or not args.case_id:
            parser.error("run-case requires --arm and --case-id")
        raise SystemExit(asyncio.run(run_case(args)))
    else:
        raise SystemExit(run_all(args))


if __name__ == "__main__":
    main()
