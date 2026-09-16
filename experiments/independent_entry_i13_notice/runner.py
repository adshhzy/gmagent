"""Apply the registered single-string overlay within one isolated case process."""
import argparse
import asyncio
import os
from pathlib import Path
import sys
from unittest.mock import patch

from .profile import ARMS, ROOT, prepare, validate, checked, digest, read
from experiments.independent_entry_i13 import runner as inherited
from experiments.independent_entry_i12 import runner as receipts
from experiments.independent_entry_i11.common import SOURCE

_INSPECT = receipts.inspect_attempt
_VERIFY = inherited.verify_row


def inspect(plan, row):
    result = _INSPECT(plan, row)
    policy = read(Path(row["output"]) / "preflight.json")["common_configuration"]
    expected = digest(plan["running_prompt_overlays"][row["arm"]])
    if policy.get("GM_AGENT_EVAL_RUNNING_PROMPT_VARIANT") != row["arm"] or policy.get("GM_AGENT_EVAL_RUNNING_PROMPT_SHA256") != expected:
        raise ValueError("notice_actual_prompt_overlay_not_registered")
    return {**result, "running_prompt_sha256": expected}


def verify(plan, row):
    with patch.object(receipts, "inspect_attempt", inspect):
        return _VERIFY(plan, row)


async def run_case(args):
    plan = validate(args.plan)
    from gmagent.lifecycle_contract import prompt_v13
    if prompt_v13._PHASE_GUIDANCE != plan["old_all_phase_guidance"]:
        raise ValueError("unexpected_default_phase_guidance")
    sys.path.insert(0, str(SOURCE / "scripts"))
    import calibration_run
    original = calibration_run.configure
    override = plan["running_prompt_overlays"][args.arm]

    def configure(path, arm):
        policy = original(path, arm)
        policy.update(GM_AGENT_EVAL_RUNNING_PROMPT_VARIANT=args.arm,
            GM_AGENT_EVAL_RUNNING_PROMPT_SHA256=digest(override))
        os.environ.update(policy)
        return policy

    with patch.dict(prompt_v13._PHASE_GUIDANCE, {"running": override}), \
         patch.object(calibration_run, "configure", configure), \
         patch.object(inherited, "validate", validate), \
         patch.object(receipts, "inspect_attempt", inspect):
        return await inherited.run_case(args)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "run-all", "run-case"))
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
            parser.error("prepare requires --output")
        print(prepare(args.plan, args.output)["sha256"])
    elif args.command == "run-case":
        if not args.arm or not args.case_id:
            parser.error("run-case requires --arm and --case-id")
        raise SystemExit(asyncio.run(run_case(args)))
    else:
        with patch.object(inherited, "validate", validate), patch.object(inherited, "verify_row", verify), \
             patch.object(inherited, "__package__", __package__):
            raise SystemExit(inherited.run_all(args))


if __name__ == "__main__":
    main()
