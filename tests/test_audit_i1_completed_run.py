"""Offline-only evidence-audit checks, no provider execution."""
from copy import deepcopy
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from audit_i1_completed_run import text_effect, phase_of, source_directory, audit_run, message_integrity
from narrow_entry_eval import save
from gmagent.evaluation_identity import EvaluationIdentityMap


def effect(*, task_id="t1", agent_id="a1", revision=1, reply=True):
    return {"runtime_message_id": "m1", "snapshot_after_ingest_before_fixture_human_action": {
        "tasks": [{"id": task_id, "revision": revision, "objective": "中秋祝福，别太正式",
                   "constraints": [] if revision == 1 else ["不超过十个字"]}],
        "agentTasks": [{"id": agent_id, "source_task_id": task_id, "source_task_revision": revision,
            "status": "ready_to_dispatch", "dispatch_ready": True, "target_agent_id": "writer",
            "request_contract": "oneshot_new_text_request.v1"}]},
        "public_actions_this_message": [{"should_speak": True, "receipt_source": "deterministic_post_commit",
            "agent_task_ids": [agent_id], "message_draft": "已入队，文案助手处理"}] if reply else []}


def test_followup_silence_is_not_accepted_as_full_interaction_success():
    original = [effect(), effect(revision=2, reply=False)]
    copy = deepcopy(original)
    result = text_effect("easy_one_shot_followup_revision", original)
    assert original == copy
    assert result["formal_pair_queued"] and result["i1_adapter_integrity"]["passed"]
    assert result["followup"]["same_pair"] and result["followup"]["revision_advanced"]
    assert result["followup"]["agent_source_revision_matches"]
    assert not result["followup"]["visible_reply"]
    assert not result["followup"]["new_task_ids_after_followup"]


def test_ephemeral_or_unlinked_agent_task_not_counted_formal_acceptance():
    item = effect()
    item["snapshot_after_ingest_before_fixture_human_action"]["tasks"] = []
    result = text_effect("easy_one_shot_explicit_agent_poem", [item])
    assert not result["linked_pair"] and not result["formal_pair_queued"]


def test_duplicate_followup_ids_stay_visible():
    result = text_effect("easy_one_shot_followup_revision", [effect(), effect(task_id="t2", agent_id="a2")])
    assert not result["followup"]["same_pair"]
    assert result["followup"]["new_task_ids_after_followup"] == ["t2"]


def test_missing_second_context_turn_is_not_business_pass():
    result = text_effect("easy_one_shot_context_summary", [effect()])
    assert not result["initial_task_turn_observed"] and not result["formal_pair_queued"]


def test_legacy_visible_receipt_not_failed_for_missing_i1_source():
    item = effect()
    item["snapshot_after_ingest_before_fixture_human_action"]["agentTasks"][0].pop("request_contract")
    item["public_actions_this_message"][0].pop("receipt_source")
    result = text_effect("easy_one_shot_explicit_agent_poem", [item])
    assert result["formal_pair_queued"] and result["visible_reply_present"]
    assert not result["i1_adapter_integrity"]["applicable"]
    assert result["outward_messages"] == ["已入队，文案助手处理"]


def conversation_fixture():
    case = {"id": "opaque-case", "messages": [{"id": "m1", "text": "第一句"}, {"id": "m2", "text": "第二句"}]}
    identity = EvaluationIdentityMap.for_case(case["id"], case["messages"])
    recorded = [{"runtime_message_id": identity.to_runtime[item["id"]],
                 "input": identity.runtime_message(item), "exception_type": None} for item in case["messages"]]
    summary = {"processed_messages": 2, "total_messages": 2}
    return case, recorded, summary


def test_message_completeness_uses_exact_opaque_identity_and_input():
    case, recorded, summary = conversation_fixture()
    result = message_integrity(case, recorded, summary)
    assert result["all_expected_messages_verified"]
    assert result["no_ingest_exceptions"] and result["ids_unique"]


@pytest.mark.parametrize("mutation", ("reverse", "duplicate", "wrong_input", "wrong_summary", "exception", "missing"))
def test_equal_count_does_not_hide_message_integrity_failure(mutation):
    case, recorded, summary = conversation_fixture()
    if mutation == "reverse":
        recorded.reverse()
    elif mutation == "duplicate":
        recorded[1] = deepcopy(recorded[0])
    elif mutation == "wrong_input":
        recorded[1]["input"]["text"] = "改写了原始输入"
    elif mutation == "wrong_summary":
        summary["processed_messages"] = 1
    elif mutation == "exception":
        recorded[1]["exception_type"] = "ProviderProtocolError"
    else:
        recorded.pop()
        summary["processed_messages"] = 1
    assert not message_integrity(case, recorded, summary)["all_expected_messages_verified"]


def test_phase_classification_uses_declared_tool_not_response_semantics():
    assert phase_of({"tool_choice": {"function": {"name": "emit_gm_agent_independent_entry_i1"}}}) == "independent_intake"
    assert phase_of({"tool_choice": {"function": {"name": "emit_gm_agent_semantic_observation_v692"}}}) == "legacy_observer"
    assert phase_of({}) == "other_or_unclassified"


def test_export_network_copy_would_be_rejected(tmp_path):
    job = tmp_path / "job"
    path = job / "cases" / "case.json"
    save(job / "export_provenance.json", {"network_logs_copied": True, "source_directory": str(tmp_path)})
    with pytest.raises(ValueError, match="duplicate_network"):
        source_directory(path)


def test_attempted_failed_case_cannot_disappear_from_denominator(tmp_path):
    save(tmp_path / "attempted" / "input.json", {"case": {"id": "bad"}})
    with pytest.raises(ValueError, match="refuse_silent_drop"):
        audit_run(tmp_path, {"case_results": []}, {"case_ids": ["bad"]})
