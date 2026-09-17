"""Initial authorization vocabulary is optional; execution permission is unchanged."""
import asyncio
from copy import deepcopy
import json
from pathlib import Path

import pytest

from gmagent.action_protocol import ValidationContext, compile_action_plan
from gmagent.intent_v65 import action_arbiter
from gmagent.intent_v65.action_schema_scope import scoped_action_schema
from gmagent.intent_v65.action_revision_schema import scoped_revision_schema
from gmagent.intent_v65.action_schema_execution import execution_actions
from gmagent.intent_v65.action_envelope import parse_action_envelope_data
from gmagent.intent_v65.contracts import SemanticObservation
from gmagent.intent_v65.schema_validation import validate_schema_data


def archive():
    return json.loads((Path(__file__).parent / "fixtures/i14r3_authorization_archived.json").read_text(encoding="utf-8"))


def actions(schema):
    return schema["properties"]["interaction"]["anyOf"][0]["properties"]["action"]["enum"]


@pytest.fixture
def context(monkeypatch):
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i14")
    monkeypatch.setenv("GM_AGENT_ONESHOT_ENTRY_VERSION", "legacy")
    monkeypatch.setenv("GM_AGENT_INDEPENDENT_ENTRY_VERSION", "i11")
    a = archive()
    return a, SemanticObservation.model_validate(a["canonical_observation"])


def test_only_optional_interaction_vocabulary_changes(context, monkeypatch):
    a, obs = context
    new = scoped_action_schema(obs, a["payload"])
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i13")
    old = scoped_action_schema(obs, a["payload"])
    assert "request_authorization" in actions(new)
    actions(new).remove("request_authorization")
    assert new == old  # no execution, silence, prompt, or authority expansion


@pytest.mark.parametrize("version", ["legacy", "i12", "i13"])
def test_legacy_versions_still_exclude_unmentioned_authorization(context, monkeypatch, version):
    a, obs = context
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", version)
    assert "request_authorization" not in actions(scoped_action_schema(obs, a["payload"]))


@pytest.mark.parametrize("commitment,evidence", [("request_only", ("explicit_start_request",)),
    ("agent_handoff", ("approval_only",)), ("none", ("none",))])
def test_no_wider_authorization_domain_for_ordinary_work(context, commitment, evidence):
    a, obs = context
    delta = obs.task_deltas[0].model_copy(update={"execution_commitment": commitment, "commitment_evidence": evidence})
    changed = obs.model_copy(update={"task_deltas": (delta,)})
    assert "request_authorization" not in actions(scoped_action_schema(changed, a["payload"]))


@pytest.mark.parametrize("n1", ["legacy", "n1"])
def test_initial_and_revision_support_native_request_without_rejected_execution(context, monkeypatch, n1):
    a, obs = context
    monkeypatch.setenv("GM_AGENT_ONESHOT_ENTRY_VERSION", n1)
    for factory in (scoped_action_schema, scoped_revision_schema):
        schema = factory(obs, a["payload"])
        validate_schema_data(a["legal_revision_raw"], schema, error_prefix="test")
        assert "invoke_agent" not in execution_actions(schema)
        assert "request_approval" not in execution_actions(schema)
        assert {"silent", "defer", "wait_human", "act_now"} == set(schema["properties"]["participation"]["properties"]["disposition"]["enum"])
        assert {"type": "null"} in schema["properties"]["interaction"]["anyOf"]


def test_unedited_archived_llm_request_survives_first_parser_and_compiler(context, monkeypatch):
    a, obs = context; before = deepcopy(a); calls = []
    monkeypatch.setenv("GM_AGENT_ACTION_WIRE_VERSION", "6.5")
    async def replay(payload, **kwargs):
        calls.append(kwargs)
        return kwargs["parse_output"](json.dumps(a["legal_revision_raw"], ensure_ascii=False)), {}
    monkeypatch.setattr(action_arbiter, "run_structured_skill", replay)
    decision, _ = asyncio.run(action_arbiter.arbitrate_action(a["payload"], obs, model="offline", force_mock=False))
    assert len(calls) == 1
    assert decision == parse_action_envelope_data(a["legal_revision_raw"])
    plan = compile_action_plan(obs, ValidationContext(
        message_id=obs.message_id, group_id="synthetic-authorization", author="实习生-罗",
        formation_policy="auto_authorized", group_members=tuple(a["group_members"]),
        work_items=tuple(a["payload"]["work_items"]),
    ), decision=decision)
    assert plan.status == "NEEDS_APPROVAL"
    assert plan.interaction == decision.proposals.interaction
    assert not plan.execution_actions
    assert plan.verdicts[0].verdict == "ACCEPT"
    assert a == before


def test_mismatched_action_purpose_is_not_rewritten(context):
    from gmagent.intent_v65.action_wire_v69 import scoped_sparse_action_schema
    a, obs = context; before = deepcopy(a["rejected_raw"])
    with pytest.raises(ValueError, match="test"):
        validate_schema_data(a["rejected_raw"], scoped_sparse_action_schema(obs, a["payload"]), error_prefix="test")
    assert a["rejected_raw"] == before
