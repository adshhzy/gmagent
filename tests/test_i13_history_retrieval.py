"""Offline retrieval/lineage checks; no model or transport side effects."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
from types import ModuleType, SimpleNamespace

import pytest

from gmagent.domain_contracts import SemanticObservation
from gmagent.intent_v65.action_context import compact_recent_interventions
from gmagent.intent_v65.action_history_retrieval import attach_task_interaction_history
from gmagent.intent_v65.action_payload_builder import _open_obligations, build_action_arbiter_payload
from gmagent.intent_v65.action_provider_payload_v691 import compact_action_provider_payload
from gmagent.intent_v65.action_repeat_consistency import validate_repeated_interaction
from gmagent.runtime.decision_projection import _source_work_refs
from gmagent.runtime.state_store import RuntimeStateStore
from gmagent.schema import ChatMessage
from test_i12_lifecycle_action_contract import observation as delta_observation


@pytest.fixture(autouse=True)
def i13(monkeypatch):
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i13")


def _query(task_id="task-1"):
    return SemanticObservation.model_validate({
        "message_id": "query", "execution_followup": "result_query",
        "context_links": [{"link_type": "task", "link_id": task_id,
                           "task_title": "工作A", "relation": "asks_about",
                           "reason_codes": [], "confidence": 1.0}],
    })


def _facts():
    return {"execution_envelopes": [{
        "agent_task_id": "attempt-1", "status": "running",
        "source_work_refs": ["task:task-1"],
    }]}


def _work_items():
    return [{"type": "task", "id": "task-1", "canonical_work_id": "W1",
             "title": "工作A"}]


def _decision(message_id, ref="work:W1", **extra):
    return {"message_id": message_id, "action": "direct_answer",
            "external_action": "group_message", "message_draft": f"原始回复：{message_id}",
            "source_work_refs": [ref], **extra}


def _payload(builder=build_action_arbiter_payload, *, facts=None, history=None, obligations=None):
    return builder(
        ChatMessage(id="query", author="小王", text="现在进展怎么样？",
                    timestamp="2026-09-17T10:00:00Z"),
        _query(), [], [], _work_items(), "auto_authorized",
        _facts() if facts is None else facts,
        history or [], obligations or [],
    )


@pytest.fixture(scope="module")
def frozen_builder():
    root = Path(__file__).resolve().parents[1]
    source = subprocess.run([
        "git", "show", "812172ec:gmagent/intent_v65/action_payload_builder.py",
    ], cwd=root, check=True, capture_output=True, encoding="utf-8").stdout
    module = ModuleType("gmagent.intent_v65._frozen_i12_history_payload")
    module.__package__ = "gmagent.intent_v65"
    exec(compile(source, "812172ec/action_payload_builder.py", "exec"), module.__dict__)
    return module.build_action_arbiter_payload


@pytest.mark.parametrize("version", ["legacy", "i12"])
def test_prior_versions_keep_full_payload_bytes(monkeypatch, frozen_builder, version):
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", version)
    history = [_decision(f"m{i}", "work:other" if i else "work:W1") for i in range(8)]
    obligations = [{"id": "old-open", "status": "open"}] + [
        {"id": f"closed-{i}", "status": "resolved"} for i in range(6)
    ]
    args = {"history": history, "obligations": obligations}
    assert json.dumps(_payload(**args), ensure_ascii=False) == json.dumps(
        _payload(frozen_builder, **args), ensure_ascii=False,
    )


def test_i13_retrieves_four_extra_exact_work_entries_without_changing_validator_history():
    history = [_decision(f"related-{i}") for i in range(6)] + [
        _decision(f"other-{i}", "work:W2") for i in range(7)
    ]
    original = deepcopy(history)
    payload = _payload(history=history)
    result = payload["task_interaction_history"]
    assert [item["message_id"] for item in result] == [
        "related-2", "related-3", "related-4", "related-5",
    ]
    assert payload["recent_interventions"] == compact_recent_interventions(history)
    assert all(item["evidence_status"] == "accepted_decision_not_delivery" for item in result)
    assert result[0]["message_draft"] == original[2]["message_draft"]
    assert history == original
    result[0]["source_work_refs"].append("task:not-the-source")
    assert history == original


@pytest.mark.parametrize("ref", ["task:task-1", "work:W1"])
def test_context_link_and_persisted_canonical_lineage_are_both_retrieval_keys(ref):
    history = [_decision("earlier", ref)] + [_decision(f"other-{i}", "work:W2") for i in range(5)]
    assert _payload(history=history)["task_interaction_history"][0]["message_id"] == "earlier"


def test_delta_reference_uses_same_retrieval_without_language_matching():
    history = [_decision("earlier")] + [_decision(f"other-{i}", "work:W2") for i in range(5)]
    result = attach_task_interaction_history(
        {"trusted_action_facts": _facts()}, delta_observation(), _work_items(), history,
    )
    assert result["task_interaction_history"][0]["message_id"] == "earlier"


def test_unknown_or_unrelated_title_never_creates_a_history_match():
    history = [_decision("same-title", "task:other", message_draft="工作A已经确认")] + [
        _decision(f"other-{i}", "work:W2") for i in range(5)
    ]
    result = _payload(history=history)
    assert result["task_interaction_history"] == []
    assert result["recent_interventions"] == compact_recent_interventions(history)


@pytest.mark.parametrize("facts,observation", [
    ({}, _query()), (_facts(), _query("other-task")),
    (_facts(), _query().model_copy(update={"execution_followup": "none"})),
])
def test_i13_without_exact_lifecycle_scope_keeps_original_history_bytes(facts, observation):
    history = [_decision(f"m{i}") for i in range(8)]
    original = {"trusted_action_facts": facts,
                "recent_interventions": compact_recent_interventions(history)}
    assert attach_task_interaction_history(original, observation, _work_items(), history) is (
        original
    )


def test_empty_history_and_silent_decisions_do_not_manufacture_interactions():
    assert _payload()["recent_interventions"] == []
    assert _payload()["task_interaction_history"] == []
    assert _payload(history=[{"message_id": "silent", "action": "silence"}])["task_interaction_history"] == []


def test_provider_view_preserves_accepted_not_delivery_marker():
    payload = _payload(history=[_decision("m1")] + [_decision(f"recent-{i}") for i in range(4)])
    view = compact_action_provider_payload(payload)
    assert view["recent_interventions"] == payload["recent_interventions"]
    assert view["task_interaction_history"] == payload["task_interaction_history"]
    assert view["task_interaction_history"][0]["evidence_status"] == "accepted_decision_not_delivery"
    assert "delivered_at" not in view["task_interaction_history"][0]
    assert "delivery_id" not in view["task_interaction_history"][0]


def test_additional_history_does_not_duplicate_original_last_four():
    payload = _payload(history=[_decision(f"m{i}") for i in range(8)])
    assert [item["message_id"] for item in payload["task_interaction_history"]] == [f"m{i}" for i in range(4)]
    assert [item["message_id"] for item in payload["recent_interventions"]] == [f"m{i}" for i in range(4, 8)]


def test_model_only_history_does_not_expand_existing_repeat_rejection():
    previous = _decision("earlier", "task:task-1", action="suggest_agent_task", participation={
        "basis": "handoff_ready", "preferred_actions": ["suggest_agent_task"],
    })
    history = [previous] + [_decision(f"other-{i}", "work:W2") for i in range(5)]
    obs = delta_observation()
    payload = attach_task_interaction_history({
        "trusted_action_facts": _facts(),
        "recent_interventions": compact_recent_interventions(history),
    }, obs, _work_items(), history)
    decision = SimpleNamespace(proposals=SimpleNamespace(interaction=SimpleNamespace(
        action="suggest_agent_task", timing_basis="mature_unowned_work", source_delta_indexes=(0,),
    )))
    validate_repeated_interaction(decision, obs, payload)
    assert payload["task_interaction_history"][0]["interaction_action"] == "suggest_agent_task"
    payload["recent_interventions"] = compact_recent_interventions([previous])
    with pytest.raises(ValueError, match="action_repeated_mature_work_suggestion"):
        validate_repeated_interaction(decision, obs, payload)


def test_open_obligations_are_filtered_before_bounding_without_mutation():
    values = [{"id": f"open-{i}", "status": "open"} for i in range(8)] + [
        {"id": f"closed-{i}", "status": "resolved"} for i in range(6)
    ]
    original = deepcopy(values)
    assert [item["id"] for item in _open_obligations(values)] == [f"open-{i}" for i in range(2, 8)]
    assert values == original


@pytest.mark.parametrize("version", ["legacy", "i12"])
def test_previous_obligation_filtering_remains_unchanged(monkeypatch, version):
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", version)
    values = [{"id": "old-open", "status": "open"}] + [{"status": "resolved"}] * 6
    assert _open_obligations(values) == []


def test_no_delta_query_records_known_context_association_not_an_answer():
    store = RuntimeStateStore()
    store.tasks = {"task-1": {"id": "task-1", "canonical_work_id": "W1"}}
    store.candidates = [{"id": "candidate-1", "work_intent_id": "W2"}]
    obs = _query()
    obs = obs.model_copy(update={"context_links": [
        *obs.context_links,
        obs.context_links[0].model_copy(update={"link_type": "candidate", "link_id": "candidate-1"}),
        obs.context_links[0].model_copy(update={"link_id": "unknown"}),
    ]})
    before = store.snapshot()
    assert _source_work_refs(store, obs, ()) == ["work:W1", "work:W2"]
    assert store.snapshot() == before


@pytest.mark.parametrize("version", ["legacy", "i12"])
def test_old_query_lineage_is_unchanged(monkeypatch, version):
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", version)
    store = RuntimeStateStore()
    store.tasks = {"task-1": {"id": "task-1", "canonical_work_id": "W1"}}
    assert _source_work_refs(store, _query(), ()) == []


def test_delta_decision_does_not_inherit_other_context_links():
    store = RuntimeStateStore()
    store.tasks = {"task-1": {"id": "task-1", "canonical_work_id": "W1"},
                   "task-2": {"id": "task-2", "canonical_work_id": "W2"}}
    obs = delta_observation().model_copy(update={"context_links": _query("task-2").context_links})
    assert _source_work_refs(store, obs, (0,)) == ["work:W1"]
