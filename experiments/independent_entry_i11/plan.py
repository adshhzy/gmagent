"""Freeze a fresh 19 x 2 first-attempt schedule, with unchanged golden contracts."""
from datetime import datetime, timezone
from pathlib import Path

from .common import (ARMS, BUNDLE, LAYERS, checked, focus, runtime_delta,
                     save, sealed, source_hashes, source_manifest, ROOT, validate_sources)


def check_short_paths(schedule):
    for row in schedule:
        # Actual job id has 16 timestamp chars + '_' + 8 random chars.
        longest = Path(row["output"]) / ("X" * 25) / "cases" / (
            row["case_id"] + "__r1.json." + "f" * 32 + ".tmp")
        if len(str(longest.resolve())) >= 250:
            raise ValueError("short_output_root_required_windows_atomic_export:" + str(longest))


def prepare(path, output):
    bundle = focus.validate_bundle(BUNDLE)
    if len(bundle["case_ids"]) != 19:
        raise ValueError("exact_frozen19_required")
    output = Path(output).resolve()
    if output.exists() and any(output.iterdir()):
        raise ValueError("fresh_output_root_required")
    runtime = source_manifest(ROOT)
    if runtime["status"]:
        raise ValueError("commit_runtime_before_registration")
    schedule = []
    for index, cid in enumerate(bundle["case_ids"], 1):
        # Alternate order without extra replicates or best-run selection.
        arms = list(ARMS) if index % 2 else list(reversed(ARMS))
        schedule.extend({"arm": arm, "case_id": cid,
                         "output": str(output / arm / f"c{index:02d}")} for arm in arms)
    check_short_paths(schedule)
    plan = sealed({"schema": "independent-entry-i11-paired19.1",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "runtime": runtime, "runtime_delta": runtime_delta(), "source_hashes": source_hashes(),
        "bundle": str(BUNDLE), "bundle_sha256": bundle["sha256"], "case_ids": bundle["case_ids"],
        "arms": ARMS, "repeats": 1, "maximum_posts": 450, "maximum_tokens": 3500000,
        "output": str(output), "ledger": str(output / "budget.json"), "schedule": schedule,
        "layers": {alias: bundle["calibration"]["layers"][key] for alias, key in LAYERS.items()},
        "configuration": {"provider": "official_deepseek", "model": "deepseek-v4-flash",
            "thinking": "disabled", "temperature": 0, "pc1": True, "legacy_n1_hooks": False},
        "comparison": "Both arms include current I1.1 authorization/execution safety repairs. OFF is not the frozen previous LEGACY_PC1. Compare prior I1 and historical best as separate saved-output descriptive same-case intersections.",
        "state_policy": "Unmodified continuous-state BatchEvaluationManager, actual previous turn state, immutable fixtures/contracts/clocks. No external Agent, IM, dispatcher or production DB.",
        "completion_policy": "Complete every independent first attempt even if model-invalid, unsafe synthetic proposal or negative score. StructuredOutputError/ProviderProtocolError ends only its fixture; retain failed artifact and count unprocessed messages. No same-case rerun. Source drift, provider HTTP, network, budget, isolation or unclassified infrastructure error stops globally.",
        "receipt_policy": "Resume only verified archived first attempts: matching case/arm/plan, input/clock/contract, immutable evidence, actual ordered unique message IDs and terminal case artifact. Failed prefix is retained as incomplete conversation, never successful or omitted.",
        "business_receipt_policy": "Visible queued acknowledgement is inspected for both arms. Fixed I1 deterministic receipt is adapter-integrity only, not a universal business accuracy requirement.",
        "order_caveat": "Alternating case-arm order reduces simple order bias but does not eliminate time/cache confounding; no statistical equivalence claim from one repeat."})
    save(path, plan, exclusive=True)
    return plan


def validate(path):
    plan = checked(path)
    validate_sources(plan)
    if plan["arms"] != ARMS or (plan["maximum_posts"], plan["maximum_tokens"]) != (450, 3500000):
        raise ValueError("registered_configuration_changed")
    bundle = focus.validate_bundle(Path(plan["bundle"]))
    if bundle["sha256"] != plan["bundle_sha256"] or bundle["case_ids"] != plan["case_ids"]:
        raise ValueError("frozen19_changed")
    expected = {(arm, cid) for arm in ARMS for cid in bundle["case_ids"]}
    rows = [(item["arm"], item["case_id"]) for item in plan["schedule"]]
    if len(rows) != 38 or set(rows) != expected:
        raise ValueError("schedule_must_contain_exact38_unique_attempts")
    check_short_paths(plan["schedule"])
    return plan
