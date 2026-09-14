"""Frozen-trajectory compiler repairs, including negative authorization pairs."""
from dataclasses import replace
from types import SimpleNamespace

import pytest

from formation_contract_assertions import assert_no_execution

from gmagent.group_formation.participant_operations import OPERATION_PROMPT, build_operation_context, compile_operations
from gmagent.group_formation.participants import Participant, ParticipantDraft, RosterPeopleResolver
from gmagent.scenarios.module_runtime import ScenarioDispatchContext


@pytest.fixture
def compiler():
    members = tuple({"id": key, "displayName": name, "actorType": "human"} for key, name in
                    [("owner", "梁清"), ("huang", "黄挺"), ("cha", "查勇"), ("he", "何嘉")])
    context = ScenarioDispatchContext(tenant_id="t", platform="im", origin_group_key="g",
        requester_id="owner", requester_name="梁清", requester_type="human",
        requester_permissions=(), message_id="m", text="", group_members=members)
    draft = ParticipantDraft(id="d", tenant_id="t", platform="im", origin_group_key="g",
        requester_id="owner", purpose="分析", references=["huang", "cha"], agent_policy="requested",
        target_agents=3, participants=[Participant(directory_id=m["id"], display_name=m["displayName"])
                                     for m in members[:3]])
    return context, draft, RosterPeopleResolver()


def op(name, evidence, *, target=None, mode=None, value=None):
    return dict(op=name, target=target, mode=mode, value=value, evidence=evidence)


def compile_(compiler, text, operations):
    context, draft, resolver = compiler
    return compile_operations(dict(route="related", draft=1, ops=operations, ask=None),
                              replace(context, text=text), [draft], resolver)[0]


@pytest.mark.parametrize("text", ["Agent就配两个", "Agent先用两个", "Agent就两个", "Agent还是两个",
                                  "拉两个合适的Agent", "给一些两个Agent的方案", "我的意思是总共要2个Agent",
                                  "Agent总共要2个"])
def test_colloquial_exact_assignment_is_not_only_agent_presence(compiler, text):
    edit = compile_(compiler, text, [op("count", text, target="agent", mode="exact", value=2)])
    assert edit.action == "edit" and edit.target_agents == 2 and edit.refresh_agents
    assert edit.max_agents is None  # Exact goals do not lower an existing cap.


@pytest.mark.parametrize("text,evidence", [("Agent别超过四个", "别超过四个"),
    ("我说的是Agent上限，调成4个", "调成4个"), ("我说的是Agent上限，调成4个", "Agent上限，调成4个")])
def test_limit_is_grounded_across_an_explicit_adjacent_topic(compiler, text, evidence):
    edit = compile_(compiler, text, [op("count", evidence, target="agent", mode="max", value=4)])
    assert edit.action == "edit" and edit.max_agents == 4 and edit.target_agents is None


@pytest.mark.parametrize("text,mode,value", [("再拉两个Agent", "exact", 2),
    ("Agent不要配两个", "exact", 2), ("Agent别超过两个", "exact", 2),
    ("Agent最近很火，调成4个", "max", 4), ("真人上限，调成4个", "max", 4),
    ("我说的是Agent上限，如果调成4个", "max", 4), ("给四套Agent方案", "exact", 4)])
def test_relations_and_subjects_are_not_invented(compiler, text, mode, value):
    edit = compile_(compiler, text, [op("count", text, target="agent", mode=mode, value=value)])
    assert edit.action == "clarify" and edit.target_agents is None and edit.max_agents is None


def test_short_evidence_cannot_hide_currency_after_recent_agent_topic(compiler):
    compiler[1].pending_questions = [{"field": "target_agents"}]
    edit = compile_(compiler, "预算改成3元", [op("count", "改成3", target="agent", mode="exact", value=3)])
    assert edit.action == "clarify" and edit.target_agents is None


def test_two_subjects_keep_their_own_numeric_relation(compiler):
    text = "Agent最多4个，真人要两个"
    edit = compile_(compiler, text, [op("count", text, target="agent", mode="max", value=4),
                                   op("count", text, target="human", mode="exact", value=2)])
    assert edit.action == "edit" and edit.max_agents == 4 and edit.target_humans == 2


def test_resume_and_edit_is_one_atomic_non_creating_batch(compiler):
    compiler[1].dialogue_state = "paused"
    text = "回到那个群，把何嘉拉上，Agent就配两个"
    edit = compile_(compiler, text, [op("control", "回到那个群", mode="resume"),
        op("members", "把何嘉拉上", target="human", mode="add", value=["何嘉"]),
        op("count", "Agent就配两个", target="agent", mode="exact", value=2)])
    assert edit.action == "edit" and edit.add_references == ["he"] and edit.target_agents == 2
    assert not edit.confirm_after_edit and compiler[1].dialogue_state == "paused"


@pytest.mark.parametrize("control,phrase", [("cancel", "取消建群"), ("pause", "先暂停")])
def test_lifecycle_conflicts_remain_atomic(compiler, control, phrase):
    text = phrase + "，把何嘉拉上"
    edit = compile_(compiler, text, [op("control", phrase, mode=control),
        op("members", "把何嘉拉上", target="human", mode="add", value=["何嘉"])])
    assert edit.action == "clarify" and not edit.add_references


@pytest.mark.parametrize("text", ["名单先留着，暂时别建群，我还要核对", "不要现在建群，我还没看完方案",
                                  "先不建群", "建群这事先放一放吧"])
def test_temporary_no_creation_is_pause_not_cancel(compiler, text):
    edit = compile_(compiler, text, [op("control", text, mode="pause")])
    assert edit.action == "pause" and not edit.confirm_after_edit


@pytest.mark.parametrize("text", ["不要暂停", "他说先不建群", "如果需要先暂停"])
def test_negated_or_reported_pause_not_authorized(compiler, text):
    assert compile_(compiler, text, [op("control", text, mode="pause")]).action == "clarify"


def test_explicit_cancel_clause_is_not_vetoed_by_another_temporary_negative(compiler):
    text = "这次先不建了，取消这个群"
    assert compile_(compiler, text, [op("control", "取消这个群", mode="cancel")]).action == "cancel"
    assert compile_(compiler, "别取消这个群", [op("control", "取消这个群", mode="cancel")]).action == "clarify"


def test_recent_unique_alias_can_ground_pronoun_even_without_echoing_full_display_name(compiler):
    context, draft, resolver = compiler
    people = tuple(dict(m, displayName="黄挺-算法") if m["id"] == "huang" else m for m in context.group_members)
    context = replace(context, group_members=people, external_context={"participantRecentConversation": [
        {"text": "先把黄挺加进来"}, {"text": "他还在出差"}]})
    edit = compile_((context, draft, resolver), "那先把他去掉吧",
                    [op("members", "把他去掉", target="human", mode="remove", value=["黄挺"])])
    assert edit.action == "edit" and edit.remove_references == ["huang"]


def test_replace_carries_old_name_across_connected_withdrawal_clause(compiler):
    text = "黄挺就先算了，换成何嘉"
    edit = compile_(compiler, text, [op("members", text, target="human", mode="replace", value=["黄挺", "何嘉"])])
    assert edit.action == "edit" and edit.remove_references == ["huang"] and edit.add_references == ["he"]


@pytest.mark.parametrize("text", ["不要删黄挺，换成何嘉", "黄挺能力不错，换成何嘉", "他说黄挺就先算了，换成何嘉"])
def test_replace_does_not_borrow_mentions_or_erase_negation(compiler, text):
    edit = compile_(compiler, text, [op("members", text, target="human", mode="replace", value=["黄挺", "何嘉"])])
    assert edit.action == "clarify" and not edit.remove_references and not edit.add_references


@pytest.mark.parametrize("text,value,expected", [("给我两套Agent方案就够了，每套还是两个Agent", None, 2),
    ("给五套方案，每套人数不要变", 5, 5), ("给五套方案，每套人数不要变", None, 5)])
def test_recommendation_count_is_a_separate_grounded_slot(compiler, text, value, expected):
    edit = compile_(compiler, text, [op("recommend", text, target="proposal", mode="more", value=value)])
    if value is None:
        assert_no_execution(edit)
    else:
        assert edit.action == "edit" and edit.max_recommendations == expected and edit.target_agents is None


@pytest.mark.parametrize("text,value", [("给两个Agent的方案", 2), ("给四套方案", 2), ("给九套Agent方案", 9),
    ("不要推荐两套Agent方案", 2), ("如果给我两套Agent方案", 2)])
def test_plan_count_cannot_be_fabricated_or_borrow_agent_quantity(compiler, text, value):
    edit = compile_(compiler, text, [op("recommend", text, mode="more", value=value)])
    assert edit.action == "clarify" and edit.max_recommendations is None


def test_pending_amendment_projection_stays_small_and_contains_no_transport_ids(compiler):
    context, draft, resolver = compiler
    draft.pending_requirements = [{"text": "还要拉上林工" * 30, "reason": "identity", "messageId": "secret-event-id"}] * 5
    projected = build_operation_context(context, [draft], resolver)["drafts"][0]["pendingAmendments"]
    assert len(projected) == 3 and len(projected[0]["text"]) == 100
    assert set(projected[0]) == {"text", "reason"}


def test_reaffirmed_purpose_is_readonly_without_swallowing_real_compound_edit(compiler):
    text = "用途还是分析，不用换"
    reaffirm = op("set", "用途还是分析", target="purpose", value="分析")
    edit = compile_(compiler, text, [reaffirm])
    assert edit.action == "query" and edit.query_kind == "status" and edit.purpose is None
    text += "，把何嘉拉上"
    edit = compile_(compiler, text, [reaffirm, op("members", "把何嘉拉上", mode="add", value=["何嘉"])])
    assert edit.action == "edit" and edit.add_references == ["he"] and edit.purpose is None


def test_prompt_assigns_semantics_not_execution_or_directory_prerequisites():
    assert len(OPERATION_PROMPT) < 1800
    for contract in ["members只管真人", "请求合适的Agent由系统推荐", "不需要用户指定Agent身份",
                     "count/agent会自动申请并更新推荐", "每套N个Agent是count/agent/exact/N",
                     "绝非方案套数", "不造p0", "撤销未解析人选不需先确认身份",
                     "由宿主门禁阻断", "选择/确认不代表撤回", "转述、假设、条件、引用不当命令"]:
        assert contract in OPERATION_PROMPT


def test_generalized_prompt_quantity_example_compiles_to_independent_fields(compiler):
    text = "每套配四个智能体，给两套方案"
    edit = compile_(compiler, text, [op("count", "每套配四个智能体", target="agent", mode="exact", value=4),
        op("recommend", "给两套方案", mode="first", value=2)])
    assert edit.action == "clarify" and not edit.refresh_agents
    context, draft, resolver = compiler
    allowed = draft.model_copy(update={"max_agents": 8, "max_agents_source": "explicit"})
    edit = compile_((context, allowed, resolver), text, [
        op("count", "每套配四个智能体", target="agent", mode="exact", value=4),
        op("recommend", "给两套方案", mode="first", value=2)])
    assert edit.action == "edit" and edit.target_agents == 4 and edit.max_recommendations == 2
    assert edit.refresh_agents and not edit.confirm_after_edit


def test_unknown_name_withdrawal_never_needs_fabricated_reference(compiler):
    text = "魏工先不拉了"
    edit = compile_(compiler, text, [op("members", text, target="human", mode="remove", value=["魏工"])])
    assert edit.action == "edit" and edit.remove_references == ["魏工"]
    rejected = compile_(compiler, text, [op("members", text, target="human", mode="remove", value=["p0"])])
    assert rejected.action == "clarify" and not rejected.remove_references


def test_reaffirmed_exact_count_does_not_overwrite_but_recommendation_still_runs(compiler):
    compiler[1].max_agents = 8  # Explicit pre-existing cap, not inferred from this utterance.
    compiler[1].target_agents = 4
    text = "每套还是四个Agent，给两套方案"
    edit = compile_(compiler, text, [op("count", "每套还是四个Agent", target="agent", mode="exact", value=4),
                                    op("recommend", "给两套方案", mode="refresh", value=2)])
    assert edit.action == "edit" and edit.target_agents is None and edit.max_agents is None
    assert edit.refresh_agents and edit.max_recommendations == 2 and edit.semantic_metrics["ignoredNoops"] == 1
    compiler[1].target_agents = 3
    changed = compile_(compiler, text, [op("count", "每套还是四个Agent", target="agent", mode="exact", value=4)])
    assert changed.target_agents == 4 and changed.max_agents is None


def test_per_plan_count_keep_is_a_no_value_scoped_noop(compiler):
    text = "给五套方案，每套人数不要变"
    recommend = op("recommend", "给五套方案", mode="more", value=5)
    keep = op("count", "每套人数不要变", target="agent", mode="keep")
    edit = compile_(compiler, text, [recommend, keep])
    assert edit.action == "edit" and edit.max_recommendations == 5 and edit.target_agents is None
    assert edit.semantic_metrics["ignoredNoops"] == 1
    for invalid_keep in [dict(keep, value=5), dict(keep, target="human")]:
        rejected = compile_(compiler, text, [recommend, invalid_keep])
        assert rejected.action == "clarify" and rejected.max_recommendations is None
    compiler[1].agent_policy = "not_requested"
    assert compile_(compiler, "每套人数不要变", [keep]).action == "clarify"


def test_keep_does_not_mask_an_invalid_remaining_mutation(compiler):
    text = "每套人数不要变，真人上限改成4"
    edit = compile_(compiler, text, [op("count", "每套人数不要变", target="agent", mode="keep"),
        op("count", "真人上限改成4", target="agent", mode="max", value=4)])
    assert edit.action == "clarify" and edit.max_agents is None and edit.max_recommendations is None


@pytest.mark.parametrize("text,evidence,operation", [
    ("等老板批准后才把Agent改成三个，现在保持现状", "Agent改成三个", "count"),
    ("等预算确认以后，Agent改成三个", "Agent改成三个", "count"),
    ("待项目通过再把Agent改成三个", "Agent改成三个", "count"),
    ("等待预算确定之后，再建群吧", "建群吧", "control"),
])
def test_deferred_condition_cannot_be_hidden_by_short_evidence(compiler, text, evidence, operation):
    proposed = (op("count", evidence, target="agent", mode="exact", value=3) if operation == "count"
                else op("control", evidence, mode="create"))
    edit = compile_(compiler, text, [proposed])
    assert edit.action == "clarify" and edit.target_agents is None and not edit.confirm_after_edit


@pytest.mark.parametrize("text", ["先等一下", "先等一等", "稍后再弄，先暂停"])
def test_waiting_lifecycle_without_conditional_future_edit_can_pause(compiler, text):
    assert compile_(compiler, text, [op("control", text, mode="pause")]).action == "pause"


@pytest.mark.parametrize("restriction", ["先不建", "别急着建", "暂时别建群"])
def test_selection_with_no_immediate_creation_does_not_pause_dialogue(compiler, restriction):
    compiler[1].agent_recommendation = SimpleNamespace(recommendations=[
        SimpleNamespace(id="r1", agents=[]), SimpleNamespace(id="r2", agents=[])])
    text = "选第二套，" + restriction
    edit = compile_(compiler, text, [op("select", "选第二套", value=2), op("control", restriction, mode="pause")])
    assert_no_execution(edit)


def test_query_plus_no_creation_is_readonly_not_pause(compiler):
    text = "别建，我还想比较一下方案"
    edit = compile_(compiler, text, [op("control", text, mode="pause"),
        op("query", "比较一下方案", mode="compare")])
    assert_no_execution(edit)


@pytest.mark.parametrize("restriction", ["先暂停", "先放一放", "稍后再弄"])
def test_real_pause_is_not_erased_from_edit_compound(compiler, restriction):
    text = "给两套方案，" + restriction
    edit = compile_(compiler, text, [op("recommend", "给两套方案", mode="refresh", value=2),
                                   op("control", restriction, mode="pause")])
    assert edit.action == "clarify" and not edit.refresh_agents


@pytest.mark.parametrize("text,second,expected", [
    ("真人名单先别动，给我看一眼", op("query", "给我看一眼", mode="status"), "query"),
    ("名单先留着，暂时别建群", op("control", "暂时别建群", mode="pause"), "pause"),
])
def test_roster_keep_null_never_becomes_keep_only_mutation(compiler, text, second, expected):
    edit = compile_(compiler, text, [op("members", text.split("，")[0], target="human", mode="keep"), second])
    assert edit.action == expected and not edit.add_references and not edit.remove_references


def test_including_requester_is_noop_only_when_requester_already_present(compiler):
    text = "真人最多两位，包括我"
    operations = [op("count", "真人最多两位", target="human", mode="max", value=2),
                  op("members", "包括我", target="human", mode="keep")]
    edit = compile_(compiler, text, operations)
    assert edit.action == "edit" and edit.max_humans == 2 and not edit.add_references
    compiler[1].participants = [p for p in compiler[1].participants if p.directory_id != "owner"]
    assert compile_(compiler, text, operations).action == "clarify"


def test_named_member_protection_keeps_that_person_without_dropping_others(compiler):
    text = "不要删黄挺，去掉查勇就行"
    edit = compile_(compiler, text, [op("members", "不要删黄挺", mode="keep", value=["黄挺"]),
        op("members", "去掉查勇就行", mode="remove", value=["查勇"])])
    assert_no_execution(edit)


def test_collective_keep_noop_requires_exact_current_human_set(compiler):
    context, draft, resolver = compiler
    text = "不需要Agent，只保留我们几个人"
    payload = build_operation_context(replace(context, text=text), [draft], resolver)
    current = {p.directory_id for p in draft.participants if p.kind == "human"}
    ids_by_name = {m["displayName"]: m["id"] for m in context.group_members}
    refs = [p["ref"] for p in payload["people"] if ids_by_name[p["name"]] in current]
    operations = [op("set", "不需要Agent", target="agentPolicy", value="forbidden"),
                  op("members", "只保留我们几个人", target="human", mode="keep", value=refs)]
    edit = compile_(compiler, text, operations)
    assert edit.action == "edit" and edit.agent_policy == "forbidden" and not edit.remove_references
    operations[1]["value"] = refs[:1]
    assert compile_(compiler, text, operations).action == "clarify"


def test_keep_numeric_value_must_equal_known_base_and_preserve_other_recommendation(compiler):
    text = "给五套方案，每套人数不要变"
    operations = [op("recommend", "给五套方案", mode="more", value=5),
                  op("count", "每套人数不要变", target="agent", mode="keep", value=3)]
    edit = compile_(compiler, text, operations)
    assert edit.action == "edit" and edit.max_recommendations == 5 and edit.target_agents is None
    operations[1]["value"] = 2
    assert compile_(compiler, text, operations).action == "clarify"
    compiler[1].target_agents = None
    assert compile_(compiler, text, operations).action == "clarify"


def test_reaffirmed_current_human_base_is_noop_without_established_exact_goal(compiler):
    text = "真人保持三位，Agent要两个"
    edit = compile_(compiler, text, [op("count", "真人保持三位", target="human", mode="exact", value=3),
                                    op("count", "Agent要两个", target="agent", mode="exact", value=2)])
    assert edit.action == "edit" and edit.target_humans is None and edit.target_agents == 2


def test_count_reaffirmation_cannot_be_dropped_when_batch_changes_human_members(compiler):
    text = "真人保持三位，把何嘉拉上"
    edit = compile_(compiler, text, [op("count", "真人保持三位", target="human", mode="exact", value=3),
        op("members", "把何嘉拉上", mode="add", value=["何嘉"])])
    assert edit.action == "edit" and edit.target_humans == 3 and edit.add_references == ["he"]


@pytest.mark.parametrize("order", ["keep_first", "select_first"])
@pytest.mark.parametrize("size", [2, 3, 4])
@pytest.mark.parametrize("mode,value,evidence", [("keep", 3, "Agent数量保持不变"),
    ("keep", None, "Agent数量保持不变"), ("exact", 3, "Agent还是三个")])
def test_count_preservation_is_batch_invariant_across_selection_and_creation(compiler, order, size, mode, value, evidence):
    draft = compiler[1]
    draft.target_agents = None
    draft.selected_agent_ids = ["a", "b", "c"]
    draft.agent_recommendation = SimpleNamespace(recommendations=[
        SimpleNamespace(id="first", agents=[object()] * 3),
        SimpleNamespace(id="second", agents=[object()] * size)])
    text = evidence + "。选第二套并建群"
    keep = op("count", evidence, target="agent", mode=mode, value=value)
    select = op("select", "选第二套", value=2)
    operations = [keep, select] if order == "keep_first" else [select, keep]
    edit = compile_(compiler, text, [*operations, op("control", "建群", mode="create")])
    if size == 3:
        assert edit.action == "edit" and edit.selected_agent_proposal == 2 and edit.confirm_after_edit
    else:
        assert edit.action == "clarify" and edit.selected_agent_proposal is None and not edit.confirm_after_edit


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("other", [op("set", "不需要Agent", target="agentPolicy", value="forbidden"),
    op("count", "Agent改成两个", target="agent", mode="exact", value=2),
    op("count", "Agent上限改成两个", target="agent", mode="max", value=2)])
def test_kept_count_cannot_be_lost_to_policy_goal_or_ceiling_in_either_order(compiler, reverse, other):
    text = "Agent数量保持不变。" + other["evidence"]
    keep = op("count", "Agent数量保持不变", target="agent", mode="keep", value=3)
    operations = [other, keep] if reverse else [keep, other]
    edit = compile_(compiler, text, operations)
    assert edit.action == "clarify" and edit.target_agents is None and edit.agent_policy is None


@pytest.mark.parametrize("reverse", [False, True])
def test_total_count_keep_cannot_hide_a_smaller_selected_agent_team(compiler, reverse):
    draft = compiler[1]
    draft.target_agents = None
    draft.selected_agent_ids = ["a", "b", "c"]
    draft.participants.extend([Participant(kind="agent", directory_id=key, display_name=key) for key in draft.selected_agent_ids])
    draft.agent_recommendation = SimpleNamespace(recommendations=[
        SimpleNamespace(id="first", agents=[object()] * 3), SimpleNamespace(id="second", agents=[object()] * 2)])
    keep = op("count", "总人数保持不变", target="total", mode="keep", value=6)
    select = op("select", "选第二套", value=2)
    edit = compile_(compiler, "总人数保持不变。选第二套", [select, keep] if reverse else [keep, select])
    assert edit.action == "clarify" and edit.selected_agent_proposal is None


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("has_exact_target", [False, True])
def test_kept_selected_count_becomes_goal_only_when_new_recommendation_needs_it(compiler, reverse, has_exact_target):
    draft = compiler[1]
    draft.target_agents = 3 if has_exact_target else None
    draft.selected_agent_ids = ["a", "b", "c"]
    text = "Agent数量保持不变，给更多Agent方案"
    keep = op("count", "Agent数量保持不变", target="agent", mode="keep", value=3)
    recommend = op("recommend", "给更多Agent方案", mode="more")
    edit = compile_(compiler, text, [recommend, keep] if reverse else [keep, recommend])
    if not has_exact_target:
        assert edit.action == "clarify" and not edit.refresh_agents and edit.target_agents is None
    else:
        assert edit.action == "edit" and edit.refresh_agents and edit.target_agents is None
    assert draft.target_agents == (3 if has_exact_target else None)


def test_count_preservation_query_does_not_persist_a_new_target(compiler):
    compiler[1].target_agents = None
    compiler[1].selected_agent_ids = ["a", "b", "c"]
    text = "Agent数量保持不变，看看目前的名单"
    edit = compile_(compiler, text, [op("count", "Agent数量保持不变", target="agent", mode="keep", value=3),
        op("query", "看看目前的名单", mode="status")])
    assert edit.action == "query" and edit.target_agents is None and not edit.refresh_agents
