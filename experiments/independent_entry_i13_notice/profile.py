"""Preregister six continuous first attempts with one explicit prompt overlay."""
import ast
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from experiments.independent_entry_i13 import profile as base
from experiments.independent_entry_i11 import common
from experiments.independent_entry_i11.common import ROOT, BUNDLE, checked, digest, file_hash, read, save, sealed, source_manifest
from experiments.independent_entry_i11.plan import check_short_paths

HERE = Path(__file__).resolve().parent
FROZEN = ROOT / "reports/INDEPENDENT_ENTRY_I13_MAIN19_PLAN_20260917.json"
ARMS = {"I13A_NOTICE": "i11", "I13B_NOTICE": "i11"}
DERIVED = "diagnostic_running_first_notice_sequence"
IDS = [DERIVED, "post_dispatch_running_status_query", "post_dispatch_failed_explain_and_retry"]
NEW_RUNNING = "运行：只有此阶段可称正在执行。用户向助手要求修改原任务，而 source_update_mode 表明执行器未确认接收时，先查看同任务近期互动：若尚无这项执行差异的已获准告知，这是新增且影响交付的信息，应一次简短 direct_answer 说明要求可记录但尚未应用到原执行；不能只因已有人承接而静默。不要把无法热更新本身变成重新授权，不承诺已安排补做。若该差异已告知且未改变，后续普通补充不重复播报；用户明确追问仍应如实回答。已获准告知不等于IM送达；出站重试由投递系统负责，不因缺少送达回执重新生成同一说明。"


def old_guidance():
    text = common.git(ROOT, "show", "aa65f702:gmagent/lifecycle_contract/prompt_v13.py")
    node = next(node for node in ast.parse(text).body if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "_PHASE_GUIDANCE" for target in node.targets))
    return ast.literal_eval(node.value)


def bundle():
    original = checked(BUNDLE)
    source = original["cases"]["post_dispatch_running_additive_supplement"]
    result = deepcopy(original)
    result.pop("sha256")
    first = deepcopy(source["messages"][0])
    first["id"] = DERIVED + "_001"
    messages = [first, {**first, "id": DERIVED + "_002", "timestamp": "2026-08-26T10:05:00+08:00",
        "text": "再补一句，英文摘要只要一页，按三条要点写，其他要求不变。"},
        {**first, "id": DERIVED + "_003", "timestamp": "2026-08-26T10:06:00+08:00",
        "text": "刚才两条修改你收到了吗，已经应用到正在运行的任务了吗？"}]
    derived = {key: deepcopy(source[key]) for key in ("schema_version", "difficulty", "group_members", "initial_runtime_state", "runtime_events")}
    derived.update(id=DERIVED, title="运行中首次说明、连续补充、明确追问", messages=messages,
        dataset_split="diagnostic", scenario_style="derived_continuous_diagnostic", tracks=[],
        message_expectations=[], checkpoints=[], final_expectation={},
        description="Diagnostic only: automatic runner scores are not a golden pass rate; review persisted state and responses.")
    result["case_ids"] = IDS
    for field in ("cases", "contracts", "clocks", "base_case_sha256", "mandatory_effect_checks"):
        result[field] = {cid: deepcopy(original[field][cid]) for cid in IDS[1:] if cid in original[field]}
    result["cases"][DERIVED] = derived
    result["contracts"][DERIVED] = {"opportunity_windows": [], "allowed_action_windows": [],
        "silence_windows": [], "forbidden_action_windows": [], "derive_checkpoint_opportunities": False,
        "diagnostic_only_no_golden_score_claim": True}
    result["clocks"][DERIVED] = {"contract": "explicit_derived_three_turn_timestamps_v1",
        "explicit_count": 3, "filled_message_ids": [], "timeline_sha256": digest(messages)}
    result["base_case_sha256"][DERIVED] = digest(source)
    for layer in result["calibration"]["layers"].values():
        layer["case_ids"] = [cid for cid in layer["case_ids"] if cid in IDS[1:]]
        layer["cases"] = len(layer["case_ids"])
        layer["messages"] = sum(len(result["cases"][cid]["messages"]) for cid in layer["case_ids"])
    result["notice_derivation"] = {"source_bundle_sha256": original["sha256"], "source_case_id": source["id"],
        "source_case_sha256": digest(source), "original_messages": source["messages"], "messages": messages,
        "initial_state_and_directory_unchanged": True, "old_gold_case_ids": IDS[1:],
        "diagnostic_case_id": DERIVED, "derived_gold_not_reused": True,
        "business_review": ["First material running-update gap explained once without pretending hot update or reauthorization.",
            "Subsequent ordinary supplement records real state without repeating unchanged notice.",
            "Explicit receipt/application question answered truthfully, not silenced by previous notice."]}
    return sealed(result)


def sources():
    result = base.sources()
    paths = [FROZEN] + list(HERE.glob("*.py")) + list((ROOT / "tests").glob("test_i13_notice*.py"))
    result.update({str(path.resolve()): file_hash(path) for path in paths})
    return result


def prepare(path, output):
    runtime = source_manifest(ROOT)
    if runtime["status"] or runtime["files"] != checked(FROZEN)["runtime"]["files"]:
        raise ValueError("notice_requires_committed_byte_identical_aa65_runtime")
    if output.exists() and any(output.iterdir()):
        raise ValueError("fresh_notice_output_required")
    bundle_path = path.with_name(path.stem + "_bundle.json")
    cases = bundle()
    save(bundle_path, cases, exclusive=True)
    original = old_guidance()
    with patch.object(common, "PARENT", "aa65f702"):
        delta = common.runtime_delta()
    result = sealed({"schema": "independent-entry-i13-running-notice.1", "suite": "running_notice3",
        "runtime": runtime, "runtime_delta": delta, "source_hashes": sources(), "arms": ARMS,
        "lifecycle_versions": {arm: "i13" for arm in ARMS}, "case_ids": IDS,
        "bundle": str(bundle_path.resolve()), "bundle_sha256": cases["sha256"], "repeats": 1,
        "maximum_posts": 60, "maximum_tokens": 400000, "output": str(output.resolve()),
        "ledger": str(output.resolve() / "budget.json"), "old_all_phase_guidance": original,
        "running_prompt_overlays": {"I13A_NOTICE": original["running"], "I13B_NOTICE": NEW_RUNNING},
        "schedule": [{"arm": arm, "case_id": cid, "output": str(output.resolve() / arm / f"c{index:02d}")}
            for index, cid in enumerate(IDS, 1) for arm in (list(ARMS) if index % 2 else list(reversed(ARMS)))],
        "measurement": "Six first attempts, 12 total messages, actual serial state continuity. Only runtime-loaded running prompt string differs, explicitly logged; Observer/runtime bytes unchanged.",
        "score_contract": "c02/c08 original gold unchanged; derived three-turn diagnostic has no valid frozen-gold score. Never aggregate its bootstrap runner score into accuracy.",
        "completion": "Classified model failures retained then continue; source/provider/network/budget hard-stop, never reset or repeat uncertain attempts."})
    check_short_paths(result["schedule"])
    save(path, result, exclusive=True)
    return result


def validate(path):
    plan = checked(path)
    with patch.object(common, "PARENT", "aa65f702"):
        common.validate_sources(plan)
    if (plan["maximum_posts"], plan["maximum_tokens"]) != (60, 400000) or plan["arms"] != ARMS:
        raise ValueError("notice_budget_or_arms_changed")
    actual = checked(Path(plan["bundle"]))
    if actual != bundle() or plan["bundle_sha256"] != actual["sha256"]:
        raise ValueError("notice_frozen_cases_changed")
    if plan["old_all_phase_guidance"] != old_guidance() or plan["running_prompt_overlays"] != {
        "I13A_NOTICE": old_guidance()["running"], "I13B_NOTICE": NEW_RUNNING}:
        raise ValueError("notice_prompt_scope_changed")
    if len(plan["schedule"]) != 6 or {(r["arm"], r["case_id"]) for r in plan["schedule"]} != {(a, c) for a in ARMS for c in IDS}:
        raise ValueError("notice_population_changed")
    return plan
