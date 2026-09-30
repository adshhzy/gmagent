"""Business-version UI data never invents history or leaks unavailable text."""
from copy import deepcopy
import json

import pytest

from gmagent.business_state import BusinessStateObservation, merge_business_observation
from gmagent.visualization.business_state_readmodel import normalize_business_state


def fact(value, mid):
    return {"value": value, "evidence_message_ids": [mid]}


def change(field, operation, mid, target_id=None):
    return {"field": field, "target_id": target_id, "operation": operation,
            "reason": "群成员明确更新了记录", "evidence_message_ids": [mid]}


def apply(state, payload, number):
    commit = {"command_id": f"cmd-{number}", "source_message_id": f"m{number}",
              "observed_at": f"2026-09-10T10:{number:02d}:00+08:00", "revision": number,
              "actor": {"id": "alice", "name": "小林"}}
    merged, error = merge_business_observation(state, BusinessStateObservation.model_validate(payload), commit)
    assert error is None, error
    return merged


def messages(count=5):
    return {f"m{number}": {"id": f"m{number}", "text": f"已记录第{number}次进展",
                           "timestamp": f"2026-09-10T10:{number:02d}:00+08:00", "author": {"name": "小林"}}
            for number in range(1, count + 1)}


def project(state, evidence=None, **record):
    return normalize_business_state({"business_state": state, **record}, messages() if evidence is None else evidence)[0]


def test_current_and_history_follow_correct_replace_complete_without_mutating_input():
    state = apply(None, {"summary": fact("预算12000元", "m1"), "next_step": fact("明天联系旧供应商", "m1")}, 1)
    state = apply(state, {"summary": fact("预算9000元", "m2"), "changes": [change("summary", "correct", "m2")]}, 2)
    state = apply(state, {"next_step": fact("今天联系新供应商", "m3"), "changes": [change("next_step", "replace", "m3")]}, 3)
    state = apply(state, {"changes": [change("next_step", "complete", "m4")]}, 4)
    original = deepcopy(state)
    result = project(state)
    assert result["currentSummary"]["text"] == "预算9000元"
    assert result["nextStep"] is None
    assert result["factLifecycle"]["nextStep"]["lifecycleStatus"] == "completed"
    assert result["factLifecycle"]["nextStep"]["text"] == "今天联系新供应商"
    versions = result["history"]["versions"]
    assert [version["revision"] for version in versions] == [1, 2, 3, 4]
    assert [version["changes"][0]["operation"] for version in versions] == ["record", "correct", "replace", "complete"]
    assert versions[1]["changes"][0]["before"]["text"] == "预算12000元"
    assert versions[1]["changes"][0]["after"]["text"] == "预算9000元"
    assert versions[0]["state"]["currentSummary"]["text"] == "预算12000元"
    assert versions[2]["state"]["nextStep"]["text"] == "今天联系新供应商"
    assert versions[3]["state"]["nextStep"] is None
    assert all(version["material"] and version["evidenceAvailable"] for version in versions)
    assert all(version["actor"]["name"] == "小林" for version in versions)
    assert state == original


@pytest.mark.parametrize("operation,expected", [("withdraw", "withdrawn"), ("cancel", "cancelled"), ("complete", "completed")])
def test_next_step_terminal_record_cannot_launder_old_value_with_new_command_evidence(operation, expected):
    state = apply(None, {"next_step": fact("不应泄露的旧安排", "m1")}, 1)
    state = apply(state, {"changes": [change("next_step", operation, "m2")]}, 2)
    evidence = messages()
    evidence["m1"].update(text="不应泄露的原文", status="active", metadata={"lifecycleStatus": "withdrawn"})
    result = project(state, evidence)
    assert result["nextStep"] is None
    lifecycle = result["factLifecycle"]["nextStep"]
    assert lifecycle["lifecycleStatus"] == expected
    assert lifecycle["lifecycleEvidenceAvailable"] is True
    assert lifecycle["evidenceAvailable"] is False
    assert lifecycle["text"] == ""
    latest = result["history"]["versions"][-1]
    assert latest["material"] is True
    assert latest["evidenceAvailable"] is True
    assert latest["changes"][0]["before"]["text"] == ""
    assert latest["changes"][0]["after"]["text"] == ""
    assert "不应泄露" not in json.dumps(result, ensure_ascii=False)
    assert all(item["id"] != "m1" for version in result["history"]["versions"] for item in version["evidence"])


def test_summary_and_progress_withdrawal_do_not_remain_current():
    state = apply(None, {"summary": fact("周四到货", "m1"), "progress": fact("in_progress", "m1")}, 1)
    state = apply(state, {"changes": [change("summary", "withdraw", "m2"), change("progress", "withdraw", "m2")]}, 2)
    result = project(state)
    assert result["currentSummary"] is None
    assert result["progress"] is None
    assert result["factLifecycle"]["summary"]["text"] == ""
    assert result["factLifecycle"]["progress"]["value"] == ""
    assert result["factLifecycle"]["progress"]["lifecycleEvidenceAvailable"] is True


@pytest.mark.parametrize("operation", ["withdraw", "cancel"])
def test_gate_lifecycle_never_revives_removed_condition(operation):
    gate = {"id": "uat", "status": "active", "scope": "stage", "stage": "上线",
            "reason": fact("旧原因不要泄露", "m1"), "release_condition": fact("等待复验", "m1"),
            "waiting_for": fact("测试组", "m1"), "evidence_message_ids": ["m1"]}
    state = apply(None, {"gates": [gate]}, 1)
    state = apply(state, {"changes": [change("gate", operation, "m2", "uat")]}, 2)
    evidence = messages()
    del evidence["m1"]
    result = project(state, evidence)
    latest = result["gates"][0]
    assert latest["status"] in {"withdrawn", "cancelled"}
    assert latest["lifecycleEvidenceAvailable"] is True
    assert latest["evidenceAvailable"] is False
    assert "旧原因不要泄露" not in json.dumps(result, ensure_ascii=False)


def test_each_version_only_sees_its_message_prefix_and_no_current_task_fallback():
    state = apply(None, {"summary": fact("早期筹备中", "m1")}, 1)
    state = apply(state, {"summary": fact("后续验收通过", "m3"), "next_step": fact("下午上线", "m3")}, 3)
    evidence = messages()
    evidence["m5"]["text"] = "未来秘密"
    result = project(state, evidence, owner="未来负责人", objective="未来目标", status="completed")
    first = result["history"]["versions"][0]
    assert first["state"]["currentSummary"]["text"] == "早期筹备中"
    assert first["state"]["nextStep"] is None
    assert first["state"]["progress"] is None
    assert [item["id"] for item in first["evidence"]] == ["m1"]
    assert not any(word in json.dumps(first, ensure_ascii=False) for word in ("未来", "后续验收通过", "下午上线"))
    assert "owner" not in first["state"] and "objective" not in first["state"]


@pytest.mark.parametrize("timing", ["future", "same_timestamp_after_source", "unknown"])
def test_malformed_snapshot_cannot_use_evidence_later_than_its_source(timing):
    state = apply(None, {"summary": fact("不应提前呈现的结论", "m1")}, 1)
    state["events"][0]["state_after"]["summary"]["evidence_message_ids"] = ["m2"]
    evidence = messages()
    if timing == "same_timestamp_after_source":
        evidence["m2"]["timestamp"] = evidence["m1"]["timestamp"]
    elif timing == "unknown":
        evidence["m2"]["timestamp"] = "not-a-time"
    evidence["m2"]["text"] = "未来证据原文"
    first = project(state, evidence)["history"]["versions"][0]
    assert first["state"]["currentSummary"]["evidenceAvailable"] is False
    assert first["state"]["currentSummary"]["text"] == ""
    assert "未来证据原文" not in json.dumps(first, ensure_ascii=False)


def test_legacy_state_does_not_fabricate_history_but_preserves_real_upgrade_baseline():
    legacy = apply(None, {"summary": fact("升级前已保存结论", "m1")}, 1)
    del legacy["events"]
    assert project(legacy)["history"] == {"available": False, "coverageStart": "", "coverageKind": "unavailable", "versions": []}
    upgraded = apply(legacy, {"summary": fact("升级后结论", "m2")}, 2)
    history = project(upgraded)["history"]
    assert history["coverageKind"] == "legacy_accepted_snapshot"
    assert [version["kind"] for version in history["versions"]] == ["legacy_baseline", "event"]
    baseline = history["versions"][0]
    assert baseline["changes"] == [] and baseline["material"] is False
    assert baseline["state"]["currentSummary"]["text"] == "升级前已保存结论"


def test_provenance_only_update_is_recorded_but_not_a_material_change():
    state = apply(None, {"summary": fact("方案已经确认", "m1")}, 1)
    state = apply(state, {"summary": fact("方案已经确认", "m2")}, 2)
    result = project(state)
    assert [version["material"] for version in result["history"]["versions"]] == [True, False]
    assert result["history"]["versions"][1]["changes"][0]["material"] is False


@pytest.mark.parametrize("mutation", ["rejected", "missing_command", "wrong_command", "wrong_revision", "duplicate"])
def test_invalid_or_duplicate_versions_are_not_presented_as_accepted_history(mutation):
    state = apply(None, {"summary": fact("早期", "m1")}, 1)
    state = apply(state, {"summary": fact("后来", "m2")}, 2)
    event = state["events"][1]
    if mutation == "rejected":
        event["status"] = "rejected"
    elif mutation == "missing_command":
        del event["command_id"]
    elif mutation == "wrong_command":
        event["command_id"] = "not-accepted"
    elif mutation == "wrong_revision":
        event["revision"] = 999
    else:
        state["events"].append(deepcopy(event))
    versions = project(state)["history"]["versions"]
    assert len(versions) == (2 if mutation == "duplicate" else 1)
    assert len({version["id"] for version in versions}) == len(versions)


def test_withdrawn_command_is_not_a_trusted_material_change():
    state = apply(None, {"summary": fact("已确认", "m1")}, 1)
    evidence = messages()
    evidence["m1"]["metadata"] = {"deleted": True}
    result = project(state, evidence)
    version = result["history"]["versions"][0]
    assert version["evidenceAvailable"] is False and version["material"] is False
    assert version["changes"][0]["evidenceAvailable"] is False
    assert version["actor"] == {"id": "", "name": ""}


def test_actual_source_timestamp_not_processing_time_controls_version_boundary():
    state = apply(None, {"summary": fact("先确认", "m1")}, 1)
    state["events"][0]["state_after"]["commit"]["observed_at"] = "2026-09-11T10:01:00+08:00"
    first = project(state)["history"]["versions"][0]
    assert first["observedAt"] == "2026-09-10T10:01:00+08:00"
    assert [item["id"] for item in first["evidence"]] == ["m1"]


def test_empty_source_content_is_not_usable_evidence():
    state = apply(None, {"summary": fact("无原文不可验证", "m1")}, 1)
    evidence = messages()
    evidence["m1"]["text"] = " "
    result = project(state, evidence)
    assert result["currentSummary"]["text"] == ""
    assert result["currentSummary"]["evidenceAvailable"] is False
    assert result["history"]["versions"][0]["evidenceAvailable"] is False


def test_terminal_text_requires_separate_original_value_evidence():
    state = apply(None, {"next_step": fact("原值缺少单独引用", "m1")}, 1)
    state = apply(state, {"changes": [change("next_step", "cancel", "m2")]}, 2)
    del state["next_step"]["value_evidence_message_ids"]
    result = project(state)
    assert result["factLifecycle"]["nextStep"]["lifecycleEvidenceAvailable"] is True
    assert result["factLifecycle"]["nextStep"]["text"] == ""
    assert result["factLifecycle"]["nextStep"]["evidenceAvailable"] is False


def test_history_does_not_advance_beyond_current_accepted_revision():
    first = apply(None, {"summary": fact("早期", "m1")}, 1)
    latest = apply(first, {"summary": fact("后期", "m2")}, 2)
    first["events"] = latest["events"]
    result = project(first)
    assert [version["revision"] for version in result["history"]["versions"]] == [1]


def test_gate_resolution_is_a_material_change_without_completing_whole_work():
    gate = {"id": "uat", "status": "active", "scope": "stage", "stage": "上线放行",
            "reason": fact("复验尚未通过", "m1"), "evidence_message_ids": ["m1"]}
    state = apply(None, {"progress": fact("in_progress", "m1"), "gates": [gate]}, 1)
    resolved = {**gate, "status": "resolved", "reason": fact("复验已通过", "m2"), "evidence_message_ids": ["m2"]}
    state = apply(state, {"gates": [resolved]}, 2)
    result = project(state)
    assert result["progress"]["value"] == "in_progress"
    latest = result["history"]["versions"][-1]
    assert latest["material"] is True
    assert latest["changes"][0]["operation"] == "resolve"
    assert latest["changes"][0]["before"]["status"] == "active"
    assert latest["changes"][0]["after"]["status"] == "resolved"
    assert latest["state"]["progress"]["value"] == "in_progress"


def test_missing_source_excludes_ambiguous_same_time_evidence_from_history():
    state = apply(None, {"summary": fact("不应借同刻后续消息证明", "m1")}, 1)
    state["events"][0]["state_after"]["summary"]["evidence_message_ids"] = ["m2"]
    evidence = messages()
    evidence["m2"]["timestamp"] = evidence["m1"]["timestamp"]
    evidence["m2"]["text"] = "此消息实际在源消息之后"
    evidence["m1"]["metadata"] = {"lifecycleStatus": "withdrawn"}
    first = project(state, evidence)["history"]["versions"][0]
    assert first["evidenceAvailable"] is False
    assert first["state"]["currentSummary"]["evidenceAvailable"] is False
    assert first["state"]["currentSummary"]["text"] == ""
    assert all(item["id"] != "m2" for item in first["evidence"])
