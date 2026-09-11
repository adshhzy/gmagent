"""A human-only roster has zero Agents, not an unknown recommendation size."""
import asyncio

import pytest

from gmagent.group_formation.participant_operations import _base_count, build_operation_context
from test_participant_operations import fixture, compile_one, operation
from test_group_formation_participants_core import core_fixture
from test_participant_continuation_integration import message, stored
from test_participant_operation_integration import _operations, _op, _draft


@pytest.mark.parametrize("policy", ["not_requested", "forbidden"])
def test_human_only_zero_is_shared_by_model_context_and_compiler(fixture, policy):
    context, draft, resolver = fixture
    draft.agent_policy = policy
    draft.max_agents = 7  # Ceiling is never the arithmetic base.
    payload = build_operation_context(context, [draft], resolver)
    assert payload["drafts"][0]["counts"]["agentBase"] == 0
    assert payload["drafts"][0]["counts"]["agentBaseKnown"] is True
    edit, mode = compile_one(fixture, "加入两个Agent", [
        operation("count", "加入两个Agent", target="agent", mode="delta", value=2)])
    assert edit.action == "edit" and edit.target_agents == 2
    assert edit.agent_policy == "requested" and edit.refresh_agents


def test_unselected_requested_agents_still_have_unknown_base(fixture):
    _, draft, _ = fixture
    assert draft.agent_policy == "requested"
    assert _base_count(draft, "agent", {}) is None
    edit, _ = compile_one(fixture, "再加两个Agent", [
        operation("count", "再加两个Agent", target="agent", mode="delta", value=2)])
    assert edit.action == "clarify" and edit.semantic_metrics["rejectionCode"] == "count_base"


@pytest.mark.parametrize("state", ["target", "selected"])
def test_known_target_or_selection_keeps_increment_semantics(fixture, state):
    _, draft, _ = fixture
    if state == "target":
        draft.target_agents = 2
    else:
        draft.selected_agent_ids = ["a", "b"]
    edit, _ = compile_one(fixture, "再加一个Agent", [
        operation("count", "再加一个Agent", target="agent", mode="delta", value=1)])
    assert edit.target_agents == 3


def test_exact_two_does_not_require_a_base(fixture):
    edit, _ = compile_one(fixture, "Agent改为两个", [
        operation("count", "Agent改为两个", target="agent", mode="exact", value=2)])
    assert edit.action == "edit" and edit.target_agents == 2


def test_failed_literal_first_addition_can_be_retried_but_opaque_agent_requirement_is_unknown(fixture):
    _, draft, _ = fixture
    draft.agent_policy = "not_requested"
    draft.pending_requirements = [{"text": "加入两个Agent", "reason": "count_base", "quantityTargets": ["agent"]}]
    assert _base_count(draft, "agent", {}) == 0
    draft.pending_requirements.append({"text": "按之前的要求配Agent", "reason": "count", "quantityTargets": ["agent"]})
    assert _base_count(draft, "agent", {}) is None


def test_resolving_agent_retry_does_not_clear_unrelated_human_requirement(fixture):
    from gmagent.group_formation.participant_pending import resolve_requirements
    context, draft, resolver = fixture
    draft.agent_policy = "not_requested"
    human = {"text": "拉上周工", "reason": "identity", "references": ["周工"]}
    draft.pending_requirements = [human, {"text": "加入两个Agent", "reason": "count_base", "quantityTargets": ["agent"]}]
    edit, _ = compile_one(fixture, "加入两个Agent", [
        operation("count", "加入两个Agent", target="agent", mode="delta", value=2)])
    assert edit.target_agents == 2
    assert resolve_requirements(draft.pending_requirements, context, edit, resolver) == [human]


def test_old_failed_addition_retry_recommends_two_preserves_people_and_is_idempotent(tmp_path, monkeypatch):
    core = core_fixture(tmp_path, monkeypatch)
    calls = _operations(monkeypatch,
        {"route": "ambiguous", "draft": 1, "ops": [], "ask": "count_base"},
        [_op("count", "加入两个Agent", target="agent", mode="delta", value=2)])

    async def run():
        initial = _draft(await core.ingest_group_formation_event(message(1, "拉韩舟和周工建一个销售分析群")))
        failed = _draft(await core.ingest_group_formation_event(message(2, "加入两个Agent", live_parse=True)))
        assert failed["pendingRequirements"] and failed["agentPolicy"] == "not_requested"
        retry = message(3, "加入两个Agent", live_parse=True)
        result = await core.ingest_group_formation_event(retry)
        current = _draft(result)
        assert current["targetAgents"] == 2 and current["agentPolicy"] == "requested"
        proposals = current["agentRecommendation"]["recommendations"]
        assert proposals and all(len(p["agents"]) == 2 for p in proposals)
        assert not current["pendingRequirements"]
        assert current["participants"] == initial["participants"]
        assert current["unresolved"] == initial["unresolved"]
        assert current["purpose"] == initial["purpose"] and current["displayName"] == initial["displayName"]
        assert not current["selectedAgentIds"] and current["status"] != "created"
        before = stored(core, result, retry).model_dump()
        await core.ingest_group_formation_event(retry)
        assert stored(core, result, retry).model_dump() == before
        assert len(calls) == 2
    asyncio.run(run())
