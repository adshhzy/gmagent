from __future__ import annotations

import json
from copy import deepcopy

import pytest
from pydantic import ValidationError

from gmagent.business_state import BusinessStateObservation, business_state_provider_schema
from gmagent.intent_shared.work_projection import work_view
from gmagent.runtime.state_store import RuntimeStateStore
from gmagent.task_delta_reducer import reduce_authorized_task_commands
from test_business_state_pipeline import MEMBERS, authorized, business, commit, delta, fact, gate, message, record


def change(field="next_step", operation="complete", message_id="m2", *, target_id=None):
    return {"field": field, "target_id": target_id, "operation": operation,
            "reason": "The current message explicitly confirms this change",
            "evidence_message_ids": [message_id]}


def seeded():
    return reduce_authorized_task_commands(None, [authorized(delta(business()), message())])


def update(state, observation, message_id="m2", minute=2, *, available=None):
    raw = delta(observation, message_id)
    raw["evidence_message_ids"] = sorted(BusinessStateObservation.model_validate(observation).evidence_ids())
    return reduce_authorized_task_commands(state, [authorized(
        raw, message(message_id, minute=minute), revision=state.revision, available=available)])


def test_corrected_quote_keeps_old_value_only_in_evidence_bound_journal():
    before = seeded()
    after = update(before, {"summary": fact("The venue quote is 9000, not 12000", "m2"),
                            "changes": [change("summary", "correct")]})
    state = after.business_state
    assert state["summary"]["value"] == "The venue quote is 9000, not 12000"
    assert state["summary"]["status"] == "active"
    event = state["events"][-1]
    assert event["actor"] == {"id": "alice", "name": "Alice"}
    assert event["revision"] == 2
    assert event["command_id"] == state["commit"]["command_id"]
    assert event["source_message_id"] == "m2"
    assert event["changes"][0]["operation"] == "correct"
    assert event["changes"][0]["before"] == before.business_state["summary"]
    assert event["changes"][0]["after"] == state["summary"]
    assert event["changes"][0]["evidence_message_ids"] == ["m2"]
    assert event["changes"][0]["reason"]
    assert set(event["state_after"]) == {"summary", "progress", "next_step", "gates", "commit"}
    assert state["events"][0] == before.business_state["events"][0]


@pytest.mark.parametrize("operation,status", [("complete", "completed"), ("cancel", "cancelled"), ("withdraw", "withdrawn")])
def test_next_step_terminal_state_preserves_original_value_evidence_and_cannot_implicitly_revive(operation, status):
    initial = seeded()
    terminal = update(initial, {"changes": [change(operation=operation)]})
    value = terminal.business_state["next_step"]
    assert value["status"] == status
    assert value["value"] == initial.business_state["next_step"]["value"]
    assert value["value_evidence_message_ids"] == ["m1"]
    assert value["evidence_message_ids"] == ["m2"]
    assert terminal.lifecycle == initial.lifecycle
    repeated = update(terminal, {"next_step": fact(value["value"], "m3")}, "m3", 3)
    assert repeated.business_state == terminal.business_state
    assert repeated.audit_log[-1]["reason_codes"] == ["business_terminal_fact_requires_explicit_replacement"]
    replaced = update(terminal, {"next_step": fact("Send the accepted checklist to ops", "m3"),
                                 "changes": [change(operation="replace", message_id="m3")]}, "m3", 3)
    assert replaced.business_state["next_step"]["status"] == "active"
    assert "value_evidence_message_ids" not in replaced.business_state["next_step"]


@pytest.mark.parametrize("field", ["summary", "progress"])
def test_scalar_withdrawal_is_explicit_tombstone_not_null(field):
    initial = seeded()
    unchanged = update(initial, {"next_step": fact("Continue preparing", "m2"), field: None})
    assert unchanged.business_state[field] == initial.business_state[field]
    withdrawn = update(initial, {"changes": [change(field, "withdraw")]})
    assert withdrawn.business_state[field]["status"] == "withdrawn"
    assert withdrawn.business_state["events"][-1]["changes"][0]["operation"] == "withdraw"


@pytest.mark.parametrize("operation,status", [("withdraw", "withdrawn"), ("cancel", "cancelled")])
def test_gate_withdrawal_or_cancellation_has_stable_identity_and_terminal_tombstone(operation, status):
    initial = seeded()
    terminal = update(initial, {"changes": [change("gate", operation, target_id="uat_release")]})
    assert terminal.business_state["gates"][0]["status"] == status
    assert terminal.business_state["gates"][0]["id"] == "uat_release"
    assert terminal.business_state["events"][-1]["changes"][0]["target_id"] == "uat_release"
    implicit = update(terminal, {"gates": [gate("m3")]}, "m3", 3)
    assert implicit.business_state == terminal.business_state


def test_resolving_whole_blocker_must_also_update_or_withdraw_stale_progress_atomically():
    initial_business = business()
    initial_business.update(progress=fact("blocked"), gates=[gate(scope="workstream")])
    initial = reduce_authorized_task_commands(None, [authorized(delta(initial_business), message())])
    gate_change = change("gate", "withdraw", target_id="uat_release")
    rejected = update(initial, {"changes": [gate_change]})
    assert rejected.business_state == initial.business_state
    accepted = update(initial, {"changes": [gate_change, change("progress", "withdraw")]})
    assert accepted.business_state["progress"]["status"] == "withdrawn"
    assert accepted.business_state["gates"][0]["status"] == "withdrawn"


@pytest.mark.parametrize("field,target_id", [("summary", None), ("next_step", None), ("gate", "missing")])
def test_missing_explicit_target_rejects_entire_observation_without_partial_event(field, target_id):
    initial = seeded()
    if field != "gate":
        initial.business_state.pop(field)
    before = deepcopy(initial.business_state)
    rejected = update(initial, {"progress": fact("in_progress", "m2"),
                                "changes": [change(field, "withdraw", target_id=target_id)]})
    assert rejected.business_state == before
    assert rejected.audit_log[-1]["reason_codes"] == ["business_change_target_not_found"]


def test_rejection_replay_and_stale_message_do_not_append_history():
    initial = seeded()
    raw = delta({"changes": [change()]}, "m2")
    command = authorized(raw, message("m2", minute=2), revision=1)
    completed = reduce_authorized_task_commands(initial, [command])
    assert len(completed.business_state["events"]) == 2
    assert reduce_authorized_task_commands(completed, [command]).business_state == completed.business_state
    double_complete = update(completed, {"changes": [change(message_id="m3")]}, "m3", 3)
    assert double_complete.business_state == completed.business_state
    assert double_complete.audit_log[-1]["reason_codes"] == ["business_change_target_not_active"]
    replay = update(completed, {"summary": fact("Old brief", "m1")}, "m1", 1)
    assert replay.business_state == completed.business_state
    missing = update(initial, {"changes": [change()]}, available=set())
    assert missing.business_state == initial.business_state


def test_change_requires_current_message_evidence_not_only_available_old_ids():
    initial = seeded()
    rejected = update(initial, {"changes": [change(message_id="m1")]}, available={"m1", "m2"})
    assert rejected.business_state == initial.business_state
    assert "business_update_requires_current_message_evidence" in rejected.audit_log[-1]["reason_codes"]


@pytest.mark.parametrize("observation", [
    {"changes": [change("summary", "complete")]},
    {"changes": [change("summary", "cancel")]},
    {"changes": [change("gate", "withdraw")]},
    {"changes": [change(target_id="illegal")]},
    {"changes": [change(), change()]},
    {"changes": [change("summary", "correct")]},
    {"changes": [change()], "next_step": fact("Must not smuggle a replacement", "m2")},
    {"changes": [{**change(), "actor": {"name": "forged"}}]},
    {"changes": [{**change(), "reason": " "}]},
    {"changes": [{**change(), "evidence_message_ids": []}]},
    {"summary": fact("new", "m2"), "events": [{"id": "forged"}]},
])
def test_provider_lifecycle_schema_fails_closed(observation):
    with pytest.raises(ValidationError):
        BusinessStateObservation.model_validate(observation)


def test_provider_shape_is_strict_and_legacy_observations_remain_valid():
    assert BusinessStateObservation.model_validate(business()).changes == []
    strict = business_state_provider_schema()["anyOf"][0]
    assert "changes" in strict["required"]
    shape = strict["properties"]["changes"]["items"]
    assert shape["additionalProperties"] is False
    assert "actor" not in shape["properties"]
    assert "events" not in strict["properties"]


def test_legacy_accepted_snapshot_becomes_honest_baseline_not_fake_events():
    initial = seeded()
    initial.business_state.pop("events")
    expected = deepcopy(initial.business_state)
    after = update(initial, {"changes": [change()]})
    assert len(after.business_state["events"]) == 1
    baseline = after.business_state["history_baseline"]
    assert baseline["kind"] == "legacy_accepted_snapshot"
    assert baseline["revision"] == 1
    assert baseline["state"]["next_step"] == expected["next_step"]
    assert "observed_message_ids" not in baseline["state"]
    assert "events" not in baseline["state"]


def test_journal_is_append_only_not_nested_or_duplicated_in_canonical_audit_or_context():
    state = seeded()
    for index in range(2, 32):
        mid = f"m{index}"
        state = update(state, {"summary": fact(f"Approved state {index}", mid)}, mid, index)
    assert len(state.business_state["events"]) == 31
    for event in state.business_state["events"]:
        assert "events" not in event["state_after"]
    for item in state.audit_log:
        if item.get("field") == "business_state":
            assert "events" not in (item.get("before") or {})
            assert "events" not in (item.get("after") or {})
    view = work_view("task", {**record(), "business_state": state.business_state}, max_fact_items=14)
    assert "events" not in json.dumps(view["business_state"])
    assert "history_baseline" not in view["business_state"]


@pytest.mark.parametrize("status", ["running", "dispatching", "waiting_dependency", "ready_to_dispatch"])
def test_actual_v6_correction_completion_cancel_replacement_and_restore_never_mutate_execution(status):
    store = RuntimeStateStore(group_members=MEMBERS)
    store.tasks["cutover"] = {**record(), "revision": 8, "status": "active", "is_runnable": False,
                              "dispatch_ready": False, "suggestion_ready": False}
    store.agent_tasks = [{"id": "historical", "source_task_id": "cutover", "source_task_revision": 8,
                          "status": status, "dispatch_ready": False, "waiting_for_dependency": True,
                          "authorization_status": "approved", "execution_authorization": {"token": "unchanged"}}]
    agents_before = deepcopy(store.agent_tasks)
    work_before = deepcopy(store.tasks["cutover"])
    commit(store, delta(business()), message())
    raw = {"summary": fact("The quote is 9000, not 12000", "m2"),
           "changes": [change("summary", "correct"), change()]}
    plan, _ = commit(store, delta(raw, "m2"), message("m2", minute=2))
    assert plan.execution_actions == ()
    restored = RuntimeStateStore(group_members=MEMBERS)
    restored.restore(store.snapshot())
    assert restored.tasks["cutover"]["business_state"] == store.tasks["cutover"]["business_state"]
    replacement = {"next_step": fact("Contact the second supplier instead", "m3"),
                   "changes": [change(operation="replace", message_id="m3")]}
    commit(restored, delta(replacement, "m3"), message("m3", minute=3))
    cancelled = {"changes": [change(operation="cancel", message_id="m4")]}
    plan, _ = commit(restored, delta(cancelled, "m4"), message("m4", minute=4))
    latest = restored.tasks["cutover"]["business_state"]
    assert latest["next_step"]["status"] == "cancelled"
    assert [item["revision"] for item in latest["events"]] == [1, 2, 3, 4]
    assert latest["events"][1]["state_after"]["next_step"]["status"] == "completed"
    assert restored.agent_tasks == agents_before
    assert plan.execution_actions == ()
    for key in ("revision", "status", "is_runnable", "dispatch_ready", "suggestion_ready"):
        assert restored.tasks["cutover"][key] == work_before[key]


def test_v6_unauthorized_terminal_update_leaves_existing_fact_and_journal_unchanged():
    store = RuntimeStateStore(group_members=MEMBERS)
    store.tasks["cutover"] = record()
    commit(store, delta(business()), message())
    before = deepcopy(store.tasks["cutover"]["business_state"])
    plan, _ = commit(store, delta({"changes": [change()]}, "m2"), message("m2", minute=2, author="Bob"))
    assert not plan.state_actions
    assert store.tasks["cutover"]["business_state"] == before


def test_v6_withdrawn_change_evidence_cannot_commit_history():
    store = RuntimeStateStore(group_members=MEMBERS)
    store.tasks["cutover"] = record()
    commit(store, delta(business()), message())
    before = deepcopy(store.tasks["cutover"]["business_state"])
    store.messages[0]["metadata"] = {"lifecycleStatus": "withdrawn"}
    observation = {"changes": [{**change(), "evidence_message_ids": ["m1", "m2"]}]}
    raw = delta(observation, "m2")
    raw["evidence_message_ids"] = ["m1", "m2"]
    commit(store, raw, message("m2", minute=2))
    assert store.tasks["cutover"]["business_state"] == before
    assert "business_evidence_unavailable" in store.tasks["cutover"]["business_state_last_verdict"]["reason_codes"]
