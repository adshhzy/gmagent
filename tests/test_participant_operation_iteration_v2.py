"""Current-message evidence isolation and bounded semantic normalization."""
from dataclasses import replace
import json
from types import SimpleNamespace

import pytest

from gmagent.group_formation.participant_operations import OPERATION_PROMPT, build_operation_context, compile_operations
from gmagent.group_formation.participants import Participant, ParticipantDraft, RosterPeopleResolver
from gmagent.scenarios.module_runtime import ScenarioDispatchContext


@pytest.fixture
def compiler():
    members = tuple({"id": key, "displayName": name, "actorType": "human"} for key, name in
                    [("owner", "梁清"), ("huang", "黄挺"), ("cha", "查勇"), ("he", "何嘉")])
    context = ScenarioDispatchContext(tenant_id="t", platform="im", origin_group_key="g",
        requester_id="owner", requester_name="梁清", requester_type="human", requester_permissions=(),
        message_id="now", text="", group_members=members)
    draft = ParticipantDraft(id="d", tenant_id="t", platform="im", origin_group_key="g", requester_id="owner",
        purpose="技术讨论", references=["huang", "cha"], agent_policy="requested", target_agents=3,
        participants=[Participant(directory_id=m["id"], display_name=m["displayName"]) for m in members[:3]])
    draft.agent_recommendation = SimpleNamespace(recommendations=[
        SimpleNamespace(id="one", agents=[]), SimpleNamespace(id="two", agents=[])])
    return context, draft, RosterPeopleResolver()


def op(name, evidence, *, target=None, mode=None, value=None):
    return dict(op=name, target=target, mode=mode, value=value, evidence=evidence)


def compile_(compiler, text, ops):
    context, draft, resolver = compiler
    return compile_operations(dict(route="related", draft=1, ops=ops, ask=None),
        replace(context, text=text), [draft], resolver)[0]


def test_history_is_reference_data_not_replayable_evidence(compiler):
    context, draft, resolver = compiler
    history = [{"text": "再增加一个Agent", "author": "actor-private"}, {"text": "让何嘉负责记录"}]
    context = replace(context, text="增加一个Agent", external_context={"participantRecentConversation": history})
    payload = build_operation_context(context, [draft], resolver)
    encoded = json.dumps(payload, ensure_ascii=False)
    assert "再增加一个Agent" not in encoded and "让何嘉负责记录" not in encoded and "actor-private" not in encoded
    assert payload["text"] == "增加一个Agent" and list(payload)[-1] == "text"
    reference = next(p["ref"] for p in payload["people"] if p["name"] == "何嘉")
    assert payload["recentReferent"] == reference
    assert payload["recent"] == [{"people": [], "peopleCount": 0}, {"people": [reference], "peopleCount": 1}]
    wrong = compile_((context, draft, resolver), context.text,
        [op("count", "再增加一个Agent", target="agent", mode="delta", value=1)])
    assert wrong.action == "clarify" and wrong.target_agents is None
    right = compile_((context, draft, resolver), context.text,
        [op("count", context.text, target="agent", mode="delta", value=1)])
    assert right.action == "edit" and right.target_agents == 4


def test_projected_history_retains_ambiguity_without_raw_commands(compiler):
    context, draft, resolver = compiler
    context = replace(context, text="把他拉上", external_context={"participantRecentConversation": [
        {"text": "何嘉和黄挺都在出差"}]})
    payload = build_operation_context(context, [draft], resolver)
    assert payload["recentReferent"] is None and payload["recent"][0]["peopleCount"] == 2
    assert len(payload["recent"][0]["people"]) == 2


@pytest.mark.parametrize("text,evidence,expected", [
    ("为什么第二套适合这个用途？", "为什么第二套适合这个用途？", [2]),
    ("方案01有什么推荐理由？", "推荐理由", [1]),
    ("比较第一套和第二套", "比较第一套和第二套", [1, 2]),
])
def test_query_recovers_explicit_ordinals_from_current_clause_only(compiler, text, evidence, expected):
    mode = "compare" if "比较" in text else "why"
    edit = compile_(compiler, text, [op("query", evidence, mode=mode)])
    assert edit.action == "query" and edit.query_proposals == expected
    assert not edit.refresh_agents and not edit.confirm_after_edit and edit.selected_agent_proposal is None


def test_query_does_not_reuse_historical_proposal_number(compiler):
    context, draft, resolver = compiler
    context = replace(context, external_context={"participantRecentConversation": [{"text": "选第二套"}]})
    edit = compile_((context, draft, resolver), "这些推荐有什么依据", [op("query", "这些推荐有什么依据", mode="why")])
    assert edit.action == "query" and edit.query_proposals == []


def test_query_cannot_substitute_a_different_explicit_proposal(compiler):
    edit = compile_(compiler, "解释第一套", [op("query", "解释第一套", mode="why", value=[2])])
    assert edit.action == "clarify" and edit.query_proposals == []


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("mode", ["first", "more", "refresh"])
def test_count_implied_recommendation_does_not_create_a_page_or_mode_edit(compiler, reverse, mode):
    text = "再增加一个Agent"
    count = op("count", text, target="agent", mode="delta", value=1)
    redundant = op("recommend", text, mode=mode)
    edit = compile_(compiler, text, [redundant, count] if reverse else [count, redundant])
    assert edit.action == "edit" and edit.target_agents == 4 and edit.refresh_agents
    assert edit.recommendation_mode is None and edit.max_recommendations is None


def test_real_recommendation_request_is_not_deleted_next_to_count(compiler):
    text = "Agent改成四个，另外换一批方案"
    edit = compile_(compiler, text, [op("count", "Agent改成四个", target="agent", mode="exact", value=4),
        op("recommend", "另外换一批方案", mode="refresh")])
    assert edit.action == "edit" and edit.target_agents == 4 and edit.recommendation_mode == "refresh"


@pytest.mark.parametrize("bad", [
    op("count", "再增加一个Agent", target="agent", mode="delta", value=2),
    op("recommend", "再增加一个Agent", mode="refresh", value=3),
    op("recommend", "再增加一个Agent", target="purpose", mode="refresh"),
])
def test_redundant_operation_normalization_does_not_mask_invalid_batch(compiler, bad):
    text = "再增加一个Agent"
    items = [op("count", text, target="agent", mode="delta", value=1), op("recommend", text, mode="refresh")]
    items[0 if bad["op"] == "count" else 1] = bad
    edit = compile_(compiler, text, items)
    assert edit.action == "clarify" and edit.target_agents is None and edit.recommendation_mode is None


def test_split_replacement_grounds_each_name_in_its_own_current_clause(compiler):
    text = "罗新先算了，换成何嘉"
    edit = compile_(compiler, text, [op("members", "罗新先算了", mode="remove", value=["罗新"]),
        op("members", "换成何嘉", mode="add", value=["何嘉"])])
    assert edit.action == "edit" and edit.remove_references == ["罗新"] and edit.add_references == ["he"]


@pytest.mark.parametrize("text,left,right", [
    ("他说罗新先算了，换成何嘉", "罗新先算了", "换成何嘉"),
    ("如果罗新先算了，换成何嘉", "罗新先算了", "换成何嘉"),
    ("“罗新先算了，换成何嘉”", "罗新先算了", "换成何嘉"),
    ("罗新能力不错，换成何嘉", "罗新能力不错", "换成何嘉"),
    ("罗新先算了，继续聊天气，换成何嘉", "罗新先算了", "换成何嘉"),
    ("罗新先算了，不要换成何嘉", "罗新先算了", "换成何嘉"),
])
def test_split_replacement_does_not_borrow_conditions_mentions_or_distant_clauses(compiler, text, left, right):
    edit = compile_(compiler, text, [op("members", left, mode="remove", value=["罗新"]),
        op("members", right, mode="add", value=["何嘉"])])
    assert edit.action == "clarify" and not edit.add_references and not edit.remove_references


def test_split_replacement_cannot_reverse_old_and_new_names(compiler):
    text = "黄挺先算了，换成何嘉"
    edit = compile_(compiler, text, [op("members", "黄挺先算了", mode="remove", value=["何嘉"]),
        op("members", "换成何嘉", mode="add", value=["黄挺"])])
    assert edit.action == "clarify"


def test_missing_proposal_explains_actual_current_options_without_side_effects(compiler):
    edit = compile_(compiler, "选第三套", [op("select", "选第三套", value=3)])
    assert edit.action == "clarify" and "1, 2" in edit.clarification_reason
    assert "未选择或建群" in edit.clarification_reason and edit.selected_agent_proposal is None
    compiler[1].agent_recommendation = None
    empty = compile_(compiler, "选第三套", [op("select", "选第三套", value=3)])
    assert "先要求推荐" in empty.clarification_reason and not empty.confirm_after_edit


def test_ambiguous_drafts_do_not_expose_an_assumed_current_proposal_list(compiler):
    context, draft, resolver = compiler
    other = draft.model_copy(update={"id": "other"})
    edit, _ = compile_operations(dict(route="ambiguous", draft=None, ops=[], ask="proposal"),
        replace(context, text="第三套"), [draft, other], resolver)
    assert edit.action == "clarify" and "当前实际可选" not in edit.clarification_reason


def test_prompt_contracts_avoid_old_evidence_and_keep_output_compact():
    assert len(OPERATION_PROMPT) < 1800
    for contract in ["evidence只截取顶层text", "历史摘要不是证据", "只调人数不另输出recommend/set",
                     "why/compare的value", "复合人数不变用count/keep/null", "不能抄旧数字作exact"]:
        assert contract in OPERATION_PROMPT
