"""The recorded no-execution proposal must not be retried into execution."""
import asyncio
from copy import deepcopy
import json
from pathlib import Path

import pytest

from gmagent.action_protocol import ValidationContext, compile_action_plan
from gmagent.intent_v65 import action_arbiter, action_arbiter_prompt_v65 as prompts
from gmagent.intent_v65.action_start_consistency import validate_ready_start_coverage
from gmagent.intent_v65.action_start_policy import FRAGMENTS
from gmagent.intent_v65.action_wire_v69 import project_sparse_action
from gmagent.intent_v65.contracts import SemanticObservation
from gmagent.lifecycle_contract.prompt import lifecycle_instructions


def archive():
    return json.loads((Path(__file__).parent / "fixtures/i14r2_deferred_start_archived.json").read_text(encoding="utf-8"))


def observation_of(payload):
    return SemanticObservation.model_validate(archive()["canonical_observation"])


@pytest.mark.parametrize("version", ["legacy", "i12", "i13"])
def test_old_guard_reproduces_the_archived_wrong_rejection(monkeypatch, version):
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", version)
    a = archive(); observation = observation_of(a["payload"])
    decision = project_sparse_action(a["raw"], observation)
    with pytest.raises(ValueError, match="action_ready_explicit_start_without_owner_requires_effect"):
        validate_ready_start_coverage(decision, observation, a["payload"])


def test_original_silence_survives_real_parser_compiler_without_an_execution(monkeypatch):
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i14")
    monkeypatch.setenv("GM_AGENT_ACTION_WIRE_VERSION", "6.9")
    a = archive(); before = deepcopy(a)
    payload = a["payload"]; observation = observation_of(payload)
    calls = []

    async def replay(payload, **kwargs):
        calls.append(kwargs)
        return kwargs["parse_output"](json.dumps(a["raw"], ensure_ascii=False)), {}

    monkeypatch.setattr(action_arbiter, "run_structured_skill", replay)
    decision, _ = asyncio.run(action_arbiter.arbitrate_action(payload, observation, model="offline", force_mock=False))
    assert len(calls) == 1
    assert decision == project_sparse_action(a["raw"], observation)
    members = tuple({"id": m["id"], "name": m["name"], "actorType": m["actor_type"],
        "decisionAuthority": m["formation_authority"], "capabilities": m["capability_ids"]} for m in payload["group_directory"])
    plan = compile_action_plan(observation, ValidationContext(
        message_id=observation.message_id, group_id="synthetic-deferred-start", author="总监-顾",
        formation_policy="auto_authorized", group_members=members, work_items=(),
    ), decision=decision)
    assert plan.status == "ACCEPT"
    assert plan.execution_actions == () and plan.interaction is None
    assert a == before  # no alteration of silence, readiness, prose, or start evidence


@pytest.mark.parametrize("name", prompts.__all__)
def test_start_contract_replaces_forced_action_in_initial_and_revision_prompt(monkeypatch, name):
    from gmagent.intent_v65.action_revision_v65 import INSTRUCTIONS
    a = archive(); observation = observation_of(a["payload"])
    for base in (getattr(prompts, name), INSTRUCTIONS):
        for old, _ in FRAGMENTS:
            assert base.count(old) == 1
        monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i13")
        assert lifecycle_instructions(base, observation, a["payload"]) == base
        monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i14")
        actual = lifecycle_instructions(base, observation, a["payload"])
        assert "action_ready_explicit_start_without_owner_requires_effect" not in actual
        assert "action_ready_authorized_start_requires_execution" not in actual
        assert "确认前不得执行" in actual
        assert "仅为本轮获准启动" in actual


def test_i14_does_not_require_silence_either(monkeypatch):
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i14")
    # The retired semantic mandate must not interpret any natural-language text,
    # require another action, or mutate a model decision.
    class Unreadable:
        def __getattribute__(self, name):
            raise AssertionError("no semantic rewriting")
    validate_ready_start_coverage(Unreadable(), Unreadable(), {})
