"""I1.4 fact identity and reply freedom; no offline claim of model accuracy."""
from copy import deepcopy

import pytest

from gmagent.intent_v65.action_arbiter_prompt_v65 import ACTION_ARBITER_V69_INSTRUCTIONS
from gmagent.intent_v65.action_revision_v65 import INSTRUCTIONS as REVISION_INSTRUCTIONS
from gmagent.lifecycle_contract.facts import lifecycle_action_scope
from gmagent.lifecycle_contract.prompt import lifecycle_instructions
from gmagent.lifecycle_contract import prompt_v13, prompt_v14
from test_i12_lifecycle_action_contract import action_raw, observation, payload
from test_i13_lifecycle_contract import _named_followup, _parse_once, _query


@pytest.fixture(autouse=True)
def flags(monkeypatch):
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i14")
    monkeypatch.setenv("GM_AGENT_ONESHOT_ENTRY_VERSION", "legacy")
    monkeypatch.setenv("GM_AGENT_ACTION_WIRE_VERSION", "6.9")


def receipt(context):
    return lifecycle_action_scope(observation(), context)["execution_receipts"][0]


def test_pending_requirements_do_not_change_the_executor_boundary():
    context = payload(status="running")
    envelope = context["trusted_action_facts"]["execution_envelopes"][0]
    envelope["execution_id"] = "execution-original"
    first = receipt(context)
    envelope.update(source_update_sync="not_applied", pending_source_revision=2)
    second = receipt(context)
    envelope["pending_source_revision"] = 13
    third = receipt(context)
    assert first["update_boundary"] == second["update_boundary"] == third["update_boundary"]
    assert first["source_update_mode"] != second["source_update_mode"]
    assert second["pending_source_revision"] == 2 and third["pending_source_revision"] == 13
    assert "already_notified" not in first["update_boundary"]


@pytest.mark.parametrize("change", ["execution", "agent_task", "failed"])
def test_real_execution_changes_remain_visible(change):
    context = payload(status="running")
    envelope = context["trusted_action_facts"]["execution_envelopes"][0]
    envelope["execution_id"] = "execution-original"
    before = receipt(context)["update_boundary"]
    if change == "execution":
        envelope["execution_id"] = "execution-next"
    elif change == "agent_task":
        envelope["agent_task_id"] = "agent-task-next"
    else:
        envelope["status"] = "failed"
    after = receipt(context)
    if change == "failed":
        assert "update_boundary" not in after and after["execution_phase"] == "failed"
    else:
        assert after["update_boundary"] != before


def test_no_observation_or_source_history_is_changed():
    obs, context = observation(), payload(status="running")
    context["recent_interventions"] = [{"message_draft": "已记录，但还没有应用。"}]
    before = deepcopy(context)
    original = obs.model_dump(mode="json")
    lifecycle_action_scope(obs, context)
    lifecycle_instructions(ACTION_ARBITER_V69_INSTRUCTIONS, obs, context)
    assert context == before and obs.model_dump(mode="json") == original


@pytest.mark.parametrize("base", [ACTION_ARBITER_V69_INSTRUCTIONS, REVISION_INSTRUCTIONS], ids=["arbiter", "revision"])
def test_first_and_revision_have_one_running_boundary_contract(base):
    text = lifecycle_instructions(base, observation(), payload(status="running"))
    assert text.count(prompt_v14.RUNNING_GUIDANCE) == 1
    assert prompt_v13._PHASE_GUIDANCE["running"] not in text
    assert "用户明确问收到/应用了吗，仍应正面回答" in text
    assert "不承诺最终交付必含新增要求" in text
    assert "不逐条重报限制或索要确认" in text
    assert "应一次简短 direct_answer 说明要求可记录但尚未应用" in text


@pytest.mark.parametrize("reply", [True, False])
def test_model_still_chooses_reply_or_silence_without_backend_rewriting(monkeypatch, reply):
    obs, context = _named_followup()
    decision = _parse_once(monkeypatch, obs, context, action_raw(reply=reply))
    expected = action_raw(reply=reply)["interaction"]
    assert (decision.proposals.interaction.message_draft if reply else decision.proposals.interaction) == (
        expected["message_draft"] if expected else None
    )


@pytest.mark.parametrize("followup", ["status_query", "failure_query", "result_query"])
def test_exact_followup_answer_is_still_eligible(monkeypatch, followup):
    obs, context = _query(followup)
    decision = _parse_once(monkeypatch, obs, context, action_raw(query=True))
    assert decision.proposals.interaction.message_draft == action_raw(query=True)["interaction"]["message_draft"]


def test_i13_control_keeps_old_receipt_and_running_prompt(monkeypatch):
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i13")
    context = payload(status="running")
    assert "update_boundary" not in receipt(context)
    text = lifecycle_instructions(ACTION_ARBITER_V69_INSTRUCTIONS, observation(), context)
    assert prompt_v13._PHASE_GUIDANCE["running"] in text
    assert prompt_v14.RUNNING_GUIDANCE not in text


@pytest.mark.parametrize("status", ["ready_to_dispatch", "completed", "failed", "cancelled", "unknown"])
def test_nonrunning_contract_keeps_i13_facts_and_only_changes_start_policy(monkeypatch, status):
    from gmagent.intent_v65.action_start_policy import instructions as start_instructions
    obs, context = observation(), payload(status=status)
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i13")
    prior = lifecycle_action_scope(obs, context)
    prior_text = lifecycle_instructions(ACTION_ARBITER_V69_INSTRUCTIONS, obs, context)
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i14")
    current = lifecycle_action_scope(obs, context)
    assert current == {**prior, "version": "i14"}
    # I14r2 explicitly changes the common start policy, not lifecycle handling.
    assert lifecycle_instructions(ACTION_ARBITER_V69_INSTRUCTIONS, obs, context) == start_instructions(prior_text)
