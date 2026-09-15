"""Recommendation input must not turn a renamed group into a different purpose.

All proposals are fixed execution fixtures, not LLM accuracy evidence. Each
trajectory uses the real apply/repository boundary and a recording recommender;
only initial setup may install a legacy free-text Agent request.
"""
import asyncio
from copy import deepcopy
from dataclasses import replace

import pytest

from gmagent.group_formation.participant_operations import compile_operations
from gmagent.group_formation.participants import ParticipantEdit
from scripts.evaluate_participant_conversations import RecommendationStub
from test_group_formation_participants import setup


class RecordingRecommender(RecommendationStub):
    def __init__(self):
        super().__init__()
        self.inputs = []

    async def recommend(self, context, purpose, maximum, **kwargs):
        self.inputs.append({"purpose": purpose, "maximum": maximum,
                            "target": kwargs.get("target_count")})
        return await super().recommend(context, purpose, maximum, **kwargs)


def operation(kind, evidence, *, target=None, mode=None, value=None):
    return {"op": kind, "target": target, "mode": mode, "value": value, "evidence": evidence}


def seed(service, context, *, request="", purpose="供应链风险复盘", name="原讨论群"):
    draft = service.apply(context, ParticipantEdit(action="start", purpose=purpose,
        display_name=name, add_references=["韩舟"], max_agents=4))
    if request:
        def legacy_request(current):
            current.agent_request = request
            return current
        draft = service.repository.mutate(replace(context, message_id="legacy-request-seed"), legacy_request)
    recorder = RecordingRecommender()
    service.agent_resolver = recorder
    return draft, recorder


def submit(service, context, prior, text, ops, message_id):
    current = replace(context, text=text, message_id=message_id)
    proposal = {"route": "related", "draft": 1, "ask": None, "ops": deepcopy(ops)}
    original = deepcopy(proposal)
    edit, mode = compile_operations(proposal, current, [prior], service.resolver)
    assert proposal == original
    audit_before = deepcopy(edit.semantic_metrics["decisionAudit"])
    recommendation = asyncio.run(service.prepare_agent_recommendation(current, prior, edit))
    assert edit.semantic_metrics["decisionAudit"] == audit_before
    changed = service.apply(current, edit, mode, draft_id=prior.id,
        expected_revision=prior.revision, agent_recommendation=recommendation)
    saved = service.repository.load(current, prior.id)
    if edit.action != "clarify":
        assert saved.model_dump() == changed.model_dump()
    # A rejected proposal may return a read-only clarification projection; all
    # state assertions below must use the actual database, not that projection.
    return saved, edit


@pytest.mark.parametrize("agent_clause,mode,value", [
    ("加入两个Agent", "delta", 2), ("Agent总共两个", "exact", 2),
])
def test_rename_and_first_agents_recommend_for_saved_purpose(setup, agent_clause, mode, value):
    service, context, groups = setup
    prior, recorder = seed(service, context)
    text = "群名改为小组讨论群，" + agent_clause
    ops = [operation("set", "群名改为小组讨论群", target="name", value="小组讨论群"),
           operation("count", agent_clause, target="agent", mode=mode, value=value)]
    current, edit = submit(service, context, prior, text, ops, "rename-agents")
    assert edit.action == "edit" and len(recorder.inputs) == 1
    assert recorder.inputs[0]["purpose"].startswith("群用途：供应链风险复盘。")
    assert "群用途：小组讨论群" not in recorder.inputs[0]["purpose"]
    assert current.purpose == prior.purpose and current.display_name == "小组讨论群"
    assert current.target_agents == 2 and current.max_agents == 4
    assert current.agent_request == recorder.inputs[0]["purpose"]
    assert current.agent_recommendation.brief.goal == recorder.inputs[0]["purpose"]
    assert {person.directory_id for person in current.participants} == {"owner", "supply"}
    assert edit.semantic_metrics["decisionAudit"]["effectiveOperations"] == ops
    assert not groups


@pytest.mark.parametrize("old_request", ["", "Agent负责检索供应链风险文档；只能用本地资料"])
def test_explicit_purpose_name_and_agents_override_old_goal_without_rewriting_proposal(setup, old_request):
    service, context, groups = setup
    prior, recorder = seed(service, context, request=old_request)
    text = "群用途改为客户交付计划，群名改为交付推进群，Agent总共两个"
    ops = [operation("set", "群用途改为客户交付计划", target="purpose", value="客户交付计划"),
           operation("set", "群名改为交付推进群", target="name", value="交付推进群"),
           operation("count", "Agent总共两个", target="agent", mode="exact", value=2)]
    current, edit = submit(service, context, prior, text, ops, "purpose-name-agents")
    assert edit.action == "edit" and len(recorder.inputs) == 1
    request = recorder.inputs[0]["purpose"]
    assert request.startswith("当前群用途已改为：客户交付计划。")
    assert "供应链风险复盘" not in request and "检索供应链风险文档" not in request
    assert "群用途：交付推进群" not in request
    assert current.purpose == "客户交付计划" and current.display_name == "交付推进群"
    assert current.target_agents == 2 and current.agent_request == request
    assert edit.semantic_metrics["decisionAudit"]["proposedOperations"] == ops
    assert edit.semantic_metrics["decisionAudit"]["effectiveOperations"] == ops
    assert not groups


def test_rename_keeps_richer_prior_agent_request_when_purpose_did_not_change(setup):
    service, context, groups = setup
    old_request = "Agent只分析我上传的供应链文档，输出风险列表，不联网，不处理个人信息"
    prior, recorder = seed(service, context, request=old_request)
    text = "群名改为工作讨论群，Agent总共两个"
    ops = [operation("set", "群名改为工作讨论群", target="name", value="工作讨论群"),
           operation("count", "Agent总共两个", target="agent", mode="exact", value=2)]
    current, edit = submit(service, context, prior, text, ops, "rich-request-rename")
    assert edit.action == "edit" and len(recorder.inputs) == 1
    assert recorder.inputs[0]["purpose"].startswith(old_request + "\n")
    assert current.purpose == prior.purpose and current.display_name == "工作讨论群"
    assert not groups


def test_name_only_then_agent_request_consumes_saved_purpose_and_name(setup):
    service, context, groups = setup
    prior, recorder = seed(service, context)
    named, _ = submit(service, context, prior, "群名改为第二讨论群",
        [operation("set", "群名改为第二讨论群", target="name", value="第二讨论群")], "rename-only")
    assert recorder.inputs == []
    current, _ = submit(service, context, named, "Agent总共两个",
        [operation("count", "Agent总共两个", target="agent", mode="exact", value=2)], "later-agents")
    assert len(recorder.inputs) == 1
    assert recorder.inputs[0]["purpose"].startswith("群用途：供应链风险复盘。")
    assert current.display_name == "第二讨论群" and current.purpose == prior.purpose
    assert not groups


def test_purpose_change_after_real_recommendation_preserves_structured_safety_constraints(setup):
    service, context, groups = setup
    prior, recorder = seed(service, context)
    initial, _ = submit(service, context, prior, "Agent总共两个",
        [operation("count", "Agent总共两个", target="agent", mode="exact", value=2)], "initial-agents")
    # These are the real prior recommendation's validated constraints, not a
    # per-turn gold-state reset or parsing an old free-text capability request.
    constraints = initial.agent_recommendation.brief.constraints.model_dump(mode="json", by_alias=True)
    text = "群用途改为发布计划核对，群名改为发布协调群，Agent总共三个"
    ops = [operation("set", "群用途改为发布计划核对", target="purpose", value="发布计划核对"),
           operation("set", "群名改为发布协调群", target="name", value="发布协调群"),
           operation("count", "Agent总共三个", target="agent", mode="exact", value=3)]
    current, edit = submit(service, context, initial, text, ops, "change-purpose")
    assert edit.action == "edit" and len(recorder.inputs) == 2
    request = recorder.inputs[-1]["purpose"]
    assert request.startswith("当前群用途已改为：发布计划核对。")
    assert "保留约束：" in request and '"networkAccess":"' + constraints["networkAccess"] + '"' in request
    assert '"minAgents"' not in request and '"maxAgents"' not in request
    assert "供应链风险复盘" not in request
    assert current.purpose == "发布计划核对" and current.display_name == "发布协调群"
    assert current.target_agents == 3 and not groups


@pytest.mark.parametrize("prior_purpose,new_purpose,new_name,expected", [
    ("已保存用途", None, "新群名", "已保存用途"),
    ("已保存用途", "新用途", "新群名", "新用途"),
    ("", None, "新群名", "新群名"),
    ("   ", None, "新群名", "新群名"),
    ("", None, None, "原讨论群"),
])
def test_purpose_fallback_is_value_based_not_name_guessing(setup, prior_purpose, new_purpose, new_name, expected):
    service, context, _ = setup
    prior, _ = seed(service, context)
    prior = prior.model_copy(update={"purpose": prior_purpose})  # Helper-only input, never persisted between turns.
    edit = ParticipantEdit(action="edit", purpose=new_purpose, display_name=new_name)
    before = edit.model_dump()
    request = service.agent_purpose(replace(context, text="加入两个Agent"), prior, edit)
    assert f"：{expected}。" in request
    assert edit.model_dump() == before and prior.purpose == prior_purpose


def test_fresh_start_never_inherits_prior_purpose_or_agent_request(setup):
    service, context, _ = setup
    prior, _ = seed(service, context, request="旧Agent职责，不可继承")
    edit = ParticipantEdit(action="start", purpose="新项目用途", display_name="新群名称", refresh_agents=True)
    request = service.agent_purpose(replace(context, text="加入两个Agent"), prior, edit)
    assert request.startswith("群用途：新项目用途。")
    assert "旧Agent职责" not in request and "供应链风险复盘" not in request


@pytest.mark.parametrize("problem", ["unrequested_purpose", "contradictory_count"])
def test_invalid_sibling_does_not_recommend_or_apply_valid_name_prefix(setup, problem):
    service, context, groups = setup
    prior, recorder = seed(service, context)
    text = "群名改为新讨论群，Agent总共两个"
    ops = [operation("set", "群名改为新讨论群", target="name", value="新讨论群"),
           operation("count", "Agent总共两个", target="agent", mode="exact", value=2)]
    ops.append(operation("set", "群名改为新讨论群", target="purpose", value="擅自替换用途")
               if problem == "unrequested_purpose" else
               operation("count", "Agent总共两个", target="agent", mode="exact", value=3))
    current, edit = submit(service, context, prior, text, ops, "invalid-compound")
    assert edit.action == "clarify" and recorder.inputs == []
    assert current.purpose == prior.purpose and current.display_name == prior.display_name
    assert current.target_agents == prior.target_agents and not groups
    assert edit.semantic_metrics["decisionAudit"]["proposedOperations"] == ops
    assert edit.semantic_metrics["decisionAudit"]["effectiveOperations"] == []
