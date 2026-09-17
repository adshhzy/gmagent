"""Two isolated arm processes per case pair; no cross-suite concurrency."""
import argparse
import asyncio
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

from .profile import ARMS, LIMITS, ROOT, prepare, validate, arm_plan
from .transport import TimingCircuit
from experiments.independent_entry_i13 import runner as inherited
from experiments.independent_entry_i11.common import append, read, SOURCE

_INSPECT = inherited.previous.inspect_attempt


def inspect(plan, row):
    audit = _INSPECT(plan, row)
    policy = read(Path(row["output"]) / "preflight.json")["common_configuration"]
    if policy.get("GM_AGENT_CHAT_CONNECTION_REUSE") != "1":
        raise ValueError("actual_connection_reuse_not_enabled")
    return {**audit, "connection_reuse_enabled": True}


def verify_row(plan, row):
    with patch.object(inherited.previous, "inspect_attempt", inspect):
        receipt = inherited.verify_row(plan, row)
    if read(Path(row["output"]) / "preflight.json")["common_configuration"].get("GM_AGENT_CHAT_CONNECTION_REUSE") != "1":
        raise ValueError("actual_connection_reuse_not_enabled")
    return receipt


async def run_case(args):
    plan = validate(args.plan)
    selected = arm_plan(plan, args.arm)
    def checked(_):
        validate(args.plan)
        return selected
    sys.path.insert(0, str(SOURCE / "scripts"))
    import calibration_run
    original = calibration_run.configure
    def configure(path, arm):
        policy = original(path, arm)
        policy["GM_AGENT_CHAT_CONNECTION_REUSE"] = "1"
        os.environ.update(policy)
        return policy
    with patch.object(inherited, "validate", checked), patch.object(calibration_run, "configure", configure), \
            patch.object(inherited.previous, "inspect_attempt", inspect), \
            patch.object(inherited.previous.inherited, "DiagnosticCircuit", TimingCircuit), \
            patch.object(inherited.batch, "DiagnosticCircuit", TimingCircuit):
        return await inherited.run_case(args)


def run_all(args):
    plan = validate(args.plan)
    if not args.paid_authorized:
        raise ValueError("paid_authorization_required")
    root = Path(plan["campaign_root"])
    root.mkdir(parents=True, exist_ok=True)
    Path(plan["output"]).mkdir(parents=True, exist_ok=True)
    lock = root / "i14_suite.lock"
    fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    try:
        os.write(fd, str(os.getpid()).encode())
        for index in range(0, len(plan["schedule"]), 2):
            validate(args.plan)
            pair = plan["schedule"][index:index + 2]
            pending = []
            for row in pair:
                inherited.previous.inherited.hard_stop_check(arm_plan(plan, row["arm"]))
                target = Path(row["output"])
                if target.exists() and any(target.iterdir()):
                    verify_row(plan, row)
                    print("RETAIN", row["arm"], row["case_id"], flush=True)
                else:
                    pending.append(row)
            processes = []
            # Each arm writes only its own existing budget/worker lock.
            try:
                for row in pending:
                    command = [sys.executable, "-B", "-X", "utf8", "-m", __package__ + ".runner", "run-case",
                        "--plan", str(args.plan.resolve()), "--arm", row["arm"], "--case-id", row["case_id"],
                        "--env-file", str(args.env_file), "--paid-authorized"]
                    print("START", row["arm"], row["case_id"], flush=True)
                    processes.append((row, subprocess.Popen(command, cwd=ROOT)))
            finally:
                results = [(row, process.wait()) for row, process in processes]
            for row, code in results:
                append(Path(plan["output"]) / "schedule.jsonl", {**row, "process_exit_code": code})
            for row, code in results:
                if code not in (0, 1):
                    return code
                inherited.previous.inherited.hard_stop_check(arm_plan(plan, row["arm"]))
                verify_row(plan, row)
            # Negative semantic/model results retain their first attempt and do not stop later pairs.
        validate(args.plan)
        print("COMPLETE", len(plan["schedule"]), "first attempts", flush=True)
        return 0
    finally:
        os.close(fd)
        lock.unlink()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "run-all", "run-case"))
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--suite", choices=tuple(LIMITS), default="main19")
    parser.add_argument("--repeat-index", type=int, default=1)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--arm", choices=tuple(ARMS))
    parser.add_argument("--case-id")
    parser.add_argument("--env-file", type=Path, default=Path("D:/dev/MAOS/gmagent/.env"))
    parser.add_argument("--paid-authorized", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if args.command == "prepare":
        if not args.output:
            parser.error("prepare needs fresh output")
        print(prepare(args.plan, args.output, args.suite, args.repeat_index)["sha256"])
    elif args.command == "run-case":
        if not args.arm or not args.case_id:
            parser.error("run-case needs arm and case-id")
        raise SystemExit(asyncio.run(run_case(args)))
    else:
        raise SystemExit(run_all(args))


if __name__ == "__main__":
    main()
