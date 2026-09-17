"""Source-owned field constraints; no gold reset and no real invitations."""
from dataclasses import replace
import asyncio
import json

import pytest

from gmagent.group_formation.participant_operations import compile_operations
from gmagent.group_formation.participants import ParticipantEdit
from test_participant_operation_iteration import compiler, compile_, op
from test_group_formation_participants import setup
from test_participant_name_contracts import seed


@pytest.mark.parametrize("shape", ["omitted", "count", "members", "query"])
def test_other_fields_are_constraints_not_human_count(compiler, shape):
    text = "真人上限改成四个，其他都别动"
    operations = [op("count", "真人上限改成四个", target="human", mode="max", value=4)]
    if shape != "omitted":
        operations.append(op(shape, "其他都别动", target=None if shape == "query" else "human",
                             mode="status" if shape == "query" else "keep"))
    edit = compile_(compiler, text, operations)
    assert edit.action == "edit" and edit.max_humans == 4
    assert not edit.add_references and not edit.remove_references and edit.target_humans is None


@pytest.mark.parametrize("shape", ["omitted", "keep", "max"])
def test_reaffirmed_ceiling_is_not_target_or_roster(compiler, shape):
    compiler[1].max_humans = 4
    text = "只把Agent的人数限制撤掉，真人四位的线照旧"
    operations = [op("count", "只把Agent的人数限制撤掉", target="agent", mode="clear")]
    if shape != "omitted":
        operations.append(op("count", "真人四位的线照旧", target="human", mode=shape, value=4))
    edit = compile_(compiler, text, operations)
    assert edit.action == "edit" and edit.max_agents == 8
    assert edit.clear_limits == ["target_agents"] and edit.max_humans is None and edit.target_humans is None


def test_false_reaffirmation_cannot_be_omitted(compiler):
    compiler[1].max_humans = 5
    edit = compile_(compiler, "Agent上限改成四个，真人四位的线照旧",
        [op("count", "Agent上限改成四个", target="agent", mode="max", value=4)])
    assert edit.action == "clarify" and edit.max_agents is None
    assert edit.semantic_metrics.get("constraintField") == "max_humans"


def test_constraint_survives_model_omission_and_action_order(compiler):
    compiler[1].max_humans = 4
    for operations in ([op("count", "真人上限改成五个", target="human", mode="max", value=5)],):
        edit = compile_(compiler, "真人上限保持不变，真人上限改成五个", operations)
        assert edit.action == "clarify" and edit.max_humans is None


@pytest.mark.parametrize("text", [
    "真人上限改成四个，其他都别动",
    "只把真人上限调到四位，其余保持不变",
])
def test_implicit_target_clear_is_also_guarded(setup, text):
    service, context, groups = setup
    prior = seed(service, context)
    prior = service.apply(replace(context, text="真人总共五位", message_id="target-five"),
        ParticipantEdit(action="edit", target_humans=5, max_humans=6))
    before = prior.model_dump()
    current = replace(context, text=text, message_id="guarded-shrink")
    result = service.apply(current, ParticipantEdit(action="edit", max_humans=4),
        draft_id=prior.id, expected_revision=prior.revision)
    saved = service.repository.load(context).model_dump()
    # GF-06: reject all business edits, but retain a non-executable blocker.
    allowed = {"revision", "issues", "routing_trace", "pending_questions", "pending_requirements", "source_message_ids", "status"}
    assert {k for k in before if before[k] != saved[k]} <= allowed
    assert saved["max_humans"] == 6 and saved["target_humans"] == 5
    assert result.status == "needs_input" and "目标" in result.issues[0] and not groups
    assert len(result.pending_requirements) == 1


def test_valid_change_then_chat_then_next_change_consumes_actual_state(setup):
    service, context, groups = setup
    prior = seed(service, context)
    for n, text, operations in [
        (1, "真人上限改成四个，其他都别动", [op("count", "真人上限改成四个", target="human", mode="max", value=4),
            op("count", "其他都别动", target="human", mode="keep")]),
        (2, "群名改为发布协作，真人上限保持不变", [op("set", "群名改为发布协作", target="name", value="发布协作")]),
    ]:
        if n == 2:
            chat = replace(context, text="中午吃点啥", message_id="chat")
            assert not service.claims(chat)
            assert service.repository.load(chat).model_dump() == prior.model_dump()
        current = replace(context, text=text, message_id=f"guard-{n}")
        edit, mode = compile_operations(dict(route="related", draft=1, ask=None, ops=operations),
            current, [prior], service.resolver)
        assert edit.action == "edit"
        saved = service.apply(current, edit, mode, expected_revision=prior.revision, draft_id=prior.id)
        prior = service.repository.load(context)
        assert prior.model_dump() == saved.model_dump()
        assert prior.max_humans == 4 and prior.purpose == "讨论产品发布会"
        assert {p.directory_id for p in prior.participants} == {"owner", "supply", "finance"}
    assert prior.display_name == "发布协作" and not groups


@pytest.mark.parametrize("prefix", ["如果", "同事说", "假设"])
def test_nonassertive_constraint_does_not_authorize_edit(compiler, prefix):
    text = prefix + "真人上限改成四个，其他都别动"
    edit = compile_(compiler, text, [op("count", "真人上限改成四个", target="human", mode="max", value=4)])
    assert edit.action == "clarify"


def test_title_containing_guard_words_is_data(compiler):
    text = "群名叫「真人上限保持不变」，真人上限改成四个"
    edit = compile_(compiler, text, [op("set", "群名叫「真人上限保持不变」", target="name", value="真人上限保持不变"),
        op("count", "真人上限改成四个", target="human", mode="max", value=4)])
    assert edit.action == "edit" and edit.max_humans == 4


def test_invalid_sibling_cannot_be_discarded_as_constraint(compiler):
    text = "真人上限改成四个，其他都别动"
    edit = compile_(compiler, text, [op("count", "真人上限改成四个", target="human", mode="max", value=4),
        op("count", "其他都别动", target="human", mode="exact", value=3)])
    assert edit.action == "clarify" and edit.max_humans is None


def test_state_conflict_does_not_pay_for_a_useless_reread(compiler):
    from gmagent.group_formation.participant_semantic_retry import bounded_typed_proposal
    context, draft, resolver = compiler
    draft.max_humans = 5
    context = replace(context, text="群名改为评审室，真人四位的线照旧")
    calls = []
    async def caller(payload, **kwargs):
        calls.append(payload)
        return kwargs["parse_output"](json.dumps({"route": "related", "draft": 1, "ask": None,
            "actions": [{"kind": "name", "value": "评审室", "evidence": "群名改为评审室"}]})), {}
    proposal, meta = asyncio.run(bounded_typed_proposal({"text": context.text}, caller=caller,
        compile_proposal=lambda p: compile_operations(p, context, [draft], resolver),
        model="synthetic", timeout=1, budget=256, repair=True))
    assert len(calls) == 1 and len(meta["semanticAttempts"]) == 1
    assert meta["semanticAttempts"][0]["constraintField"] == "max_humans"


def test_explicit_keep_name_suppresses_optional_default_rename(setup):
    service, context, groups = setup
    prior = service.apply(context, ParticipantEdit(action="start", purpose="原用途", add_references=["韩舟"]))
    # Obtain a genuine default-name draft, not a reset on every test turn.
    def default_name(draft):
        draft.display_name, draft.name_source = "新建协作群", "default"
        return draft
    prior = service.repository.mutate(replace(context, message_id="legacy-default"), default_name)
    current = replace(context, text="用途改为采购讨论，群名保持不变", message_id="purpose-with-name-guard")
    result = service.apply(current, ParticipantEdit(action="edit", purpose="采购讨论"),
        draft_id=prior.id, expected_revision=prior.revision)
    assert result.purpose == "采购讨论" and result.display_name == "新建协作群"
    assert result.name_source == "default" and service.repository.load(context) == result and not groups


@pytest.mark.parametrize("label,field", [("群名", "display_name"), ("用途", "purpose"),
    ("真人名单", "human_roster"), ("Agent名单", "agent_roster"),
    ("真人目标", "target_humans"), ("Agent目标", "target_agents"), ("总成员目标", "target_total_members"),
    ("真人上限", "max_humans"), ("Agent上限", "max_agents"), ("总成员上限", "max_total_members")])
def test_each_explicit_field_keeps_its_own_scope(label, field):
    from gmagent.group_formation.participant_field_constraints import source_guards
    guards = source_guards(label + "保持不变")
    assert len(guards) == 1 and guards[0].fields == {field}


def test_runtime_guard_rolls_back_business_edits_and_records_blocker_receipt(setup):
    service, context, groups = setup
    prior = seed(service, context)
    current = replace(context, text="真人名单保持不变，把杜妍拉上并建群", message_id="guard-receipt")
    edit = ParticipantEdit(action="edit", add_references=["杜妍"], confirm_after_edit=True)
    result = service.apply(current, edit, draft_id=prior.id, expected_revision=prior.revision)
    assert result.references == prior.references and result.participants == prior.participants and not groups
    assert service.repository.load(context) == result
    assert service.repository.load_receipt(current, current.message_id) == result
    assert result.pending_requirements and result.external_group_id is None
    assert result.status == "needs_input"
    with pytest.raises(ValueError, match="draft_revision_conflict"):
        service.apply(replace(current, message_id="stale-guard"), edit,
            draft_id=prior.id, expected_revision=prior.revision - 1)


def test_new_dataset_offline_consumes_previous_state():
    from scripts.evaluate_participant_conversations import load_scenarios, evaluate_conversations, ROOT
    # v1's complete-readonly conflict oracle omitted GF-06; retain v1 evidence,
    # and use the separately versioned, explicitly annotated blocker contract.
    _, scenarios = load_scenarios(ROOT / "group_formation_eval/conversations_field_constraints_20260913_v2.json")
    report = asyncio.run(evaluate_conversations(scenarios))
    assert report["passed"] and report["summary"]["passedTurns"] == 38
    assert report["providerMode"] == "offline" and not report["productionReadinessEvidence"]


@pytest.mark.parametrize("protocol", ["legacy", "typed_repair"])
@pytest.mark.parametrize("guarded", [False, True])
def test_guard_guidance_is_local_not_a_global_prompt_rewrite(setup, monkeypatch, protocol, guarded):
    from gmagent.group_formation.participant_operations import OPERATION_PROMPT
    from gmagent.group_formation.participant_typed_protocol import TYPED_PROMPT
    from gmagent.group_formation.participant_field_constraints import FIELD_GUARD_PROMPT
    service, context, groups = setup
    prior = seed(service, context)
    calls = []
    async def caller(payload, **kwargs):
        calls.append((payload, kwargs))
        actions = [{"kind": "name", "value": "评审室", "evidence": "群名改为评审室"}]
        operations = [op("set", "群名改为评审室", target="name", value="评审室")]
        raw = {"route": "related", "draft": 1, "ask": None,
               **({"ops": operations} if protocol == "legacy" else {"actions": actions})}
        return kwargs["parse_output"](json.dumps(raw)), {}
    monkeypatch.setenv("GM_PARTICIPANT_OPERATION_PROTOCOL", protocol)
    monkeypatch.setattr("gmagent.group_formation.participants.run_structured_skill", caller)
    text = "群名改为评审室" + ("，真人名单保持不变" if guarded else "")
    edit, _ = asyncio.run(service.interpret(replace(context, text=text), prior, route_candidates=[prior]))
    base = OPERATION_PROMPT if protocol == "legacy" else TYPED_PROMPT
    assert edit.display_name == "评审室" and len(calls) == 1 and not groups
    payload, kwargs = calls[0]
    assert kwargs["instructions"] == base + (FIELD_GUARD_PROMPT if guarded else "")
    assert bool(payload.get("fieldGuards")) == guarded
    assert len(FIELD_GUARD_PROMPT) <= 128 and kwargs["max_output_tokens"] == 1024
