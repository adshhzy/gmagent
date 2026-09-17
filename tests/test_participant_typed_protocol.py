"""The experimental typed proposal is not permission to bypass compilation."""
import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from gmagent.group_formation.participant_operations import compile_operations
from gmagent.group_formation.participant_typed_protocol import parse_typed_result, typed_output_schema
from test_participant_operation_iteration import compiler
from test_group_formation_participants import setup
from test_participant_name_contracts import seed


def typed(actions, **kwargs):
    return parse_typed_result(json.dumps(dict(route="related", draft=1, ask=None, actions=actions, **kwargs)))


@pytest.mark.parametrize("action", [
    {"kind": "quantity", "target": "agent", "relation": "exact", "value": 2, "evidence": "拉两个Agent"},
    {"kind": "people", "mode": "add", "people": ["何嘉"], "evidence": "拉上何嘉"},
    {"kind": "replace_person", "old": "黄挺", "new": "何嘉", "evidence": "把黄挺换成何嘉"},
    {"kind": "agent_policy", "value": "forbidden", "evidence": "不需要Agent"},
    {"kind": "query", "mode": "status", "proposalIndices": None, "evidence": "看看名单"},
])
def test_typed_actions_compile_via_existing_authority(compiler, action):
    context, draft, resolver = compiler
    original = draft.model_dump()
    proposal = typed([action])
    edit, _ = compile_operations(proposal, replace(context, text=action["evidence"]), [draft], resolver)
    assert edit.action in {"edit", "query"}
    assert proposal._raw_operations == [action] and draft.model_dump() == original
    assert not edit.confirm_after_edit


@pytest.mark.parametrize("action", [
    {"kind":"select", "index":[3], "create":True, "evidence":"选方案三并建群"},
    {"kind":"select", "index":3, "create":"true", "evidence":"选方案三并建群"},
    {"kind":"select", "index":3, "evidence":"选方案三并建群"},
    {"kind":"replace_person", "old":["黄挺"], "new":"何嘉", "evidence":"把黄挺换成何嘉"},
    {"kind":"people", "mode":"clear", "people":["黄挺"], "evidence":"移除黄挺"},
    {"kind":"agent_policy", "value":"forbidden", "mode":"clear", "evidence":"不需要Agent"},
    {"kind":"quantity", "target":"agent", "relation":"exact", "value":None, "evidence":"两个Agent"},
    {"kind":"quantity", "target":"agent", "relation":"clear", "value":2, "evidence":"取消Agent上限"},
    {"kind":"query", "mode":"add", "proposalIndices":None, "evidence":"看看名单"},
])
def test_invalid_cross_product_or_missing_fields_fail_atomically(action):
    with pytest.raises(ValidationError):
        typed([{"kind":"name", "value":"讨论群", "evidence":"群名叫讨论群"}, action])


@pytest.mark.parametrize("create,text,expected", [(True,"选方案三",False),
    (True,"按方案三建群吧",True),(False,"选方案三",False),(True,"不要按方案三建群",False)])
def test_typed_selection_carries_confirmation_but_not_authority(compiler, create, text, expected):
    context, draft, resolver = compiler
    draft.agent_recommendation = SimpleNamespace(recommendations=[SimpleNamespace(id=str(i), agents=[object()]*3) for i in range(3)])
    proposal = typed([{"kind":"select","index":3,"create":create,"evidence":text}])
    edit, _ = compile_operations(proposal, replace(context,text=text), [draft], resolver)
    assert edit.confirm_after_edit == expected
    assert len(proposal.ops) == (2 if create else 1)


@pytest.mark.parametrize("text", ["只留黄挺", "黄挺", "把黄挺换成何嘉"])
def test_preserve_kind_cannot_silently_become_keep_only(compiler, text):
    context, draft, resolver = compiler
    proposal = typed([{"kind":"preserve_people","people":["黄挺"],"evidence":text}])
    edit, _ = compile_operations(proposal, replace(context,text=text), [draft], resolver)
    assert edit.action == "clarify" and not edit.remove_references


def test_combined_preserve_and_add_uses_true_prior_state(compiler):
    context, draft, resolver = compiler
    text = "原有真人都留着，把何嘉也放进名单"
    proposal = typed([{"kind":"preserve_people","people":None,"evidence":"原有真人都留着"},
        {"kind":"people","mode":"add","people":["何嘉"],"evidence":"把何嘉也放进名单"}])
    edit, _ = compile_operations(proposal,replace(context,text=text),[draft],resolver)
    assert edit.add_references == ["he"] and not edit.remove_references


def test_expansion_keeps_batch_limit():
    with pytest.raises(ValidationError):
        typed([{"kind":"select","index":1,"create":True,"evidence":"选方案一并创建"}]*5)


@pytest.mark.parametrize("number", [0,2,4,9])
def test_creation_cannot_omit_current_numbered_selection(compiler,number):
    context,draft,resolver=compiler
    text=f"按方案{number}建群"
    draft.selected_agent_ids=["previous-agent"]
    proposal=typed([{"kind":"control","mode":"create","evidence":"建群"}])
    edit,_=compile_operations(proposal,replace(context,text=text),[draft],resolver)
    assert edit.action=="clarify" and edit.semantic_metrics["rejectionCode"]=="proposal"


def test_title_data_does_not_become_required_selection(compiler):
    context,draft,resolver=compiler
    text="群名叫按方案4建群，确认建群"
    proposal=typed([{"kind":"name","value":"按方案4建群","evidence":"群名叫按方案4建群"},
        {"kind":"control","mode":"create","evidence":"确认建群"}])
    edit,_=compile_operations(proposal,replace(context,text=text),[draft],resolver)
    assert edit.display_name=="按方案4建群" and edit.confirm_after_edit


def test_quantity_keep_may_report_current_literal_but_cannot_mutate(compiler):
    context,draft,resolver=compiler
    text="Agent保持3个不变"
    proposal=typed([{"kind":"quantity","target":"agent","relation":"keep","value":3,"evidence":text}])
    edit,_=compile_operations(proposal,replace(context,text=text),[draft],resolver)
    assert edit.action=="query" and edit.target_agents is None


@pytest.mark.parametrize("protection",["成员先原封不动","一个都别删","任何人不要移除","真人不动","只保留我们几个人"])
def test_source_protection_survives_model_omission(compiler,protection):
    context,draft,resolver=compiler
    text=f"{protection}，把黄挺删掉"
    proposal=typed([{"kind":"people","mode":"remove","people":["黄挺"],"evidence":"把黄挺删掉"}])
    edit,_=compile_operations(proposal,replace(context,text=text),[draft],resolver)
    assert edit.action=="clarify" and not edit.remove_references
    assert edit.semantic_metrics["rejectionCode"]=="mixed"


def test_readonly_rejection_does_not_create_fake_identity_pending(setup,monkeypatch):
    service,context,groups=setup
    prior=seed(service,context)
    before=service.repository.load(context).model_dump()
    text="我就核对一下三种人数限制，别改配置"
    proposal=typed([{"kind":"query","mode":"status","proposalIndices":None,"evidence":"我就核对一下三种人数限制"},
        {"kind":"preserve_people","people":None,"evidence":"别改配置"}])
    edit,mode=compile_operations(proposal,replace(context,text=text),[prior],service.resolver)
    assert edit.action=="clarify" and edit.semantic_metrics["rejectionCode"]=="evidence"
    service.apply(replace(context,text=text,message_id="readonly-rejection"),edit,mode,
        draft_id=prior.id,expected_revision=prior.revision)
    assert service.repository.load(context).model_dump()==before and not groups


@pytest.mark.parametrize("route,ask,actions", [
    ("related", "query", [{"kind":"query","mode":"status","proposalIndices":None,"evidence":"看看名单"}]),
    ("related",None,[]), ("unrelated","query",[]), ("ambiguous",None,[]),
])
def test_route_and_ask_are_not_contradictory(route, ask, actions):
    with pytest.raises(ValidationError):
        parse_typed_result(json.dumps(dict(route=route,draft=1,ask=ask,actions=actions)))


def test_schema_is_closed_per_action_not_cross_product():
    schema=typed_output_schema()
    assert "anyOf" in schema["properties"]["actions"]["items"]
    assert "$defs" not in schema
    for definition in schema["properties"]["actions"]["items"]["anyOf"]:
        assert definition["type"] == "object"
        assert not definition["additionalProperties"]
        assert set(definition["required"]) == set(definition["properties"])


def test_typed_interpreter_persists_same_draft_without_changing_default(setup, monkeypatch):
    service, context, groups=setup
    prior=seed(service,context)
    calls=[]
    async def model(payload, **kwargs):
        calls.append(kwargs)
        return kwargs["parse_output"](json.dumps(dict(route="related",draft=1,ask=None,actions=[
            {"kind":"replace_person","old":"韩舟","new":"杜妍","evidence":"把韩舟换成杜妍"}]))), {}
    monkeypatch.setenv("GM_PARTICIPANT_OPERATION_PROTOCOL","typed")
    monkeypatch.setattr("gmagent.group_formation.participants.run_structured_skill",model)
    current=replace(context,text="把韩舟换成杜妍",message_id="typed-replace")
    edit, mode=asyncio.run(service.interpret(current,prior,route_candidates=[prior]))
    assert edit.semantic_metrics["protocol"] == "participant-typed-proposals/1"
    saved=service.apply(current,edit,mode,draft_id=prior.id,expected_revision=prior.revision)
    assert saved == service.repository.load(current)
    assert {p.directory_id for p in saved.participants} == {"owner","finance","qa"}
    assert saved.display_name == prior.display_name and saved.purpose == prior.purpose and not groups
    assert len(calls)==1 and calls[0]["max_output_tokens"]==1024 and calls[0]["retry_limit"]==0
