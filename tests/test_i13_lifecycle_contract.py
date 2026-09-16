"""Offline I1.3 contracts; model reply truth/timing needs separate paid review."""
import asyncio
from copy import deepcopy
import json
from pathlib import Path
import subprocess
from types import ModuleType

import pytest

from gmagent.domain_contracts import SemanticObservation
from gmagent.intent_v65 import action_arbiter
from gmagent.intent_v65.action_arbiter_prompt_v65 import ACTION_ARBITER_V69_INSTRUCTIONS
from gmagent.intent_v65.action_revision_v65 import INSTRUCTIONS as REVISION_INSTRUCTIONS
from gmagent.intent_v65.action_schema_scope import scoped_action_schema
from gmagent.intent_v65.answer_grounding import validate_answer_grounding
from gmagent.lifecycle_contract import selected_version
from gmagent.lifecycle_contract.answer_scope import permits_lifecycle_answer
from gmagent.lifecycle_contract.facts import attach_lifecycle_facts, lifecycle_action_scope
from gmagent.lifecycle_contract.prompt import lifecycle_instructions
from test_i12_lifecycle_action_contract import action_raw, observation, payload


@pytest.fixture(autouse=True)
def isolated_flags(monkeypatch):
    monkeypatch.setenv("GM_AGENT_ONESHOT_ENTRY_VERSION", "legacy")
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i13")
    monkeypatch.setenv("GM_AGENT_ACTION_WIRE_VERSION", "6.9")


def _receipt(context, obs=None):
    return lifecycle_action_scope(obs or observation(), context)["execution_receipts"][0]


def _named_followup():
    obs = observation()
    act = obs.message_acts[0].model_copy(update={
        "act_type": "request", "semantic_kind": "durable_work",
        "requested_service": "agent_execution",
    })
    delta = obs.task_deltas[0].model_copy(update={
        "execution_commitment": "agent_handoff",
        "commitment_evidence": ("explicit_agent_handoff", "explicit_start_request"),
    })
    obs = obs.model_copy(update={"message_acts": [act], "task_deltas": [delta]})
    context = payload(obs)
    context["trusted_action_facts"]["explicit_agent_refs"] = ["agent-writer"]
    return obs, context


def _query(followup="status_query"):
    obs = SemanticObservation.model_validate({
        "message_id": "m1", "execution_followup": followup,
        "message_acts": [{"act_type": "question", "semantic_kind": "realtime_query",
            "requested_service": "information", "evidence_message_ids": ["m1"]}],
        "context_links": [{"link_type": "task", "link_id": "task-1", "relation": "asks_about",
                           "task_title": "祝福语", "confidence": 1}],
    })
    context = payload(obs, status="completed" if followup == "result_query" else "running")
    context["trusted_action_facts"]["explicit_agent_refs"] = ["agent-writer"]
    return obs, context


def _parse_once(monkeypatch, obs, context, raw):
    before = deepcopy(raw)
    calls = []

    async def fake_provider(provider_payload, **kwargs):
        calls.append(kwargs)
        return kwargs["parse_output"](json.dumps(raw, ensure_ascii=False)), {"provider_call_count": 1}

    monkeypatch.setattr(action_arbiter, "run_structured_skill", fake_provider)
    decision, _ = asyncio.run(action_arbiter.arbitrate_action(
        context, obs, model="offline-never-called", force_mock=False,
    ))
    assert raw == before and len(calls) == 1
    return decision


def test_explicit_version_and_default_remain_stable(monkeypatch):
    assert selected_version(" I13 ") == "i13"
    monkeypatch.delenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION")
    assert selected_version() == "legacy"
    with pytest.raises(ValueError):
        selected_version("latest")


@pytest.mark.parametrize("status,phase", [
    ("ready_to_plan", "queued"), ("planning", "queued"), ("queued", "queued"),
    ("ready_to_dispatch", "queued"), ("running", "running"),
    ("completed", "completed"), ("succeeded", "completed"),
    ("failed", "failed"), ("dispatch_failed", "failed"),
    ("cancelled", "cancelled"), ("canceled", "cancelled"),
    ("dispatched", "unknown"), ("dispatching", "unknown"), ("not-known", "unknown"),
])
def test_receipt_phase_is_from_trusted_state_not_coverage_or_intent(status, phase):
    context = payload(status=status)
    contract = lifecycle_action_scope(observation(), context)
    receipt = contract["execution_receipts"][0]
    assert contract["version"] == "i13" and contract["phase"] == "before_plan_commit"
    assert receipt["execution_phase"] == phase
    assert "executor_hot_update_available" not in receipt
    assert receipt["source_update_mode"] == (
        "snapshot_refresh_after_validated_commit" if status == "ready_to_dispatch"
        else "no_executor_update_acknowledgement"
    )


def test_queued_identity_conflict_is_unknown_and_cannot_claim_refresh_or_running():
    context = payload()
    context["trusted_action_facts"]["execution_envelopes"][0]["execution_id"] = "already-submitted"
    receipt = _receipt(context)
    assert receipt["execution_phase"] == "unknown"
    assert receipt["source_update_mode"] == "no_executor_update_acknowledgement"
    assert receipt["execution_id"] == "already-submitted"
    text = lifecycle_instructions(ACTION_ARBITER_V69_INSTRUCTIONS, observation(), context)
    assert "状态未证实" in text and "运行：只有此阶段" not in text


def test_running_with_old_refreshable_flag_still_cannot_claim_executor_update():
    context = payload(status="running")
    facts = context["trusted_action_facts"]
    facts["refreshable_execution_work_refs"] = ["task:task-1"]
    assert _receipt(context)["source_update_mode"] == "no_executor_update_acknowledgement"
    facts["execution_envelopes"][0].update(source_update_sync="not_applied", pending_source_revision=4)
    receipt = _receipt(context)
    assert receipt["execution_phase"] == "running"
    assert receipt["source_update_mode"] == "recorded_not_applied"
    assert receipt["pending_source_revision"] == 4


def test_completed_acceptance_criteria_never_become_result_evidence():
    context = payload(status="completed")
    actual = deepcopy(context["trusted_action_facts"]["execution_envelopes"][0]["result"])
    assert _receipt(context)["result_evidence"] == actual
    assert "全部关键路径验证通过" not in json.dumps(_receipt(context), ensure_ascii=False)
    context["trusted_action_facts"]["execution_envelopes"][0].pop("result")
    assert _receipt(context)["result_evidence"] is None


@pytest.mark.parametrize("base", [ACTION_ARBITER_V69_INSTRUCTIONS, REVISION_INSTRUCTIONS], ids=["arbiter", "revision"])
def test_prompt_separates_ack_permission_and_coverage_from_actual_execution(base):
    obs, context = observation(), payload()
    text = lifecycle_instructions(base, obs, context)
    assert "工作字段更新、接收回执、请求用户再次决定是三件不同的事" in text
    assert "已有授权不会因任务 revision 增加而自动失效" in text
    assert "collaboration_state=executing 只表示该工作已有执行覆盖" in text
    assert "同一待决事项已问过且用户尚未回答或明确稍后决定" in text
    assert "排队：尚无外部执行" in text
    assert "运行：只有此阶段" not in text
    assert "## I1.2" not in text
    assert "participation=silent/no_added_value、interaction=null" not in text
    assert "executing：人类或 Agent 已经执行" not in text
    assert "只有精确 active lineage 已在执行时才用 executing" not in text


def test_scope_projection_and_prompt_never_modify_model_observation_or_source_payload():
    obs, context = observation(), payload()
    before_obs, before_context = obs.model_dump(mode="json"), deepcopy(context)
    projected = attach_lifecycle_facts(context, obs)
    projected["trusted_action_facts"]["lifecycle_contract"]["execution_receipts"][0]["status"] = "test-mutation"
    lifecycle_instructions(ACTION_ARBITER_V69_INSTRUCTIONS, obs, context)
    scoped_action_schema(obs, context)
    assert obs.model_dump(mode="json") == before_obs and context == before_context


def test_no_exact_lifecycle_binding_does_not_change_prompt_bytes():
    obs, context = observation(), payload(linked=False)
    assert lifecycle_action_scope(obs, context) is None
    assert lifecycle_instructions(ACTION_ARBITER_V69_INSTRUCTIONS, obs, context) is ACTION_ARBITER_V69_INSTRUCTIONS


def test_r1_integrates_exact_measured_running_prompt_without_other_phase_changes():
    from experiments.independent_entry_i13_notice.profile import NEW_RUNNING, old_guidance
    from gmagent.lifecycle_contract import prompt_v13
    original = old_guidance()
    assert prompt_v13._PHASE_GUIDANCE["running"] == NEW_RUNNING
    assert {key for key in original if original[key] != prompt_v13._PHASE_GUIDANCE[key]} == {"running"}
    text = lifecycle_instructions(ACTION_ARBITER_V69_INSTRUCTIONS, observation(), payload(status="running"))
    assert text.count(NEW_RUNNING) == 1
    assert "用户明确追问仍应如实回答" in text
    assert "不承诺已安排补做" in text
    assert "已获准告知不等于IM送达" in text


def test_i12_prompt_and_receipt_remain_identical_to_frozen_i12(monkeypatch):
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i12")
    modules = {}
    for name in ("facts", "prompt"):
        path = f"gmagent/lifecycle_contract/{name}.py"
        source = subprocess.run(["git", "show", f"812172ec:{path}"], check=True,
            cwd=Path(__file__).resolve().parents[1], capture_output=True, encoding="utf-8").stdout
        module = ModuleType(f"gmagent.lifecycle_contract._frozen_i12_{name}")
        module.__package__ = "gmagent.lifecycle_contract"
        exec(compile(source, f"812172ec:{path}", "exec"), module.__dict__)
        modules[name] = module
    obs, context = observation(), payload()
    assert lifecycle_action_scope(obs, context) == modules["facts"].lifecycle_action_scope(obs, context)
    for base in (ACTION_ARBITER_V69_INSTRUCTIONS, REVISION_INSTRUCTIONS):
        assert lifecycle_instructions(base, obs, context) == modules["prompt"].lifecycle_instructions(base, obs, context)


@pytest.mark.parametrize("reply", [True, False])
def test_existing_named_work_accepts_original_reply_or_silence_with_one_call(monkeypatch, reply):
    obs, context = _named_followup()
    raw = action_raw(reply=reply)
    if reply:
        raw["interaction"]["message_draft"] = "新要求已收到。"
    decision = _parse_once(monkeypatch, obs, context, raw)
    assert decision.proposals.execution == ()
    assert (decision.proposals.interaction.message_draft if reply else decision.proposals.interaction) == (
        raw["interaction"]["message_draft"] if reply else None
    )


@pytest.mark.parametrize("followup", ["status_query", "failure_query", "result_query"])
@pytest.mark.parametrize("has_result", [False, True])
@pytest.mark.parametrize("reply", [True, False])
def test_exact_named_query_keeps_model_answer_or_silence_even_when_result_missing(
    monkeypatch, followup, has_result, reply,
):
    obs, context = _query(followup)
    envelope = context["trusted_action_facts"]["execution_envelopes"][0]
    if has_result:
        envelope["result"] = {"summary": "已有记录", "artifact_url": "artifact://real"}
    else:
        envelope.pop("result", None)
    raw = action_raw(query=True, reply=reply)
    if reply:
        raw["interaction"]["message_draft"] = "记录中的结果是已有记录。" if has_result else "目前没有结果记录。"
    decision = _parse_once(monkeypatch, obs, context, raw)
    assert (decision.proposals.interaction.message_draft if reply else decision.proposals.interaction) == (
        raw["interaction"]["message_draft"] if reply else None
    )
    assert decision.proposals.execution == ()


def test_task_and_promoted_candidate_alias_must_share_one_trusted_envelope(monkeypatch):
    obs, context = _query()
    alias = obs.context_links[0].model_copy(update={"link_type": "candidate", "link_id": "candidate-1"})
    obs = obs.model_copy(update={"context_links": [*obs.context_links, alias]})
    envelope = context["trusted_action_facts"]["execution_envelopes"][0]
    envelope["source_work_refs"].append("candidate:candidate-1")
    assert permits_lifecycle_answer(obs, context, explicit_target=True)
    decision = _parse_once(monkeypatch, obs, context, action_raw(query=True))
    assert decision.proposals.execution == ()
    assert decision.proposals.interaction.message_draft == action_raw(query=True)["interaction"]["message_draft"]
    envelope["source_work_refs"].remove("candidate:candidate-1")
    separate = deepcopy(envelope)
    separate.update(agent_task_id="separate-task", source_work_refs=["candidate:candidate-1"])
    context["trusted_action_facts"]["execution_envelopes"].append(separate)
    assert not permits_lifecycle_answer(obs, context, explicit_target=True)


@pytest.mark.parametrize("mode", ["legacy", "i12"])
def test_old_versions_keep_previous_named_reply_rejection(monkeypatch, mode):
    obs, context = _named_followup()
    decision = _parse_once(monkeypatch, obs, context, action_raw())
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", mode)
    with pytest.raises(ValueError, match="direct_answer_cannot_replace_explicit_agent_invocation"):
        validate_answer_grounding(decision, obs, context)


@pytest.mark.parametrize("invalid", ["new_work", "wrong_agent", "ambiguous", "unbound", "bad_index"])
def test_named_exemption_never_covers_new_other_or_ambiguous_work(monkeypatch, invalid):
    obs, context = _named_followup()
    decision = _parse_once(monkeypatch, obs, context, action_raw())
    if invalid == "new_work":
        delta = obs.task_deltas[0].model_copy(update={"link_type": "new_intent", "link_id": None})
        obs = obs.model_copy(update={"task_deltas": [delta]})
    elif invalid == "wrong_agent":
        context["trusted_action_facts"]["explicit_agent_refs"] = ["other-agent"]
    elif invalid == "ambiguous":
        delta = obs.task_deltas[0].model_copy(update={"link_id": "task-2"})
        obs = obs.model_copy(update={"task_deltas": [*obs.task_deltas, delta]})
    elif invalid == "unbound":
        context["trusted_action_facts"]["execution_envelopes"][0]["source_work_refs"] = ["task:other"]
    else:
        interaction = decision.proposals.interaction.model_copy(update={"source_delta_indexes": (9,)})
        decision = decision.model_copy(update={"proposals": decision.proposals.model_copy(update={"interaction": interaction})})
    with pytest.raises(ValueError, match="direct_answer_cannot_replace_explicit_agent_invocation"):
        validate_answer_grounding(decision, obs, context)


def test_realtime_answer_needs_exact_work_not_any_unrelated_runtime_envelope(monkeypatch):
    obs, context = _query()
    decision = _parse_once(monkeypatch, obs, context, action_raw(query=True))
    context["trusted_action_facts"]["explicit_agent_refs"] = []
    context["trusted_action_facts"]["execution_envelopes"][0]["source_work_refs"] = ["task:unrelated"]
    with pytest.raises(ValueError, match="realtime_query_requires_live_tool_or_agent"):
        validate_answer_grounding(decision, obs, context)
