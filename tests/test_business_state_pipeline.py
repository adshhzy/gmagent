from __future__ import annotations

import json
from copy import deepcopy

import pytest
from pydantic import ValidationError

from gmagent.action_protocol import ValidationContext, compile_action_plan
from gmagent.business_state import BusinessStateObservation
from gmagent.intent_shared.work_projection import work_view
from gmagent.intent_v6.parser import parse_v6_output
from gmagent.mutation_authorization import compile_mutation_authorization
from gmagent.runtime.effect_executor import execute_action_plan
from gmagent.runtime.state_store import RuntimeStateStore
from gmagent.schema import ChatMessage, IntentResult
from gmagent.task_delta_contract import TaskDelta
from gmagent.task_delta_reducer import CanonicalTaskProjection, reduce_authorized_task_commands


MEMBERS = [
    {"id": "alice", "name": "Alice", "actorType": "human", "roles": ["project_manager"]},
    {"id": "bob", "name": "Bob", "actorType": "human", "roles": ["engineer"]},
]


def fact(value: str, message_id: str = "m1") -> dict:
    return {"value": value, "evidence_message_ids": [message_id]}


def gate(message_id: str = "m1", *, status: str = "active", scope: str = "stage") -> dict:
    return {
        "id": "uat_release", "status": status, "scope": scope,
        "stage": "Final cutover approval" if scope == "stage" else None,
        "reason": fact("Tax writeback P0 awaits verification", message_id),
        "release_condition": fact("External sales reruns and accepts the patch", message_id),
        "waiting_for": fact("External sales", message_id),
        "evidence_message_ids": [message_id],
    }


def business(message_id: str = "m1") -> dict:
    return {
        "summary": fact("Cutover rehearsal passed; approval awaits UAT", message_id),
        "progress": fact("in_progress", message_id),
        "next_step": fact("Hold go/no-go after UAT acceptance", message_id),
        "gates": [gate(message_id)],
    }


def delta(state: dict | None, message_id: str = "m1") -> dict:
    return {
        "event_type": "update", "operation": "propose_update",
        "link_type": "task", "link_id": "cutover", "work_relation": "same_work",
        "formation_signal": "none", "execution_commitment": "none",
        "field_ops": [], "evidence_message_ids": [message_id],
        "reason_codes": [], "reason_summary": "", "confidence": 0.95,
        "business_state": state,
    }


def message(message_id: str = "m1", *, minute: int = 1, author: str = "Alice") -> ChatMessage:
    return ChatMessage(id=message_id, groupId="demo", author=author, authorId=author.lower(),
                       text="Cutover rehearsal passed; approval awaits UAT.",
                       timestamp=f"2026-09-10T09:{minute:02d}:00+08:00")


def record() -> dict:
    return {"id": "cutover", "type": "task", "title": "CRM cutover", "owner": "Alice",
            "status": "active", "revision": 0, "evidence_message_ids": []}


def commit(store: RuntimeStateStore, raw_delta: dict, current: ChatMessage):
    """Fixture provider JSON -> production parser -> immutable plan -> effects."""
    wire_delta = {**raw_delta, "intent_key": "cutover", "execution_triggers": ["none"]}
    raw = json.dumps({"schema_version": "6.0", "message_results": [{
        "message_id": current.id, "message_acts": [{
            "act_type": "inform", "semantic_kind": "task_update",
            "evidence_message_ids": [current.id], "confidence": 0.95,
        }], "task_deltas": [wire_delta], "context_links": [],
    }]})
    payload = {
        "messages": [{"message_id": current.id, "current_message": current.model_dump(by_alias=True)}],
        "work_items": [work_view("task", store.tasks["cutover"], max_fact_items=14)],
        "recent_messages": deepcopy(store.messages),
    }
    observation = parse_v6_output(raw, payload).message_results[0]
    plan = compile_action_plan(observation, ValidationContext(
        message_id=current.id, group_id=current.group_id, author=current.author,
        group_members=tuple(MEMBERS), work_items=(deepcopy(store.tasks["cutover"]),),
    ))
    store.add_message(current)
    result = execute_action_plan(store, current, observation, IntentResult(), plan, {"provider": "fixture", "model": "none"})
    return plan, result


def test_v6_provider_to_snapshot_restore_and_next_turn_closes_gate_without_dispatch():
    store = RuntimeStateStore(group_members=MEMBERS)
    store.tasks["cutover"] = record()
    plan, _ = commit(store, delta(business()), message())
    assert plan.status == "ACCEPT"
    assert plan.execution_actions == ()
    saved = store.tasks["cutover"]["business_state"]
    assert saved["progress"]["value"] == "in_progress"
    assert saved["gates"][0]["scope"] == "stage"
    assert saved["commit"]["revision"] == 1
    assert store.tasks["cutover"]["revision"] == 0  # execution specification unchanged.
    assert saved["summary"]["provenance"]["command_id"] == saved["commit"]["command_id"]
    assert store.tasks["cutover"]["status"] == "active"
    restored = RuntimeStateStore(group_members=MEMBERS)
    restored.restore(store.snapshot())
    assert restored.tasks["cutover"]["business_state"] == saved
    view = work_view("task", restored.tasks["cutover"], max_fact_items=14)
    assert view["business_state"]["gates"][0]["id"] == "uat_release"
    assert "observed_message_ids" not in view["business_state"]
    update = {"summary": fact("UAT accepted and cutover completed", "m2"),
              "progress": fact("completed", "m2"), "gates": [gate("m2", status="resolved")]}
    commit(restored, delta(update, "m2"), message("m2", minute=2))
    latest = restored.tasks["cutover"]["business_state"]
    assert latest["progress"]["value"] == "completed"
    assert latest["gates"][0]["status"] == "resolved"
    assert latest["commit"]["revision"] == 2
    assert restored.tasks["cutover"]["revision"] == 0
    assert latest["next_step"] == saved["next_step"]  # null/absent means unchanged.
    assert restored.tasks["cutover"]["status"] == "active"  # not GM lifecycle completion.
    assert restored.agent_tasks == []


def test_v6_unauthorized_business_only_delta_cannot_enter_state():
    store = RuntimeStateStore(group_members=MEMBERS)
    store.tasks["cutover"] = record()
    plan, _ = commit(store, delta(business()), message(author="Bob"))
    assert not plan.state_actions
    assert "business_state" not in store.tasks["cutover"]
    assert store.agent_tasks == []


@pytest.mark.parametrize("status", ["running", "dispatching", "waiting_dependency", "ready_to_dispatch"])
def test_v6_business_only_preserves_running_and_waiting_execution_envelopes(status):
    store = RuntimeStateStore(group_members=MEMBERS)
    store.tasks["cutover"] = {**record(), "is_runnable": False, "dispatch_ready": False, "suggestion_ready": False,
                              "task_kind": "coordination_project", "required_capabilities": ["release"]}
    store.agent_tasks = [{"id": "existing", "source_task_id": "cutover", "source_task_revision": 0,
                          "status": status, "dispatch_ready": False, "waiting_for_dependency": True}]
    before_agents = deepcopy(store.agent_tasks)
    before_task = deepcopy(store.tasks["cutover"])
    raw = {**delta(business()), "task_kind": "coordination_project", "required_capabilities": ["release"]}
    plan, _ = commit(store, raw, message())
    assert plan.execution_actions == ()
    assert store.agent_tasks == before_agents
    for key in ("revision", "status", "is_runnable", "dispatch_ready", "suggestion_ready"):
        assert store.tasks["cutover"][key] == before_task[key]


def authorized(raw: dict, current: ChatMessage, *, revision: int = 0, available: set | None = None, author: str = "Alice"):
    task = {**record(), "revision": revision}
    return compile_mutation_authorization(
        message=current, deltas=[raw], runtime_records={"task:cutover": task},
        group_members=MEMBERS, available_evidence_message_ids=available,
    ).commands[0]


@pytest.mark.parametrize("mode", ["unknown", "no_current", "no_available", "unauthorized"])
def test_missing_forged_old_or_unauthorized_evidence_is_not_committed(mode):
    state = business()
    raw = delta(state)
    current = message(author="Bob" if mode == "unauthorized" else "Alice")
    available = {"m1"}
    if mode in {"unknown", "no_current"}:
        state["summary"]["evidence_message_ids"] = ["missing"]
        raw["evidence_message_ids"].append("missing")
        if mode == "no_current":
            available.add("missing")
    elif mode == "no_available":
        available = set()
    command = authorized(raw, current, available=available)
    result = reduce_authorized_task_commands(None, [command])
    assert command.business_state_verdict == "rejected"
    assert result.business_state is None


def test_replay_cas_and_older_message_cannot_resurrect_resolved_gate():
    first = authorized(delta(business()), message())
    state = reduce_authorized_task_commands(None, [first])
    resolving = delta({"gates": [gate("m2", status="resolved")]}, "m2")
    second = authorized(resolving, message("m2", minute=2), revision=1)
    resolved = reduce_authorized_task_commands(state, [second])
    assert reduce_authorized_task_commands(resolved, [first]).business_state == resolved.business_state
    recompiled = authorized(delta(business()), message(), revision=2)
    replayed = reduce_authorized_task_commands(resolved, [recompiled])
    assert replayed.business_state == resolved.business_state
    stale = authorized(delta(business("old"), "old"), message("old", minute=0), revision=2)
    assert reduce_authorized_task_commands(resolved, [stale]).business_state == resolved.business_state
    fresh = authorized(delta(business("m3"), "m3"), message("m3", minute=3), revision=2)
    assert reduce_authorized_task_commands(resolved, [fresh]).business_state["gates"][0]["status"] == "active"


@pytest.mark.parametrize("progress,scope", [("blocked", "stage"), ("completed", "workstream"), ("in_progress", "workstream")])
def test_contradictory_whole_work_progress_fails_closed(progress, scope):
    state = business()
    state["progress"] = fact(progress)
    state["gates"] = [gate(scope=scope)]
    result = reduce_authorized_task_commands(None, [authorized(delta(state), message())])
    assert result.business_state is None
    assert result.audit_log[-1]["kind"] == "rejected_business_state"


def test_explicit_unknown_and_resolved_replaces_blocked_without_old_gate_resurrection():
    initial = business()
    initial["progress"] = fact("blocked")
    initial["gates"] = [gate(scope="workstream")]
    state = reduce_authorized_task_commands(None, [authorized(delta(initial), message())])
    update = {"progress": fact("unknown", "m2"), "gates": [gate("m2", scope="workstream", status="resolved")]}
    result = reduce_authorized_task_commands(state, [authorized(delta(update, "m2"), message("m2", minute=2), revision=1)])
    assert result.business_state["progress"]["value"] == "unknown"
    assert result.business_state["gates"][0]["status"] == "resolved"
    assert result.lifecycle == "open"


def test_schema_rejects_fabricated_provenance_missing_evidence_and_stage_block_event():
    state = business()
    state["summary"]["provenance"] = {"command_id": "forged"}
    with pytest.raises(ValidationError):
        BusinessStateObservation.model_validate(state)
    state = business()
    state["summary"]["evidence_message_ids"] = []
    with pytest.raises(ValidationError):
        BusinessStateObservation.model_validate(state)
    with pytest.raises(ValidationError, match="stage-only"):
        TaskDelta.model_validate({**delta(business()), "event_type": "block"})


@pytest.mark.parametrize("lifecycle_status", ["withdrawn", "deleted"])
def test_withdrawn_and_future_evidence_is_not_available(lifecycle_status):
    from gmagent.runtime.business_state_projector import available_business_evidence
    current = message()
    old = message("m0", minute=0).model_dump(by_alias=True)
    old["status"] = "active"  # metadata revocation must still take precedence.
    old["metadata"] = {"lifecycleStatus": lifecycle_status}
    future = message("m2", minute=2).model_dump(by_alias=True)
    assert available_business_evidence([old, future], current) == {"m1"}


def test_legacy_delta_without_business_state_keeps_existing_committed_state():
    first = reduce_authorized_task_commands(None, [authorized(delta(business()), message())])
    command = authorized(delta(None, "m2"), message("m2", minute=2), revision=1)
    result = reduce_authorized_task_commands(first, [command])
    assert result.business_state == first.business_state


def test_canonical_business_observation_never_reopens_cancelled_execution_lifecycle():
    before = CanonicalTaskProjection(lifecycle="cancelled")
    after = reduce_authorized_task_commands(before, [authorized(delta(business()), message())])
    assert after.business_state["progress"]["value"] == "in_progress"
    assert after.lifecycle == "cancelled"


def test_v6_business_commit_preserves_all_existing_canonical_fields_and_agent_tasks():
    from gmagent.task_delta_reducer import CanonicalFact
    store = RuntimeStateStore(group_members=MEMBERS)
    store.tasks["cutover"] = record()
    previous = CanonicalTaskProjection(
        scalar_values={"title": "Do not overwrite", "owner": "Alice"},
        collection_facts={"risk": [CanonicalFact(id="risk-1", field="risk", semantic_key="r", value="Existing risk")]},
        lifecycle="cancelled", user_execution_plan={"existing": "plan"},
        applied_operation_ids=["operation-1"],
    ).model_dump(mode="json")
    store.canonical_work_projections["task:cutover"] = deepcopy(previous)
    store.agent_tasks = [{"id": "historical", "status": "completed", "source_task_id": "cutover", "authorization_status": "verified"}]
    historical_agent = deepcopy(store.agent_tasks)
    commit(store, delta(business()), message())
    current = store.canonical_work_projections["task:cutover"]
    for key in ("scalar_values", "collection_facts", "lifecycle", "user_execution_plan", "applied_operation_ids", "competing_operations", "unresolved_conflict_keys"):
        assert current[key] == previous[key]
    assert store.agent_tasks == historical_agent


@pytest.mark.parametrize("lifecycle_status", ["withdrawn", "deleted"])
def test_v6_runtime_rejects_revoked_supporting_evidence_even_if_parser_saw_id(lifecycle_status):
    store = RuntimeStateStore(group_members=MEMBERS)
    store.tasks["cutover"] = record()
    old = message("m0", minute=0).model_dump(by_alias=True)
    old["metadata"] = {"lifecycleStatus": lifecycle_status}
    store.messages.append(old)
    state = business()
    state["gates"][0]["reason"] = fact("Old revoked reason", "m0")
    raw = delta(state)
    raw["evidence_message_ids"].append("m0")
    plan, _ = commit(store, raw, message())
    assert plan.state_actions  # state plan does not invent business authority.
    assert "business_state" not in store.tasks["cutover"]
    assert "business_evidence_unavailable" in store.tasks["cutover"]["business_state_last_verdict"]["reason_codes"]


def test_v6_untrusted_actor_cannot_smuggle_business_state_with_collaborative_field_update():
    store = RuntimeStateStore(group_members=MEMBERS)
    store.tasks["cutover"] = record()
    raw = delta(business())
    raw["field_ops"] = [{"field": "scope", "operation": "add", "value": "Review public test data", "evidence_message_ids": ["m1"]}]
    plan, _ = commit(store, raw, message(author="Bob"))
    assert plan.state_actions  # existing collaborative content permission retained.
    assert "Review public test data" in store.tasks["cutover"]["scope"]
    assert "business_state" not in store.tasks["cutover"]
    assert store.agent_tasks == []
