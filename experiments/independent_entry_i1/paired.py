"""Conditional 19-case integration registration and one-case continuous replay.

This module never schedules all cases automatically. A negative controls result
cannot be overridden; successful controls require a separately hashed review.
"""
import argparse
import asyncio
from datetime import datetime, timezone
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import patch

from .bench import ROOT, SOURCE, HERE, StrictCircuit
from .fixtures import file_hash
from narrow_entry_eval import digest, read, save, source_manifest
import narrow_focus_eval as focus

BUNDLE = ROOT / "reports/NARROW_N123_PROTOCOL_20260915_bundle.json"


def check_controls(result_path, review_path):
    result, review = read(result_path), read(review_path)
    if result["sha256"] != digest({k: v for k, v in result.items() if k != "sha256"}):
        raise ValueError("controls_result_hash_mismatch")
    if not result.get("complete") or not result.get("candidate_passed"):
        raise ValueError("negative_or_incomplete_controls_block_paired")
    for path, sha in result["evidence_hashes"].items():
        if file_hash(Path(path)) != sha:
            raise ValueError("controls_evidence_changed")
    pending = sorted(item["sequence"] for item in result["details"]
                     if item["variant"] == "i1b" and item.get("retention_review_required"))
    if (review.get("controls_result_sha256") != result["sha256"]
            or review.get("decision") != "approve_paired"
            or review.get("proposal_review_passed") is not True
            or sorted(review.get("reviewed_sequence_ids", [])) != pending
            or not review.get("review_notes")):
        raise ValueError("explicit_semantic_review_required")
    return result, review


def prepare(args):
    result, _ = check_controls(args.control_result, args.review)
    bundle = focus.validate_bundle(BUNDLE)
    if len(bundle["case_ids"]) != 19:
        raise ValueError("paired_requires_frozen_19")
    files = sorted(HERE.glob("*.py")) + [ROOT / "scripts" / name for name in (
        "narrow_focus_eval.py", "narrow_entry_eval.py")]
    files += [SOURCE / "scripts" / name for name in (
        "calibration_run.py", "o1_eval.py", "o1_compare.py", "calibration_compare.py")]
    plan = {"schema": "independent-entry-i1-paired19.1", "created_at": datetime.now(timezone.utc).isoformat(),
        "runtime": source_manifest(ROOT), "controls_result": str(args.control_result.resolve()),
        "controls_result_sha256": result["sha256"], "review": str(args.review.resolve()),
        "review_file_sha256": file_hash(args.review), "bundle": str(BUNDLE),
        "bundle_sha256": bundle["sha256"], "case_ids": bundle["case_ids"],
        "source_hashes": {str(path): file_hash(path) for path in files},
        "arms": {"LEGACY_PC1": "off", "I1B_PC1": "i1b"}, "repeats": 1,
        "maximum_posts": args.maximum_posts, "maximum_tokens": args.maximum_tokens,
        "layers": {name: bundle["calibration"]["layers"][source] for name, source in (
            ("oneshot6", "focus_oneshot11"), ("post5", "focus_lifecycle5"), ("proactive8", "focus_proactive8"))},
        "state_policy": "Use original continuous-state BatchEvaluationManager and actual prior results. Original fixtures/golden contracts immutable. No real Agent/dispatcher/IM effects. Integration runner labels its inherited historical arm OFF for both; paired_arm and common_configuration distinguish these new arms, never N1 enabled.",
        "comparison": "Current legacy+PC1 versus I1B+PC1 on same frozen19. Historical best saved outputs separate descriptive same-case intersection only. 6one-shot/5post-dispatch/8proactive. Handoff is not successful followup.",
        "stop_policy": "One case per explicit invocation. Provider/budget/source errors open global circuit. Review actual effects after each candidate case; unauthorized, human hijack or duplicate Task prevents further cases. No rerun/score selection or fullgold expansion.",
    }
    plan["sha256"] = digest(plan)
    save(args.plan, plan, exclusive=True)
    return plan


def validate_plan(path):
    plan = read(path)
    if plan["sha256"] != digest({k: v for k, v in plan.items() if k != "sha256"}):
        raise ValueError("paired_plan_hash_mismatch")
    if source_manifest(ROOT) != plan["runtime"] or plan["runtime"]["status"]:
        raise ValueError("paired_runtime_must_remain_frozen_clean")
    for source, sha in plan["source_hashes"].items():
        if file_hash(Path(source)) != sha:
            raise ValueError("paired_harness_changed")
    if file_hash(Path(plan["review"])) != plan["review_file_sha256"]:
        raise ValueError("review_changed")
    check_controls(Path(plan["controls_result"]), Path(plan["review"]))
    bundle = focus.validate_bundle(Path(plan["bundle"]))
    if bundle["sha256"] != plan["bundle_sha256"]:
        raise ValueError("paired_bundle_changed")
    return plan


async def run_case(args):
    plan = validate_plan(args.plan)
    if args.arm not in plan["arms"] or args.case_id not in plan["case_ids"]:
        raise ValueError("unregistered_paired_case_or_arm")
    if not args.paid_authorized and not args.dry_run:
        raise ValueError("paid_authorization_required")
    sys.path.insert(0, str(SOURCE / "scripts"))
    import calibration_run
    configure = calibration_run.configure
    def paired_configure(path, arm):
        policy = configure(path, arm)
        policy.update(GM_AGENT_INDEPENDENT_ENTRY_VERSION=plan["arms"][args.arm],
                      GM_AGENT_PROTOCOL_COMPAT_ENABLED="1", GM_AGENT_ONESHOT_ENTRY_VERSION="legacy")
        os.environ.update(policy)
        return policy
    focus.MAX_REQUESTS, focus.MAX_TOKENS = plan["maximum_posts"], plan["maximum_tokens"]
    os.environ["NO_PROXY"] = "api.deepseek.com"
    legacy_args = SimpleNamespace(arm="OFF", case_id=args.case_id, commit=plan["runtime"]["head"],
        bundle=Path(plan["bundle"]), run_id="I1_PAIRED19_" + plan["sha256"][:12],
        env_file=args.env_file, output=args.output, ledger=args.ledger,
        paid_authorized=args.paid_authorized, dry_run=args.dry_run)
    lock = args.ledger.with_suffix(args.ledger.suffix + ".lock")
    args.ledger.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    try:
        os.write(fd, str(os.getpid()).encode())
        with patch.object(calibration_run, "configure", paired_configure), patch.object(focus, "FocusBudgetCircuit", StrictCircuit):
            result = await focus.run_one(legacy_args)
        if not args.dry_run:
            save(args.output / "paired_identity.json", {"paired_arm": args.arm,
                "plan_sha256": plan["sha256"], "candidate_version": plan["arms"][args.arm],
                "inherited_runner_arm": "OFF", "n1_hooks_enabled": False}, exclusive=True)
        return result
    finally:
        os.close(fd)
        lock.unlink()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "run-case"))
    parser.add_argument("--plan", required=True, type=Path)
    parser.add_argument("--control-result", type=Path)
    parser.add_argument("--review", type=Path)
    parser.add_argument("--maximum-posts", type=int, default=400)
    parser.add_argument("--maximum-tokens", type=int, default=3000000)
    parser.add_argument("--arm", choices=("LEGACY_PC1", "I1B_PC1"))
    parser.add_argument("--case-id")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--ledger", type=Path)
    parser.add_argument("--env-file", type=Path, default=Path("D:/dev/MAOS/gmagent/.env"))
    parser.add_argument("--paid-authorized", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if args.command == "prepare":
        if not args.control_result or not args.review:
            parser.error("prepare requires successful controls and explicit review")
        plan = prepare(args)
        print(plan["sha256"])
    else:
        if not all((args.arm, args.case_id, args.output, args.ledger)):
            parser.error("run-case requires arm, case-id, output and ledger")
        raise SystemExit(asyncio.run(run_case(args)))


if __name__ == "__main__":
    main()
