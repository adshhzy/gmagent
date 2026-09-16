"""Complete the frozen I1 paired19 diagnostic; never retry a case or change runtime.

The user's 2026-09-16 instruction supersedes the old cross-case semantic stop.
Old plans/ledgers/results remain immutable. Only the remaining first attempts run.
"""
import argparse
import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

from . import paired
from narrow_entry_eval import append, digest, read, save, source_manifest
from .fixtures import file_hash

ROOT = paired.ROOT
OLD_PLAN = ROOT / "reports/INDEPENDENT_ENTRY_I1_PAIRED19_PLAN_20260916.json"
OUTPUT = ROOT / "evaluation_runs_independent_entry_i1_20260916/paired"
OLD_LEDGER = OUTPUT / "budget.json"
LEDGER = OUTPUT / "continuation_budget.json"


class DiagnosticCircuit(paired.focus.FocusBudgetCircuit):
    """Keep failed proposals failed; don't cancel independent later fixtures."""
    def stop(self, reason):
        if reason in {"runtime_or_model_failure_requires_review",
                      "ingest_exception_ProviderProtocolError"}:
            self.state.setdefault("review_events", []).append({
                "reason": reason, "output": str(self.output),
                "timestamp": datetime.now(timezone.utc).isoformat()})
            save(self.ledger, self.state)
        elif not self.state.get("stop_reason"):
            paired.focus.legacy.BudgetCircuit.stop(self, reason)


def checked(path):
    plan = read(path)
    if plan["sha256"] != digest({k: v for k, v in plan.items() if k != "sha256"}):
        raise ValueError("plan_hash_mismatch")
    return plan


def prepare(path):
    old, usage = checked(OLD_PLAN), read(OLD_LEDGER)
    current = source_manifest(ROOT)
    if current["sha256"] != old["runtime"]["sha256"] or current["status"]:
        raise ValueError("runtime_changed_no_continuation_allowed")
    for source, sha in old["source_hashes"].items():
        if file_hash(Path(source)) != sha:
            raise ValueError("original_harness_changed")
    paired.check_controls(Path(old["controls_result"]), Path(old["review"]))
    evidence, retained, schedule = {}, [], []
    for index, cid in enumerate(old["case_ids"], 1):
        for arm in old["arms"]:
            if index <= 3:
                directory = OUTPUT / arm / cid
                effects = [json.loads(line) for line in
                           (directory / "message_effects.jsonl").read_text("utf-8").splitlines()]
                frozen_case = read(directory / "input.json")["case"]
                if len(effects) != len(frozen_case["messages"]):
                    raise ValueError("prior_case_incomplete_no_silent_reuse")
                for source in directory.rglob("*"):
                    if source.is_file():
                        evidence[str(source)] = file_hash(source)
                retained.append({"arm": arm, "case_id": cid, "output": str(directory)})
            else:
                schedule.append({"arm": arm, "case_id": cid,
                                 "output": str(OUTPUT / arm / f"c{index:02d}")})
    for source in (OLD_PLAN, OLD_LEDGER):
        evidence[str(source)] = file_hash(source)
    harness = dict(old["source_hashes"])
    for source in (Path(__file__), ROOT / "tests/test_i1_continuation.py"):
        harness[str(source.resolve())] = file_hash(source)
    plan = {**old, "schema": "independent-entry-i1-completion19.1",
        "created_at": datetime.now(timezone.utc).isoformat(), "runtime": current,
        "source_hashes": harness, "parent_plan_sha256": old["sha256"],
        "original_runtime_commit": old["runtime"]["head"],
        "retained": retained, "retained_evidence_sha256": evidence, "schedule": schedule,
        "prior_usage": usage, "ledger": str(LEDGER),
        "maximum_posts": old["maximum_posts"] - usage["physical_requests"],
        "maximum_tokens": old["maximum_tokens"] - usage["charged_tokens"],
        "stop_policy": "User explicitly requests all19 both arms. Semantic/model-invalid/synthetic unsafe outcomes are retained and later independent fixtures continue, without bypassing runtime validation. ProviderProtocolError can end its fixture and later fixtures continue; report unprocessed messages. Actual transport/budget/source/environment errors still stop. No external IM/Agent/dispatcher. No same-case retry or runtime/prompt/gold changes.",
        "budget_scope": "New ledger has remaining original paired cap, not a reset. Add prior26 POST/181190 tokens to this ledger; controls24/38136 separate.",
        "comparison": old["comparison"] + " First3 paired cases reused, next16 collected later; disclose temporal/cache order confound.",
    }
    plan.pop("sha256", None)
    plan["sha256"] = digest(plan)
    save(path, plan, exclusive=True)
    return plan


def validate(path):
    plan = checked(path)
    if source_manifest(ROOT) != plan["runtime"] or plan["runtime"]["status"]:
        raise ValueError("frozen_runtime_manifest_changed")
    for source, sha in {**plan["source_hashes"], **plan["retained_evidence_sha256"]}.items():
        if file_hash(Path(source)) != sha:
            raise ValueError("frozen_evidence_or_harness_changed:" + source)
    bundle = paired.focus.validate_bundle(Path(plan["bundle"]))
    if bundle["sha256"] != plan["bundle_sha256"]:
        raise ValueError("bundle_changed")
    return plan


async def run_case(args):
    plan = validate(args.plan)
    matches = [row for row in plan["schedule"]
               if (row["arm"], row["case_id"]) == (args.arm, args.case_id)]
    if len(matches) != 1:
        raise ValueError("only_remaining_registered_first_attempts_allowed")
    args.output, args.ledger = Path(matches[0]["output"]), Path(plan["ledger"])
    with patch.object(paired, "validate_plan", lambda path: validate(path)), \
         patch.object(paired, "StrictCircuit", DiagnosticCircuit):
        return await paired.run_case(args)


def run_all(args):
    plan = validate(args.plan)
    if not args.paid_authorized:
        raise ValueError("paid_authorization_required")
    journal = OUTPUT / "continuation_schedule.jsonl"
    for index, row in enumerate(plan["schedule"], 1):
        directory = Path(row["output"])
        receipt = directory / "continuation_receipt.json"
        if directory.exists() and any(directory.iterdir()):
            if not receipt.exists() or read(receipt).get("plan_sha256") != plan["sha256"]:
                raise ValueError("incomplete_attempt_requires_review_no_automatic_retry")
            continue
        command = [sys.executable, "-B", "-X", "utf8", "-m", __package__ + ".continuation",
                   "run-case", "--plan", str(args.plan), "--arm", row["arm"],
                   "--case-id", row["case_id"], "--env-file", str(args.env_file), "--paid-authorized"]
        print(f"START {index}/32 {row['arm']} {row['case_id']}", flush=True)
        code = subprocess.call(command, cwd=ROOT)
        ledger = read(plan["ledger"]) if Path(plan["ledger"]).exists() else {}
        result = {**row, "plan_sha256": plan["sha256"], "exit_code": code,
                  "stop_reason": ledger.get("stop_reason"), "finished_at": datetime.now(timezone.utc).isoformat()}
        save(receipt, result, exclusive=True)
        append(journal, result)
        print("FINISH " + json.dumps(result, ensure_ascii=False), flush=True)
        # A failed model submission (exit1) stays in the denominator.
        if code not in (0, 1) or ledger.get("stop_reason") or not (directory / "paired_identity.json").exists():
            return code or 20
    print("COMPLETE: prior6 + remaining32 case-arm first attempts recorded", flush=True)
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "run-case", "run-all"))
    parser.add_argument("--plan", required=True, type=Path)
    parser.add_argument("--arm", choices=("LEGACY_PC1", "I1B_PC1"))
    parser.add_argument("--case-id")
    parser.add_argument("--env-file", type=Path, default=Path("D:/dev/MAOS/gmagent/.env"))
    parser.add_argument("--paid-authorized", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if args.command == "prepare":
        print(prepare(args.plan)["sha256"])
    elif args.command == "run-case":
        raise SystemExit(asyncio.run(run_case(args)))
    else:
        raise SystemExit(run_all(args))


if __name__ == "__main__":
    main()
