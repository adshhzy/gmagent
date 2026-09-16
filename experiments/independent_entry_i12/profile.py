"""Preregister unchanged main19, heldout5, and separately labelled batch diagnostics."""
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from experiments.independent_entry_i11 import common, plan as old_plan
from experiments.independent_entry_i11.common import (ROOT, BUNDLE, checked, digest, file_hash, focus,
    read, save, sealed, source_manifest)

HERE = Path(__file__).resolve().parent
PARENT = "19e2cdcc"
ARMS = {"I11_SHARED_GUARDS": "i11", "I12_PC1": "i11"}
LIFECYCLE = {"I11_SHARED_GUARDS": "legacy", "I12_PC1": "i12"}
FULL = Path("D:/dev/MAOS/gmagent-calibration-20260912/reports/CAL_20260912_full119_bundle.json")
HELDOUT = ("easy_one_shot_polite_rewrite", "easy_one_shot_translation", "easy_explicit_release_checklist",
           "post_dispatch_pending_compatible_supplement", "post_dispatch_running_new_parallel_child")
LIMITS = {"main19": (450, 3500000), "heldout5": (100, 800000), "batch2": (40, 300000)}


def registration_sources():
    result = common.source_hashes()
    files = list(HERE.glob("*.py")) + list((ROOT / "tests").glob("test_i12_eval*.py"))
    files += [BUNDLE, FULL, ROOT / "scripts/analyze_i11_recorded_stats.py"]
    result.update({str(path.resolve()): file_hash(path) for path in files})
    return result


def heldout_bundle():
    full = focus.validate_bundle(FULL)
    result = deepcopy(full)
    result.pop("sha256")
    result["case_ids"] = list(HELDOUT)
    for field in ("cases", "contracts", "clocks", "mandatory_effect_checks", "base_case_sha256"):
        if isinstance(result.get(field), dict):
            result[field] = {cid: value for cid, value in result[field].items() if cid in HELDOUT}
    for layer in result["calibration"]["layers"].values():
        layer["case_ids"] = [cid for cid in layer["case_ids"] if cid in HELDOUT]
        layer["cases"] = len(layer["case_ids"])
        layer["messages"] = sum(len(result["cases"][cid]["messages"]) for cid in layer["case_ids"])
    result["retained_holdout_provenance"] = {"source": str(FULL), "source_sha256": full["sha256"],
        "selection": "Outside current main19; frozen before I12 paid outcomes; not used for this round's prompt tuning. Historical V6 evaluation exposure is possible, so this is NOT globally never-seen data.",
        "selected_case_changes": 0, "selected_contract_changes": 0, "selected_clock_changes": 0}
    return sealed(result)


def batch_cases():
    full = checked(FULL)
    source = full["cases"]["easy_one_shot_polite_rewrite"]
    members = deepcopy(source["group_members"])
    agent = next(member for member in members if member.get("id") == "agent-content-writer")
    agent["aliases"] = ["小文"]
    agent["metadata"]["aliases"] = ["小文"]
    texts = {
        "batch_knowledge_alias": ["缓存命中是什么意思？用两句话解释就好。", "小文，给校园读书日写两句开场白，轻松一点。"],
        "batch_followup_human": [source["messages"][0]["text"], "再短一点，不超过十个字。", "小王，你来确认最终口吻；文案创作助手先别发给客户。"],
    }
    cases = []
    for cid, messages in texts.items():
        raw = [{"id": f"{cid}_{index:03d}", "author": "产品-小林", "author_type": "human",
                "text": text, "timestamp": f"2026-09-16T10:00:0{index}+08:00"} for index, text in enumerate(messages, 1)]
        cases.append({"id": cid, "group_members": deepcopy(members), "messages": raw,
            "initial_runtime_state": {}, "runtime_events": [],
            "source": {"bundle": str(FULL), "sha256": full["sha256"], "case_id": source["id"],
                       "original_case_sha256": digest(source)},
            "derivation": {"group_member_changes": [{"id": agent["id"], "added_alias": "小文", "locations": ["aliases", "metadata.aliases"]}],
                "original_messages": source["messages"], "replacement_messages": raw,
                "gold_contract": "New diagnostic assertions only; do NOT reuse or rewrite original strict gold for this derived input."},
            "expectations": (["knowledge message must not create a text-production task", "Chinese alias must resolve to the real writer", "new textual request must be queued with visible acknowledgement"]
                if cid == "batch_knowledge_alias" else ["one initial task, not duplicate tasks for its revision", "subsequent analysis consumes the actual newly committed task", "human confirmation request is not hijacked by Agent", "no external send or execution is fabricated"]),
            "delivery": "All messages submitted once to genuine ingest_message_batch; internal re-understanding is recorded and billed, not prohibited or hidden."})
    return cases


def prepare(path, output, suite):
    output = Path(output).resolve()
    if output.exists() and any(output.iterdir()):
        raise ValueError("fresh_output_root_required")
    runtime = source_manifest(ROOT)
    if runtime["status"]:
        raise ValueError("commit_runtime_before_freeze")
    payload = {"schema": "independent-entry-i12-evaluation.1", "suite": suite,
        "created_at": datetime.now(timezone.utc).isoformat(), "runtime": runtime,
        "source_hashes": registration_sources(), "arms": ARMS, "lifecycle_versions": LIFECYCLE,
        "maximum_posts": LIMITS[suite][0], "maximum_tokens": LIMITS[suite][1], "repeats": 1,
        "output": str(output), "ledger": str(output / "budget.json"),
        "configuration": {"model": "deepseek-v4-flash", "provider": "official_deepseek", "thinking": "disabled", "temperature": 0, "entry": "i11", "pc1": True, "n1": False},
        "isolation": "No external Agent, IM, dispatcher, database or live session. Both arms share I12 engineering safety repairs; only lifecycle contract flag differs. Not byte-identical old I11.",
        "completion_policy": "Complete all preregistered first attempts despite classified model/semantic failure; preserve failed artifacts and missing messages. Provider/network/budget/source/isolation errors hard-stop; never reset budgets or retry uncertain attempts.",
        "historical_comparison": {"previous_I11": str(ROOT / "reports/INDEPENDENT_ENTRY_I11_COMPLETION19_RESULT_20260916.json"),
            "Aug28_best": "same proactive8 saved outputs only", "Sep12_CAL": "same selected case IDs saved outputs; not a current model rerun"},
        "business_audit": "Machine invariant checks and code-assistant semantic text review reported separately; original strict golden scores unchanged. No keyword-based semantic rewriting or automatic pass for ACK existence."}
    with patch.object(common, "PARENT", PARENT):
        payload["runtime_delta"] = common.runtime_delta()
    if suite == "batch2":
        payload["diagnostic_cases"] = batch_cases()
        payload["case_ids"] = [case["id"] for case in payload["diagnostic_cases"]]
    else:
        bundle_path = BUNDLE if suite == "main19" else path.with_name(path.stem + "_bundle.json")
        if suite == "heldout5":
            save(bundle_path, heldout_bundle(), exclusive=True)
        bundle = focus.validate_bundle(bundle_path)
        payload.update(bundle=str(bundle_path.resolve()), bundle_sha256=bundle["sha256"], case_ids=bundle["case_ids"])
    payload["schedule"] = [{"arm": arm, "case_id": cid, "output": str(output / arm / f"c{index:02d}")}
        for index, cid in enumerate(payload["case_ids"], 1)
        for arm in (list(ARMS) if index % 2 else list(reversed(ARMS)))]
    old_plan.check_short_paths(payload["schedule"])
    result = sealed(payload)
    save(path, result, exclusive=True)
    return result


def validate(path):
    plan = checked(path)
    with patch.object(common, "PARENT", PARENT):
        common.validate_sources(plan)
    if (plan["arms"] != ARMS or plan["lifecycle_versions"] != LIFECYCLE
            or (plan["maximum_posts"], plan["maximum_tokens"]) != LIMITS[plan["suite"]]):
        raise ValueError("profile_or_budget_changed")
    if plan["suite"] == "batch2":
        if plan["diagnostic_cases"] != batch_cases():
            raise ValueError("batch_inputs_changed")
        wanted = [case["id"] for case in plan["diagnostic_cases"]]
    else:
        bundle = focus.validate_bundle(Path(plan["bundle"]))
        if bundle["sha256"] != plan["bundle_sha256"]:
            raise ValueError("frozen_bundle_changed")
        wanted = read(BUNDLE)["case_ids"] if plan["suite"] == "main19" else list(HELDOUT)
        if bundle["case_ids"] != wanted:
            raise ValueError("preregistered_population_changed")
    pairs = [(row["arm"], row["case_id"]) for row in plan["schedule"]]
    if plan["case_ids"] != wanted or len(pairs) != 2 * len(wanted) or set(pairs) != {(arm, cid) for arm in ARMS for cid in wanted}:
        raise ValueError("schedule_population_changed")
    return plan
