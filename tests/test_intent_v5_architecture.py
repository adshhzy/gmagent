from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime

from gmagent.engine import (
    GMAgentEngine,
    _intent_v5_enabled,
    _verified_confirmation_delta_indexes,
)
from gmagent.intent_v5.context import ContextBudget, build_semantic_payload
from gmagent.intent_v5.contracts import (
    UNIFIED_INTENT_OUTPUT_SCHEMA,
    UnifiedIntentBatch,
    UnifiedMessageObservation,
    UnifiedTaskDelta,
)
from gmagent.intent_v5.decision_policy import (
    DecisionPolicyInput,
    apply_decision_verdict,
    compile_decision_verdict,
    evaluate_delta_readiness,
)
from gmagent.intent_v5.formation_policy import (
    FormationPolicyInput,
    compile_formation_verdict,
)
from gmagent.intent_v5.pipeline import UnifiedIntentPipeline
from gmagent.intent_v5.prompt import UNIFIED_INTENT_INSTRUCTIONS
from gmagent.intent_v5.extractor import (
    _canonicalize_context_reference_types,
    _canonicalize_unified_transport,
    _parse_unified_output,
    _parse_unified_output_partial,
    run_unified_intent_skill,
)
from gmagent.intent_v5.work_stream import project_work_streams
from gmagent.pre_filter import prefilter_message
from gmagent.schema import (
    ChatMessage, IntentResult, MessageAct, ModelExecutionDecision, TaskEvent,
)
from gmagent.state_merger import _select_primary_agent_task_event_index
from gmagent.task_delta_contract import CollaborationSignal, TaskDelta, TaskFieldOperation


def _message(message_id: str, text: str, sequence: int) -> ChatMessage:
    return ChatMessage.model_validate({
        "id": message_id,
        "groupId": "g1",
        "author": "张三",
        "authorType": "human",
        "text": text,
        "timestamp": f"2026-08-17T10:00:0{sequence}+08:00",
        "metadata": {"sequence": sequence},
    })


def _none_signal() -> CollaborationSignal:
    return CollaborationSignal(kind="none", confidence=1.0)


def test_production_default_is_v5(monkeypatch):
    monkeypatch.delenv("GM_AGENT_INTENT_PIPELINE_VERSION", raising=False)
    assert _intent_v5_enabled() is True


def test_static_contract_budget_is_materially_smaller_than_v4_hybrid():
    serialized = json.dumps(
        UNIFIED_INTENT_OUTPUT_SCHEMA,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    assert len(UNIFIED_INTENT_INSTRUCTIONS) < 3_000
    assert len(UNIFIED_INTENT_INSTRUCTIONS) + len(serialized) < 14_000


def test_semantic_context_exposes_only_compact_agent_capability_ids():
    payload = build_semantic_payload(
        messages=[_message("m1", "请安排客户复盘和会议", 1)],
        recent_messages=[], tasks={}, candidates=[], goals=[],
        group_members=[{
            "id": "agent-review", "name": "客户复盘助手",
            "actorType": "agent",
            "metadata": {"capabilities": [{
                "id": "customer_review",
                "name": "很长的展示名称不应进入紧凑上下文",
                "description": "很长的能力描述也不应进入紧凑上下文",
            }]},
        }],
    )
    member = payload["group_directory"][0]
    assert member["capability_ids"] == ["customer_review"]
    assert "capabilities" not in member


def test_v52_provider_contract_has_no_redundant_policy_or_transport_fields():
    item = UNIFIED_INTENT_OUTPUT_SCHEMA["properties"]["message_results"][
        "items"
    ]
    assert UNIFIED_INTENT_OUTPUT_SCHEMA["properties"]["schema_version"][
        "enum"
    ] == ["5.2"]
    assert not {
        "sequence",
        "event_intent_keys",
        "execution_decision",
        "is_task_related",
        "message_role_in_task",
    }.intersection(item["properties"])
    message_act = item["properties"]["message_acts"]["items"]
    assert "addressed_agent_ref" in message_act["required"]
    assert not {
        "operation", "link_type", "link_id", "goal_key", "goal",
        "fact_updates",
    }.intersection(message_act["properties"])
    delta = item["properties"]["task_deltas"]["items"]
    assert "intent_key" in delta["required"]
    assert "execution_commitment" in delta["required"]
    identity_variants = delta["allOf"][0]["oneOf"]
    assert identity_variants[0]["properties"]["link_id"] == {"type": "null"}
    assert identity_variants[1]["properties"]["link_id"]["minLength"] == 1


def test_v52_derives_direct_execution_only_from_exact_agent_reference():
    unaddressed = UnifiedMessageObservation(
        message_id="m1",
        message_acts=[MessageAct(
            act_type="request",
            semantic_kind="durable_work",
            operation="open",
            link_type="new_goal",
            goal="整理报告",
            requested_effect="reversible",
            evidence_message_ids=["m1"],
            confidence=0.9,
        )],
        addressed_agent_ref=None,
        collaboration_signal=_none_signal(),
    )
    assert unaddressed.execution_decision.action == "skip"
    assert unaddressed.execution_decision.kind == "none"

    addressed = unaddressed.model_copy(
        update={"addressed_agent_ref": "研究助手"}
    )
    assert addressed.execution_decision.action == "execute_agent"
    assert addressed.execution_decision.request_target == "agent"
    assert addressed.execution_decision.kind == "durable"


def test_minimal_context_has_hard_bounds_and_no_capability_or_audit_dump():
    messages = [_message("m9", "继续那个发布方案", 9)]
    history = [_message(f"m{i}", f"历史消息{i}", i) for i in range(1, 9)]
    tasks = {
        f"t{i}": {
            "id": f"t{i}",
            "title": "发布方案" if i == 1 else f"不相关{i}",
            "status": "open",
            "audit_history": ["never expose"],
        }
        for i in range(1, 8)
    }
    payload = build_semantic_payload(
        messages=messages,
        recent_messages=history,
        tasks=tasks,
        candidates=[],
        goals=[],
        group_members=[{
            "id": "agent-1",
            "name": "发布助手",
            "actorType": "agent",
            "metadata": {"capabilities": [{"id": "deploy"}]},
        }],
        budget=ContextBudget(max_work_items=3, max_recent_messages=4),
    )
    encoded = json.dumps(payload, ensure_ascii=False)
    assert len(payload["work_items"]) <= 3
    assert len(payload["recent_messages"]) <= 4
    assert "capabilities" not in encoded
    assert "audit_history" not in encoded


def test_minimal_context_keeps_recent_active_work_for_deictic_followup():
    payload = build_semantic_payload(
        messages=[_message("m2", "就按这些做，明天给我", 2)],
        recent_messages=[_message("m1", "整理价格对比表", 1)],
        tasks={
            "t1": {
                "id": "t1", "work_intent_id": "w1", "title": "价格调研",
                "status": "active", "evidence_message_ids": ["m1"],
            },
        },
        candidates=[{
            "id": "c1", "work_intent_id": "w1", "title": "价格调研",
            "status": "pending", "evidence_message_ids": ["m1"],
        }],
        goals=[], group_members=[],
    )
    assert [(item["type"], item["id"]) for item in payload["work_items"]] == [
        ("task", "t1")
    ]


def test_minimal_context_prefers_exact_chinese_title_over_recent_work():
    payload = build_semantic_payload(
        messages=[_message(
            "m6", "确认取消会员中心灰度发布检查清单，本期不再推进。", 6,
        )],
        recent_messages=[],
        tasks={
            "recent-1": {
                "id": "recent-1", "title": "大促容量与降级预案",
                "status": "active", "evidence_message_ids": ["m5"],
            },
            "target": {
                "id": "target", "title": "会员中心灰度发布检查清单",
                "status": "active", "evidence_message_ids": ["m2"],
            },
            "recent-2": {
                "id": "recent-2", "title": "高风险续费客户跟进名单",
                "status": "active", "evidence_message_ids": ["m4"],
            },
        },
        candidates=[], goals=[], group_members=[],
        budget=ContextBudget(max_work_items=2),
    )

    assert payload["work_items"][0]["id"] == "target"


def test_minimal_context_matches_short_chinese_title_reference():
    payload = build_semantic_payload(
        messages=[_message(
            "m6", "明天中午前给我北河的使用数据、问题清单和跟进项。", 6,
        )],
        recent_messages=[],
        tasks={
            "target": {
                "id": "target", "title": "北河失败调用问题答复整理",
                "status": "active", "evidence_message_ids": ["m1"],
            },
            "other": {
                "id": "other", "title": "周五内部复盘时间调整",
                "status": "active", "evidence_message_ids": ["m5"],
            },
        },
        candidates=[], goals=[], group_members=[],
        budget=ContextBudget(max_work_items=1),
    )

    assert payload["work_items"][0]["id"] == "target"


def test_minimal_context_reserves_one_durable_candidate_over_ephemeral_goals():
    payload = build_semantic_payload(
        messages=[_message(
            "m10", "今天下班前，范围只看测试租户，request id 私下传", 9,
        )],
        recent_messages=[], tasks={},
        candidates=[{
            "id": "candidate-new", "title": "排清注册权限并补接入说明",
            "status": "pending", "evidence_message_ids": ["m9"],
        }],
        goals=[
            {
                "id": f"goal-{index}",
                "goal": "测试租户 request id token 权限",
                "status": "open", "evidence_message_ids": [f"m{index}"],
            }
            for index in range(1, 5)
        ],
        group_members=[], budget=ContextBudget(max_work_items=3),
    )
    assert any(
        item["type"] == "candidate" and item["id"] == "candidate-new"
        for item in payload["work_items"]
    )


def test_micro_batch_uses_exactly_one_semantic_provider_invocation(monkeypatch):
    calls = []

    async def fake_skill(payload, *, force_mock, model):
        calls.append(payload)
        return UnifiedIntentBatch(message_results=[
                UnifiedMessageObservation(
                    message_id=item["message_id"],
                    addressed_agent_ref=(
                    "研究助手" if item["message_id"] == "m1" else None
                ),
                collaboration_signal=_none_signal(),
            )
            for item in payload["messages"]
        ]), {
            "provider": "fake",
            "model": model,
            "provider_call_count": 1,
            "unified_provider_call_count": 1,
            "usage": {},
        }

    monkeypatch.setattr(
        "gmagent.intent_v5.pipeline.run_unified_intent_skill",
        fake_skill,
    )
    batch = asyncio.run(UnifiedIntentPipeline().analyze(
        messages=[
            _message("m1", "@研究助手 看看问题", 1),
            _message("m2", "再给方案", 2),
        ],
        recent_messages=[],
        tasks={},
        candidates=[],
        goals=[],
        group_members=[{
            "id": "agent-research",
            "displayName": "研究助手",
            "actorType": "agent",
        }],
        model="deepseek-v4-flash",
        force_mock=False,
    ))
    assert len(calls) == 1
    assert batch.provider_called is True
    assert batch.shared_meta["provider_call_count"] == 1
    assert [item.message.id for item in batch.items] == ["m1", "m2"]
    assert batch.items[0].meta["explicit_execution_target"] == "研究助手"


def test_ungrounded_model_agent_target_cannot_authorize_execution(monkeypatch):
    async def fake_skill(payload, *, force_mock, model):
        return UnifiedIntentBatch(message_results=[
            UnifiedMessageObservation(
                message_id="m1",
                addressed_agent_ref="研究助手",
                collaboration_signal=_none_signal(),
            )
        ]), {"provider": "fake", "model": model, "usage": {}}

    monkeypatch.setattr(
        "gmagent.intent_v5.pipeline.run_unified_intent_skill",
        fake_skill,
    )
    batch = asyncio.run(UnifiedIntentPipeline().analyze(
        messages=[_message("m1", "产品同学把上线能力给我", 1)],
        recent_messages=[], tasks={}, candidates=[], goals=[],
        group_members=[{
            "id": "agent-research", "displayName": "研究助手",
            "actorType": "agent",
        }],
        model="deepseek-v4-flash", force_mock=False,
    ))
    item = batch.items[0]
    assert "explicit_execution_target" not in item.meta
    assert item.meta["rejected_execution_target"]["reason"] == (
        "not_grounded_in_current_message"
    )
    assert item.result is not None
    assert item.result.execution_decision.action == "skip"


def test_ungrounded_per_act_agent_target_is_cleared_before_execution_derivation(
    monkeypatch,
):
    async def fake_skill(payload, *, force_mock, model):
        return UnifiedIntentBatch(message_results=[
            UnifiedMessageObservation(
                message_id="m1",
                message_acts=[MessageAct(
                    act_type="request", semantic_kind="durable_work",
                    requested_effect="reversible", durability="durable",
                    addressed_agent_ref="研究助手",
                    evidence_message_ids=["m1"], confidence=0.9,
                )],
                addressed_agent_ref=None,
                collaboration_signal=_none_signal(),
            )
        ]), {"provider": "fake", "model": model, "usage": {}}

    monkeypatch.setattr(
        "gmagent.intent_v5.pipeline.run_unified_intent_skill",
        fake_skill,
    )
    batch = asyncio.run(UnifiedIntentPipeline().analyze(
        messages=[_message("m1", "帮我看看这个范围是否合理", 1)],
        recent_messages=[], tasks={}, candidates=[], goals=[],
        group_members=[{
            "id": "agent-research", "displayName": "研究助手",
            "actorType": "agent",
        }],
        model="deepseek-v4-flash", force_mock=False,
    ))
    item = batch.items[0]
    assert item.result is not None
    assert item.result.message_acts[0].addressed_agent_ref is None
    assert item.result.execution_decision.action == "skip"
    assert "explicit_execution_targets" not in item.meta


def test_v52_partial_validation_preserves_valid_batch_sibling():
    valid_item = {
        "message_id": "m1",
        "message_acts": [],
        "addressed_agent_ref": None,
        "task_deltas": [],
        "context_links": [],
        "collaboration_signal": _none_signal().model_dump(),
    }
    invalid_item = {**valid_item, "message_id": "m2", "unexpected": True}
    parsed = _parse_unified_output_partial(
        json.dumps({
            "schema_version": "5.2",
            "message_results": [valid_item, invalid_item],
        }, ensure_ascii=False),
        {
            "messages": [
                {"message_id": "m1"},
                {"message_id": "m2"},
            ],
            "recent_messages": [],
            "work_items": [],
        },
        [],
    )
    assert [item.message_id for item in parsed.message_results] == ["m1"]
    assert parsed.invalid_message_results[0]["message_id"] == "m2"


def test_v52_invalid_batch_item_retries_only_that_message(monkeypatch):
    calls = []

    async def fake_once(payload, *, force_mock, model, retry_limit):
        del force_mock, model, retry_limit
        ids = [item["message_id"] for item in payload["messages"]]
        calls.append(ids)
        attempts = [{"attempt": 1, "status": "succeeded"}]
        meta = {
            "provider": "fixture",
            "model": "fixture",
            "attempt_count": 1,
            "attempts": attempts,
            "usage": {},
            "latency_ms": 1,
        }
        if ids == ["m1", "m2"]:
            return UnifiedIntentBatch(
                message_results=[UnifiedMessageObservation(
                    message_id="m1",
                    collaboration_signal=_none_signal(),
                )],
                invalid_message_results=[{
                    "message_id": "m2",
                    "category": "message_schema_validation",
                    "error": "fixture",
                }],
            ), meta
        return UnifiedIntentBatch(message_results=[
            UnifiedMessageObservation(
                message_id="m2",
                collaboration_signal=_none_signal(),
            )
        ]), meta

    monkeypatch.setattr(
        "gmagent.intent_v5.extractor._run_unified_once",
        fake_once,
    )
    result, meta = asyncio.run(run_unified_intent_skill(
        {
            "messages": [{"message_id": "m1"}, {"message_id": "m2"}],
            "recent_messages": [],
            "work_items": [],
        },
        force_mock=False,
        model="fixture",
    ))
    assert calls == [["m1", "m2"], ["m2"]]
    assert [item.message_id for item in result.message_results] == ["m1", "m2"]
    assert result.invalid_message_results == []
    assert meta["serial_fallback_count"] == 1


def test_formation_authority_is_separate_from_shared_mutation_authority():
    verdict = compile_formation_verdict(FormationPolicyInput(
        policy="auto_authorized",
        formation_signal="task_confirmed",
        event_type="create",
        link_type="new_intent",
        exact_identity=True,
        candidate_is_new=True,
        candidate_has_target_task=False,
        actor_type="human",
        directory_mutation_authority=False,
        formation_observation_verified=True,
        reason_codes=frozenset({"explicit_task_request"}),
        substantive_fields=frozenset({"title", "deliverable"}),
        formation_score=90,
        readiness_score=80,
        readiness_contract="generic.v5",
        runnable=True,
        unresolved_conflicts=False,
        owner_identity_unresolved=False,
        terminal=False,
        execution_commitment="proposer_commitment",
        execution_authority_verified=True,
    ))
    assert verdict.should_auto_promote is True
    assert verdict.formation_authority is True
    assert verdict.shared_mutation_authority is False
    assert verdict.external_effect_authority is False


def test_request_only_can_form_task_without_authorizing_execution():
    verdict = compile_formation_verdict(FormationPolicyInput(
        policy="auto_authorized",
        formation_signal="task_confirmed",
        event_type="create",
        link_type="new_intent",
        exact_identity=True,
        candidate_is_new=True,
        candidate_has_target_task=False,
        actor_type="human",
        directory_mutation_authority=True,
        formation_observation_verified=False,
        reason_codes=frozenset({"explicit_task_request"}),
        substantive_fields=frozenset({"title", "deliverable"}),
        formation_score=90,
        readiness_score=90,
        readiness_contract="document_generation.v1",
        runnable=True,
        unresolved_conflicts=False,
        owner_identity_unresolved=False,
        terminal=False,
        execution_commitment="request_only",
        execution_authority_verified=False,
    ))
    assert verdict.should_auto_promote is True
    assert verdict.suggestion_ready is True
    assert verdict.external_effect_authority is False
    assert "request_is_not_execution_authorization" not in verdict.blockers


def test_legacy_formation_confirmation_cannot_authorize_dispatch():
    result = UnifiedMessageObservation(
        message_id="m-plan",
        task_deltas=[UnifiedTaskDelta(
            intent_key="plan",
            event_type="create", operation="propose_update",
            link_type="new_intent", link_id=None,
            work_relation="independent_work",
            task_kind="coordination_project",
            formation_signal="task_confirmed",
            execution_commitment="approver_confirmation",
            field_ops=[
                TaskFieldOperation(
                    field="title", operation="set", value="试点材料收口",
                    evidence_message_ids=["m-plan"],
                ),
                TaskFieldOperation(
                    field="deliverable", operation="set", value="完整评审包",
                    evidence_message_ids=["m-plan"],
                ),
                TaskFieldOperation(
                    field="deadline", operation="set", value="明天 18:00",
                    evidence_message_ids=["m-plan"],
                ),
            ],
            evidence_message_ids=["m-plan"], confidence=0.95,
        )],
        collaboration_signal=_none_signal(),
    ).to_legacy_intent_result()
    verdict = compile_decision_verdict(result, DecisionPolicyInput(
        formation_policy="auto_authorized",
        group_members=(
            {"id": "a1", "displayName": "安全助手", "actorType": "agent"},
            {"id": "a2", "displayName": "合同助手", "actorType": "agent"},
        ),
        authorized_confirmation_delta_indexes=(0,),
        authorized_execution_delta_indexes=(),
        now=datetime.now(UTC),
    ))
    assert verdict.action != "create_agent_task"

    autonomous_request = result.model_copy(deep=True)
    autonomous_request.canonical_task_deltas[0][
        "execution_commitment"
    ] = "request_only"
    autonomy_verdict = compile_decision_verdict(
        autonomous_request,
        DecisionPolicyInput(
            formation_policy="auto_authorized",
            group_members=(
                {"id": "a1", "displayName": "安全助手", "actorType": "agent"},
                {"id": "a2", "displayName": "合同助手", "actorType": "agent"},
            ),
            authorized_autonomy_request_delta_indexes=(0,),
            now=datetime.now(UTC),
        ),
    )
    assert autonomy_verdict.action == "create_agent_task"
    assert "group_autonomy_policy" in autonomy_verdict.reason_codes


def test_authorized_coordination_uses_multi_agent_system_planning():
    result = UnifiedMessageObservation(
        message_id="m-plan",
        task_deltas=[UnifiedTaskDelta(
            intent_key="plan",
            event_type="create", operation="propose_update",
            link_type="new_intent", link_id=None,
            work_relation="independent_work",
            task_kind="coordination_project",
            formation_signal="task_confirmed",
            execution_commitment="approver_confirmation",
            field_ops=[
                TaskFieldOperation(
                    field="title", operation="set", value="试点材料收口",
                    evidence_message_ids=["m-plan"],
                ),
                TaskFieldOperation(
                    field="deliverable", operation="set", value="完整评审包",
                    evidence_message_ids=["m-plan"],
                ),
                TaskFieldOperation(
                    field="deadline", operation="set", value="明天 18:00",
                    evidence_message_ids=["m-plan"],
                ),
            ],
            evidence_message_ids=["m-plan"], confidence=0.95,
        )],
        collaboration_signal=_none_signal(),
    ).to_legacy_intent_result()
    verdict = compile_decision_verdict(result, DecisionPolicyInput(
        formation_policy="auto_authorized",
        group_members=(
            {"id": "a1", "displayName": "安全助手", "actorType": "agent"},
            {"id": "a2", "displayName": "合同助手", "actorType": "agent"},
        ),
        authorized_execution_delta_indexes=(0,),
        now=datetime.now(UTC),
    ))
    assert verdict.action == "create_agent_task"
    assert verdict.execution_readiness[0]["system_planning_ready"] is True


def test_zero_fact_approval_delta_can_dispatch_exact_runnable_work():
    result = UnifiedMessageObservation(
        message_id="m-approve",
        task_deltas=[UnifiedTaskDelta(
            intent_key="existing-plan",
            event_type="update", operation="propose_update",
            link_type="task", link_id="task-plan",
            work_relation="same_work",
            task_kind="coordination_project",
            formation_signal="task_confirmed",
            execution_commitment="approver_confirmation",
            field_ops=[], evidence_message_ids=["m-approve"],
            reason_codes=["explicit_task_confirmation"], confidence=0.96,
        )],
        collaboration_signal=_none_signal(),
    ).to_legacy_intent_result()
    verdict = compile_decision_verdict(result, DecisionPolicyInput(
        formation_policy="auto_authorized",
        group_members=({
            "id": "agent-plan", "displayName": "处置助手",
            "actorType": "agent",
        },),
        available_work_items=({
            "_record_type": "task", "id": "task-plan",
            "status": "active", "task_kind": "coordination_project",
            "title": "故障处置包", "deliverable": "可执行处置包",
            "deadline": "今天 10:00", "evidence_message_ids": ["m1"],
        },),
        authorized_execution_delta_indexes=(0,),
        now=datetime.now(UTC),
    ))
    assert verdict.action == "create_agent_task"
    assert verdict.selected_agent == "处置助手"


def test_decision_compiler_does_not_intervene_in_human_group_question():
    result = IntentResult(
        message_acts=[MessageAct(
            act_type="question",
            semantic_kind="informational_query",
            operation="open",
            link_type="new_goal",
            goal="你们怎么看",
            requested_effect="read_only",
            evidence_message_ids=["m1"],
            confidence=0.95,
        )],
        execution_decision=ModelExecutionDecision(
            action="skip",
            request_target="human_group",
            addressing_basis="group_human_question",
            kind="none",
            confidence=0.98,
        ),
        canonical_collaboration_signal={"kind": "none"},
    )
    verdict = compile_decision_verdict(result, DecisionPolicyInput(
        formation_policy="auto_authorized",
        group_members=(),
        now=datetime.now(UTC),
    ))
    assert verdict.action == "silence"


def test_decision_compiler_uses_catalog_backed_direct_answer():
    verdict = compile_decision_verdict(
        IntentResult(),
        DecisionPolicyInput(
            formation_policy="auto_authorized",
            group_members=(),
            read_only_assistance={
                "content": "请先检查注册 scope 与租户 allowlist。",
                "target_agent": "平台支持助手",
                "reason_codes": ["typed_read_only_query"],
            },
            now=datetime.now(UTC),
        ),
    )
    assert verdict.action == "direct_answer"
    assert verdict.should_speak is True
    assert verdict.selected_agent == "平台支持助手"


def test_unaddressed_initial_task_waits_but_converged_task_suggests_agent():
    def result_for(reason_code: str) -> IntentResult:
        return UnifiedMessageObservation(
            message_id="m-task",
            task_deltas=[UnifiedTaskDelta(
                intent_key="research",
                event_type="create", operation="propose_update",
                link_type="new_intent", link_id=None,
                work_relation="independent_work", task_kind="research",
                formation_signal="task_confirmed",
                execution_commitment=(
                    "approver_confirmation"
                    if reason_code == "explicit_task_confirmation"
                    else "request_only"
                ),
                field_ops=[
                    TaskFieldOperation(
                        field="title", operation="set", value="竞品价格调研",
                        evidence_message_ids=["m-task"],
                    ),
                    TaskFieldOperation(
                        field="deliverable", operation="set", value="价格对比表",
                        evidence_message_ids=["m-task"],
                    ),
                ],
                evidence_message_ids=["m-task"],
                reason_codes=[reason_code], confidence=0.95,
            )],
            collaboration_signal=_none_signal(),
        ).to_legacy_intent_result()

    policy_input = DecisionPolicyInput(
        formation_policy="auto_authorized",
        group_members=({
            "id": "research", "displayName": "调研助手",
            "actorType": "agent",
            "metadata": {"capabilities": [{"id": "research"}]},
        },),
        authorized_execution_delta_indexes=(0,),
        now=datetime.now(UTC),
    )
    assert compile_decision_verdict(
        result_for("explicit_task_request"), policy_input,
    ).action == "silence"
    assert compile_decision_verdict(
        result_for("explicit_task_confirmation"), policy_input,
    ).action == "suggest_agent_task"


def test_explicit_handoff_resolves_each_delta_to_its_own_agent():
    def delta(key: str, title: str, deliverable: str, capability: str):
        return UnifiedTaskDelta(
            intent_key=key,
            event_type="create", operation="propose_update",
            link_type="new_intent", link_id=None,
            work_relation="independent_work",
            task_kind="document_generation",
            required_capabilities=[capability],
            formation_signal="task_confirmed",
            execution_commitment="agent_handoff",
            field_ops=[
                TaskFieldOperation(
                    field="title", operation="set", value=title,
                    evidence_message_ids=["m-multi"],
                ),
                TaskFieldOperation(
                    field="deliverable", operation="set", value=deliverable,
                    evidence_message_ids=["m-multi"],
                ),
            ],
            evidence_message_ids=["m-multi"],
            reason_codes=["explicit_task_request"], confidence=0.97,
        )

    result = UnifiedMessageObservation(
        message_id="m-multi",
        task_deltas=[
            delta("review", "客户复盘", "复盘报告", "customer_review"),
            delta("meeting", "安排会议", "会议邀请", "schedule_management"),
        ],
        collaboration_signal=CollaborationSignal(
            kind="agent_handoff", target_scope="agent_only", urgency="medium",
            work_ref_type="task_delta", task_delta_index=0,
            evidence_message_ids=["m-multi"],
            reason_codes=["agent_handoff_requested"], confidence=0.98,
        ),
    ).to_legacy_intent_result()
    verdict = compile_decision_verdict(result, DecisionPolicyInput(
        formation_policy="auto_authorized",
        group_members=(
            {
                "id": "review", "name": "客户复盘助手", "actorType": "agent",
                "metadata": {"capabilities": [{"id": "customer_review"}]},
            },
            {
                "id": "calendar", "name": "会议日程助手", "actorType": "agent",
                "metadata": {"capabilities": [{"id": "schedule_management"}]},
            },
        ),
        explicit_handoff_evidence=True,
        authorized_execution_delta_indexes=(0, 1),
        now=datetime.now(UTC),
    ))
    assert verdict.action == "create_agent_task"
    assert verdict.selected_agents_by_delta == (
        "客户复盘助手", "会议日程助手",
    )
    assert all(item["is_runnable"] for item in verdict.execution_readiness)


def test_per_act_agent_targets_support_two_explicit_handoffs_in_one_message():
    def delta(key: str, title: str, deliverable: str, capability: str):
        return UnifiedTaskDelta(
            intent_key=key,
            event_type="create", operation="propose_update",
            link_type="new_intent", link_id=None,
            work_relation="independent_work",
            task_kind="document_generation",
            required_capabilities=[capability],
            formation_signal="task_confirmed",
            execution_commitment="agent_handoff",
            field_ops=[
                TaskFieldOperation(
                    field="title", operation="set", value=title,
                    evidence_message_ids=["m-two-agents"],
                ),
                TaskFieldOperation(
                    field="deliverable", operation="set", value=deliverable,
                    evidence_message_ids=["m-two-agents"],
                ),
            ],
            evidence_message_ids=["m-two-agents"],
            reason_codes=["explicit_task_request"], confidence=0.98,
        )

    result = UnifiedMessageObservation(
        message_id="m-two-agents",
        message_acts=[
            MessageAct(
                act_type="request", semantic_kind="durable_work",
                requested_effect="reversible", durability="durable",
                addressed_agent_ref="分析助手",
                evidence_message_ids=["m-two-agents"], confidence=0.98,
            ),
            MessageAct(
                act_type="request", semantic_kind="durable_work",
                requested_effect="reversible", durability="durable",
                addressed_agent_ref="写作助手",
                evidence_message_ids=["m-two-agents"], confidence=0.98,
            ),
        ],
        task_deltas=[
            delta("analysis", "分析问题", "分析结论", "unknown-analysis"),
            delta("writing", "撰写说明", "说明文档", "unknown-writing"),
        ],
        collaboration_signal=CollaborationSignal(
            kind="agent_handoff", target_scope="agent_only", urgency="medium",
            work_ref_type="task_delta", task_delta_index=0,
            evidence_message_ids=["m-two-agents"],
            reason_codes=["agent_handoff_requested"], confidence=0.98,
        ),
    ).to_legacy_intent_result()
    verdict = compile_decision_verdict(result, DecisionPolicyInput(
        formation_policy="auto_authorized",
        group_members=(
            {"id": "analysis", "name": "分析助手", "actorType": "agent"},
            {"id": "writing", "name": "写作助手", "actorType": "agent"},
        ),
        explicit_execution_targets=("分析助手", "写作助手"),
        authorized_execution_delta_indexes=(0, 1),
        now=datetime.now(UTC),
    ))
    assert verdict.action == "create_agent_task"
    assert verdict.selected_agents_by_delta == ("分析助手", "写作助手")


def test_coordination_project_can_delegate_to_system_planner_by_collective_capability():
    result = UnifiedMessageObservation(
        message_id="m-project",
        task_deltas=[UnifiedTaskDelta(
            intent_key="vendor-onboarding",
            event_type="create", operation="propose_update",
            link_type="new_intent", link_id=None,
            work_relation="independent_work",
            task_kind="coordination_project",
            required_capabilities=["vendor_review", "security_review"],
            formation_signal="task_confirmed",
            execution_commitment="approver_confirmation",
            field_ops=[
                TaskFieldOperation(
                    field="title", operation="set", value="供应商准入评估",
                    evidence_message_ids=["m-project"],
                ),
                TaskFieldOperation(
                    field="objective", operation="set", value="完成供应商准入评估",
                    evidence_message_ids=["m-project"],
                ),
                TaskFieldOperation(
                    field="deliverable", operation="set", value="准入结论包",
                    evidence_message_ids=["m-project"],
                ),
                TaskFieldOperation(
                    field="deadline", operation="set", value="本周五",
                    evidence_message_ids=["m-project"],
                ),
            ],
            evidence_message_ids=["m-project"],
            reason_codes=["explicit_task_request"], confidence=0.97,
        )],
        collaboration_signal=_none_signal(),
    ).to_legacy_intent_result()
    verdict = compile_decision_verdict(result, DecisionPolicyInput(
        formation_policy="auto_authorized",
        group_members=(
            {
                "id": "vendor", "name": "供应商助手", "actorType": "agent",
                "metadata": {"capabilities": [{"id": "vendor_review"}]},
            },
            {
                "id": "security", "name": "安全助手", "actorType": "agent",
                "metadata": {"capabilities": [{"id": "security_review"}]},
            },
        ),
        authorized_execution_delta_indexes=(0,),
        now=datetime.now(UTC),
    ))
    assert verdict.action == "create_agent_task"
    assert verdict.selected_agent is None
    assert verdict.execution_readiness[0]["system_planning_ready"] is True
    assert "system_planning_requested" in verdict.reason_codes


def test_explicit_scoped_handoff_does_not_require_incomplete_parent_to_be_runnable():
    result = UnifiedMessageObservation(
        message_id="m-scoped",
        task_deltas=[UnifiedTaskDelta(
            intent_key="incident-analysis",
            event_type="update", operation="propose_update",
            link_type="task", link_id="incident-1", work_relation="same_work",
            task_kind="general", required_capabilities=["data_analysis"],
            formation_signal="none",
            execution_commitment="agent_handoff",
            field_ops=[TaskFieldOperation(
                field="execution_steps", operation="add",
                value="分析最近一次发布前后的错误率并给出影响范围",
                evidence_message_ids=["m-scoped"],
            )],
            evidence_message_ids=["m-scoped"],
            reason_codes=["agent_handoff_requested"], confidence=0.98,
        )],
        collaboration_signal=CollaborationSignal(
            kind="agent_handoff", target_scope="agent_only", urgency="medium",
            work_ref_type="task", work_ref_id="incident-1",
            task_delta_index=None, evidence_message_ids=["m-scoped"],
            reason_codes=["agent_handoff_requested"], confidence=0.98,
        ),
    ).to_legacy_intent_result()
    verdict = compile_decision_verdict(result, DecisionPolicyInput(
        formation_policy="auto_authorized",
        group_members=({
            "id": "data", "name": "数据助手", "actorType": "agent",
            "metadata": {"capabilities": [{"id": "data_analysis"}]},
        },),
        available_work_items=({
            "_record_type": "task", "id": "incident-1",
            "title": "支付故障处置", "status": "active",
            "evidence_message_ids": ["m-start"],
        },),
        explicit_handoff_evidence=True,
        authorized_execution_delta_indexes=(0,),
        now=datetime.now(UTC),
    ))
    assert verdict.action == "create_agent_task"
    assert verdict.selected_agent == "数据助手"
    assert verdict.execution_readiness[0]["readiness_contract"] == (
        "scoped_agent_handoff.v1"
    )


def test_explicit_scoped_handoff_dispatches_without_formal_confirmation_flag():
    result = UnifiedMessageObservation(
        message_id="m-bounded",
        message_acts=[],
        task_deltas=[UnifiedTaskDelta(
            intent_key="incident-analysis",
            event_type="update", operation="propose_update",
            link_type="candidate", link_id="incident-1",
            work_relation="same_work", task_kind="incident_response",
            required_capabilities=["data_analysis"], formation_signal="none",
            execution_commitment="agent_handoff",
            field_ops=[TaskFieldOperation(
                field="deliverable", operation="set",
                value="15 分钟内给出影响范围",
                evidence_message_ids=["m-bounded"],
            )],
            evidence_message_ids=["m-bounded"],
            reason_codes=["agent_handoff_requested"], confidence=0.98,
        )],
        collaboration_signal=CollaborationSignal(
            kind="agent_handoff", target_scope="agent_only", urgency="high",
            work_ref_type="candidate", work_ref_id="incident-1",
            evidence_message_ids=["m-bounded"],
            reason_codes=["agent_handoff_requested"], confidence=0.98,
        ),
    ).to_legacy_intent_result()
    result.execution_decision = ModelExecutionDecision(
        action="execute_agent", request_target="agent",
        addressing_basis="explicit_agent_mention", kind="task_update",
        confidence=1.0,
    )
    verdict = compile_decision_verdict(result, DecisionPolicyInput(
        formation_policy="auto_authorized",
        group_members=({
            "id": "data", "name": "数据助手", "actorType": "agent",
            "metadata": {"capabilities": [{"id": "data_analysis"}]},
        },),
        explicit_execution_target="数据助手",
        authorized_execution_delta_indexes=(0,),
        available_work_items=({
            "_record_type": "candidate", "id": "incident-1",
            "title": "支付异常分析", "status": "pending",
            "evidence_message_ids": ["m-start"],
        },),
        now=datetime.now(UTC),
    ))
    assert verdict.action == "create_agent_task"
    assert verdict.execution_readiness[0]["readiness_contract"] == (
        "scoped_agent_handoff.v1"
    )


def test_explicit_child_work_title_can_use_exact_parent_as_scope():
    result = UnifiedMessageObservation(
        message_id="m-child-handoff",
        task_deltas=[UnifiedTaskDelta(
            intent_key="whiteboard-excel",
            event_type="create", operation="propose_update",
            link_type="new_intent", link_id=None,
            work_relation="child_work", parent_link_type="goal",
            parent_link_id="goal-whiteboard", task_kind="document_generation",
            required_capabilities=["report_generation"],
            formation_signal="task_confirmed",
            execution_commitment="agent_handoff",
            field_ops=[
                TaskFieldOperation(
                    field="title", operation="set",
                    value="整理需求清单为 Excel 并上传",
                    evidence_message_ids=["m-child-handoff"],
                ),
                TaskFieldOperation(
                    field="owner", operation="set", value="文档助手",
                    evidence_message_ids=["m-child-handoff"],
                ),
            ],
            evidence_message_ids=["m-child-handoff"],
            reason_codes=[
                "explicit_task_request", "explicit_deliverable",
                "agent_handoff_requested",
            ], confidence=0.98,
        )],
        collaboration_signal=_none_signal(),
    ).to_legacy_intent_result()
    result.execution_decision = ModelExecutionDecision(
        action="execute_agent", request_target="agent",
        addressing_basis="explicit_agent_mention", kind="durable",
        confidence=1.0,
    )
    verdict = compile_decision_verdict(result, DecisionPolicyInput(
        formation_policy="auto_authorized",
        group_members=({
            "id": "doc", "name": "文档助手", "actorType": "agent",
            "metadata": {"capabilities": [{"id": "report_generation"}]},
        },),
        explicit_execution_target="文档助手",
        authorized_execution_delta_indexes=(0,),
        now=datetime.now(UTC),
    ))
    assert verdict.action == "create_agent_task"
    assert verdict.execution_readiness[0]["readiness_contract"] == (
        "explicit_agent_handoff.v1"
    )


def test_human_rejection_resolves_same_message_risk_without_repeating_warning():
    result = UnifiedMessageObservation(
        message_id="m-reject",
        task_deltas=[UnifiedTaskDelta(
            intent_key="unsafe-launch",
            event_type="update", operation="propose_update",
            link_type="task", link_id="launch-1", work_relation="same_work",
            task_kind="general", formation_signal="task_rejected",
            execution_commitment="cancellation",
            field_ops=[], evidence_message_ids=["m-reject"],
            reason_codes=["explicit_task_rejection"], confidence=0.99,
        )],
        collaboration_signal=CollaborationSignal(
            kind="material_risk", target_scope="group", urgency="high",
            work_ref_type="task", work_ref_id="launch-1",
            task_delta_index=None, evidence_message_ids=["m-reject"],
            reason_codes=["risk_or_blocker"], confidence=0.99,
        ),
    ).to_legacy_intent_result()
    verdict = compile_decision_verdict(result, DecisionPolicyInput(
        formation_policy="auto_authorized", group_members=(),
        now=datetime.now(UTC),
    ))
    assert verdict.action == "silence"


def test_current_safety_constraint_does_not_trigger_echo_risk_reminder():
    result = UnifiedMessageObservation(
        message_id="m-boundary",
        task_deltas=[UnifiedTaskDelta(
            intent_key="vendor-pilot", event_type="decision",
            operation="propose_update", link_type="candidate",
            link_id="vendor-1", work_relation="same_work",
            task_kind="incident_response", formation_signal="none",
            execution_commitment="none",
            field_ops=[TaskFieldOperation(
                field="constraints", operation="add",
                value="仅限隔离试点，不得生产上线",
                evidence_message_ids=["m-boundary"],
            )],
            evidence_message_ids=["m-boundary"],
            reason_codes=["explicit_constraint", "risk_or_blocker"],
            confidence=0.95,
        )],
        collaboration_signal=CollaborationSignal(
            kind="material_risk", target_scope="group", urgency="high",
            work_ref_type="candidate", work_ref_id="vendor-1",
            blocking_fields=["constraints"],
            evidence_message_ids=["m-boundary"],
            reason_codes=["risk_or_blocker"], confidence=0.95,
        ),
    ).to_legacy_intent_result()
    verdict = compile_decision_verdict(result, DecisionPolicyInput(
        formation_policy="auto_authorized", group_members=(),
        now=datetime.now(UTC),
    ))
    assert verdict.action == "silence"


def test_high_urgency_material_risk_requires_immediate_reply():
    result = UnifiedMessageObservation(
        message_id="m-risk",
        task_deltas=[],
        collaboration_signal=CollaborationSignal(
            kind="material_risk", target_scope="group", urgency="high",
            work_ref_type="task", work_ref_id="launch-1",
            task_delta_index=None, evidence_message_ids=["m-risk"],
            reason_codes=["risk_or_blocker"], confidence=0.99,
        ),
    ).to_legacy_intent_result()
    verdict = compile_decision_verdict(result, DecisionPolicyInput(
        formation_policy="auto_authorized", group_members=(),
        now=datetime.now(UTC),
    ))
    assert verdict.action == "risk_reminder"


def test_readiness_can_remove_collection_fact_without_unbound_value():
    readiness = evaluate_delta_readiness(
        [{
            "event_type": "update", "link_type": "task",
            "link_id": "task-1", "work_relation": "same_work",
            "task_kind": "general", "formation_signal": "none",
            "field_ops": [{
                "field": "scope", "operation": "remove", "value": "录像组件",
            }],
            "evidence_message_ids": ["m-remove"],
        }],
        group_members=(),
        available_work_items=({
            "_record_type": "task", "id": "task-1", "status": "active",
            "title": "白板需求", "scope": ["录像组件", "便利贴组件"],
            "evidence_message_ids": ["m-start"],
        },),
    )
    assert readiness[0]["actionable"] is True


def test_generic_update_preserves_persisted_task_family_readiness_contract():
    readiness = evaluate_delta_readiness(
        [{
            "event_type": "update", "link_type": "task",
            "link_id": "project-1", "work_relation": "same_work",
            "task_kind": "general", "formation_signal": "task_confirmed",
            "field_ops": [{
                "field": "acceptance_criteria", "operation": "add",
                "value": "评审通过", "evidence_message_ids": ["m-update"],
            }],
            "evidence_message_ids": ["m-update"],
        }],
        group_members=(),
        available_work_items=({
            "_record_type": "task", "id": "project-1",
            "task_kind": "coordination_project", "status": "active",
            "title": "迁移计划", "deadline": "周五",
            "evidence_message_ids": ["m-start"],
        },),
    )
    assert readiness[0]["task_kind"] == "coordination_project"
    assert readiness[0]["readiness_contract"] == "coordination_project.v1"
    assert readiness[0]["is_runnable"] is False
    assert "deliverable" in readiness[0]["missing_fields"]


def test_policy_selected_child_work_can_be_an_agent_task_execution_root():
    events = [
        TaskEvent.model_validate({
            "event_type": "create", "operation": "propose_update",
            "link_type": "new_intent", "work_relation": "child_work",
            "parent_link_type": "candidate", "parent_link_id": "parent-1",
            "task_kind": "document_generation",
            "formation_signal": "task_confirmed",
            "task_description": {
                "title": f"子任务{index}", "deliverable": "交付物",
            },
            "evidence_message_ids": ["m-child"], "confidence": 0.9,
        })
        for index in range(2)
    ]
    selected = _select_primary_agent_task_event_index(
        events, preferred_indexes={0, 1},
    )
    assert selected in {0, 1}
    assert _select_primary_agent_task_event_index(events) is None


def test_confirmed_existing_work_scores_merged_state_not_only_current_delta():
    result = UnifiedMessageObservation(
        message_id="m-confirm",
        task_deltas=[UnifiedTaskDelta(
            intent_key="research",
            event_type="update", operation="propose_update",
            link_type="task", link_id="task-1", work_relation="same_work",
            task_kind="research", required_capabilities=["research"],
            formation_signal="task_confirmed",
            execution_commitment="approver_confirmation",
            field_ops=[TaskFieldOperation(
                field="deadline", operation="set", value="明天中午",
                evidence_message_ids=["m-confirm"],
            )],
            evidence_message_ids=["m-confirm"],
            reason_codes=["explicit_task_confirmation"], confidence=0.97,
        )],
        collaboration_signal=_none_signal(),
    ).to_legacy_intent_result()
    verdict = compile_decision_verdict(result, DecisionPolicyInput(
        formation_policy="auto_authorized",
        group_members=({
            "id": "research", "name": "调研助手", "actorType": "agent",
            "metadata": {"capabilities": [{"id": "research"}]},
        },),
        available_work_items=({
            "_record_type": "task", "id": "task-1", "status": "active",
            "title": "竞品价格调研", "deliverable": "一页价格对比表",
            "evidence_message_ids": ["m1"],
        },),
        authorized_execution_delta_indexes=(0,),
        now=datetime.now(UTC),
    ))
    assert verdict.action == "suggest_agent_task"
    assert verdict.execution_readiness[0]["is_runnable"] is True
    assert verdict.selected_agent == "调研助手"


def test_converged_existing_incident_dispatches_capable_agent_without_chat_reply():
    result = UnifiedMessageObservation(
        message_id="m-incident-confirm",
        task_deltas=[UnifiedTaskDelta(
            intent_key="incident",
            event_type="update", operation="propose_update",
            link_type="candidate", link_id="candidate-incident",
            work_relation="same_work", task_kind="incident_response",
            required_capabilities=["incident_analysis"],
            formation_signal="task_confirmed",
            execution_commitment="approver_confirmation",
            field_ops=[TaskFieldOperation(
                field="execution_steps", operation="add",
                value="按已收敛方案继续排查并在九点四十五更新客户",
                evidence_message_ids=["m-incident-confirm"],
            )],
            evidence_message_ids=["m-incident-confirm"],
            reason_codes=[
                "explicit_task_confirmation", "natural_execution_commitment",
            ],
            confidence=0.96,
        )],
        collaboration_signal=_none_signal(),
    ).to_legacy_intent_result()
    verdict = compile_decision_verdict(result, DecisionPolicyInput(
        formation_policy="auto_authorized",
        group_members=({
            "id": "incident-agent", "name": "故障分析助手",
            "actorType": "agent",
            "metadata": {"capabilities": [{"id": "incident_analysis"}]},
        },),
        available_work_items=({
            "_record_type": "candidate", "id": "candidate-incident",
            "status": "active", "title": "支付异常恢复",
            "objective": "恢复支付并确定影响范围",
            "deliverable": "处置结论与客户更新",
            "deadline": "09:45",
            "acceptance_criteria": ["支付恢复且客户收到更新"],
            "constraints": ["不得泄露客户数据"],
            "dependencies": ["受影响客户名单"],
            "risks": ["客户升级投诉"],
            "required_capabilities": ["incident_analysis"],
            "evidence_message_ids": ["m-start"],
        },),
        authorized_execution_delta_indexes=(0,),
        now=datetime.now(UTC),
    ))
    assert verdict.action == "create_agent_task"
    assert verdict.should_speak is False
    assert verdict.selected_agent == "故障分析助手"


def test_decision_compiler_does_not_authorize_incomplete_calendar_effect():
    observation = UnifiedMessageObservation(
        message_id="calendar-incomplete",
        addressed_agent_ref="日程助手",
        task_deltas=[UnifiedTaskDelta(
            intent_key="calendar",
            event_type="create",
            operation="propose_update",
            link_type="new_intent",
            link_id=None,
            work_relation="independent_work",
            task_kind="calendar_change",
            formation_signal="task_confirmed",
            execution_commitment="agent_handoff",
            field_ops=[
                TaskFieldOperation(
                    field="title", operation="set", value="创建评审会",
                    evidence_message_ids=["calendar-incomplete"],
                ),
                TaskFieldOperation(
                    field="deadline", operation="set", value="下周二十点",
                    evidence_message_ids=["calendar-incomplete"],
                ),
            ],
            evidence_message_ids=["calendar-incomplete"],
            reason_codes=["explicit_task_request"],
            confidence=0.98,
        )],
        collaboration_signal=_none_signal(),
    )
    result = observation.to_legacy_intent_result()
    verdict = compile_decision_verdict(
        result,
        DecisionPolicyInput(
            formation_policy="auto_authorized",
            group_members=({
                "id": "calendar-agent",
                "name": "日程助手",
                "actorType": "agent",
                "metadata": {
                    "capabilities": [{"id": "schedule_management"}],
                },
            },),
            explicit_execution_target="日程助手",
            authorized_execution_delta_indexes=(0,),
            now=datetime.now(UTC),
        ),
    )
    assert verdict.action == "suggest_agent_task"
    assert verdict.execution_readiness[0]["is_runnable"] is False
    assert "calendar_parameters" in verdict.execution_readiness[0][
        "missing_fields"
    ]
    apply_decision_verdict(result, verdict)
    assert result.gm_agent_decision.action == "suggest_agent_task"


def test_work_stream_projects_one_identity_across_goal_candidate_and_task():
    streams = project_work_streams(
        goals=[{"id": "g1", "work_intent_id": "w1", "goal": "交付报告"}],
        candidates=[{
            "id": "c1", "work_intent_id": "w1", "title": "报告",
            "status": "merged",
        }],
        tasks=[{
            "id": "t1", "work_intent_id": "w1", "title": "报告",
            "status": "in_progress", "revision": 3,
        }],
    )
    assert len(streams) == 1
    assert streams[0]["id"] == "w1"
    assert streams[0]["phase"] == "running"
    assert streams[0]["active_record"] == {"type": "task", "id": "t1"}


def test_engine_v5_deterministic_route_has_no_legacy_repair_chain(monkeypatch):
    monkeypatch.setenv("GM_AGENT_INTENT_PIPELINE_VERSION", "5")
    engine = GMAgentEngine()
    response = asyncio.run(engine.ingest_message({
        "id": "weekday",
        "groupId": "g1",
        "author": "张三",
        "authorType": "human",
        "text": "今天是星期几",
        "timestamp": "2026-08-17T10:00:00+08:00",
    }, force_mock=True))
    assert response["routing"]["contractVersion"] == "5.2"
    assert response["model"]["provider_call_count"] == 0
    assert response["model"]["cross_contract_retry_count"] == 0
    assert response["model"]["policy_compiler"]["readsSourceText"] is False
    assert response["merge_result"]["decision"]["action"] == "group_sync"


def test_v5_reducer_treats_nullable_confirmation_indexes_as_empty():
    assert _verified_confirmation_delta_indexes({
        "semantic_contract_version": "5.2",
        "formation_evidence": {"confirmed_delta_indexes": None},
    }) == set()


def test_transport_normalizes_nullable_reference_without_semantic_repair():
    canonicalizations = []
    parsed = _parse_unified_output(json.dumps({
        "schema_version": "5.2",
        "message_results": [{
            "message_id": "m1",
            "message_acts": [],
            "addressed_agent_ref": None,
            "task_deltas": [],
            "context_links": [],
            "collaboration_signal": {
                "kind": "none", "target_user": None,
                "target_scope": "agent_only", "urgency": "low",
                "work_ref_type": "none", "work_ref_id": "",
                "task_delta_index": None, "blocking_fields": [],
                "evidence_message_ids": [], "reason_codes": [],
                "reason": "", "confidence": 1.0,
            },
        }],
    }, ensure_ascii=False), canonicalizations)
    assert parsed.message_results[0].collaboration_signal.work_ref_id is None
    assert canonicalizations == [
        "normalized_empty_collaboration_work_ref_id_to_null",
        "canonicalized_unified_task_delta_envelope",
    ]


def test_transport_has_one_audited_alias_table_for_misplaced_task_kind():
    payload = {
        "schema_version": "5.2",
        "message_results": [{
            "message_acts": [{"semantic_kind": "calendar_change"}],
            "task_deltas": [],
            "context_links": [],
            "collaboration_signal": {"kind": "none"},
        }],
    }
    canonicalizations = []
    _canonicalize_unified_transport(payload, canonicalizations)
    assert payload["message_results"][0]["message_acts"][0][
        "semantic_kind"
    ] == "one_shot_action"
    assert canonicalizations == [
        "normalized_task_kind_in_message_act_semantic_kind:"
        "calendar_change->one_shot_action"
    ]


def test_transport_prefers_exact_task_delta_index_over_redundant_ref_id():
    payload = {
        "schema_version": "5.2",
        "message_results": [{
            "message_acts": [],
            "task_deltas": [],
            "context_links": [],
            "collaboration_signal": {
                "kind": "agent_handoff",
                "work_ref_type": "task_delta",
                "work_ref_id": "0",
                "task_delta_index": 0,
            },
        }],
    }
    canonicalizations = []
    _canonicalize_unified_transport(payload, canonicalizations)
    assert payload["message_results"][0]["collaboration_signal"][
        "work_ref_id"
    ] is None
    assert canonicalizations == [
        "cleared_redundant_task_delta_work_ref_id",
        "canonicalized_unified_task_delta_envelope",
    ]


def test_transport_repairs_exact_reference_type_from_context_allowlist():
    payload = {
        "work_items": [{"type": "goal", "id": "goal-exact"}],
    }
    data = {
        "message_results": [{
            "task_deltas": [{
                "link_type": "task", "link_id": "goal-exact",
            }],
            "collaboration_signal": {
                "kind": "none", "work_ref_type": "task",
                "work_ref_id": "goal-exact",
            },
        }],
    }
    canonicalizations: list[str] = []
    _canonicalize_context_reference_types(
        data, payload, canonicalizations,
    )
    result = data["message_results"][0]
    assert result["task_deltas"][0]["link_type"] == "goal"
    assert result["collaboration_signal"]["work_ref_type"] == "goal"
    assert canonicalizations == [
        "normalized_exact_context_reference_type:task->goal",
        "normalized_exact_context_reference_type:task->goal",
    ]


def test_v5_explicit_agent_request_materializes_one_canonical_execution_envelope(
    monkeypatch,
):
    monkeypatch.setenv("GM_AGENT_INTENT_PIPELINE_VERSION", "5")
    monkeypatch.setenv("GM_AGENT_TASK_FORMATION_POLICY", "auto_authorized")
    message = ChatMessage.model_validate({
        "id": "m-research",
        "groupId": "g-research",
        "author": "张三",
        "authorType": "human",
        "text": "@研究助手 帮我调研三家主流智能体平台，明天下午给一页对比表。",
        "timestamp": "2026-08-17T10:00:00+08:00",
    })
    observation = UnifiedMessageObservation(
        message_id=message.id,
        addressed_agent_ref="研究助手",
        message_acts=[MessageAct(
            act_type="request",
            semantic_kind="transformation_request",
            operation="open",
            link_type="new_goal",
            goal="调研主流智能体平台并交付对比表",
            requested_effect="reversible",
            durability="durable",
            required_capabilities=["research"],
            evidence_message_ids=[message.id],
            confidence=0.98,
        )],
        task_deltas=[UnifiedTaskDelta(
            intent_key="research-platforms",
            event_type="create",
            operation="propose_update",
            link_type="new_intent",
            link_id=None,
            work_relation="independent_work",
            task_kind="research",
            formation_signal="task_confirmed",
            execution_commitment="agent_handoff",
            field_ops=[
                TaskFieldOperation(
                    field="title", operation="set",
                    value="主流智能体平台调研",
                    evidence_message_ids=[message.id],
                ),
                TaskFieldOperation(
                    field="objective", operation="set",
                    value="调研三家主流智能体平台",
                    evidence_message_ids=[message.id],
                ),
                TaskFieldOperation(
                    field="deliverable", operation="set",
                    value="一页对比表",
                    evidence_message_ids=[message.id],
                ),
                TaskFieldOperation(
                    field="deadline", operation="set",
                    value="明天下午",
                    evidence_message_ids=[message.id],
                ),
                TaskFieldOperation(
                    field="scope", operation="add",
                    value="三家主流智能体平台",
                    semantic_key="scope.platforms",
                    evidence_message_ids=[message.id],
                ),
            ],
            evidence_message_ids=[message.id],
            reason_codes=["explicit_task_request"],
            reason_summary="用户明确要求执行调研并交付成果",
            confidence=0.98,
        )],
        collaboration_signal=_none_signal(),
    )
    result = observation.to_legacy_intent_result()
    engine = GMAgentEngine(group_members=[
        {"id": "human-zhang", "name": "张三", "actorType": "human"},
        {
            "id": "agent-research",
            "name": "研究助手",
            "actorType": "agent",
            "metadata": {"capabilities": [{"id": "research"}]},
        },
    ])
    engine.store.add_message(message)
    response = engine._apply_intent_result(
        message,
        prefilter_message(message),
        result,
        {
            "semantic_contract_version": "5.2",
            "intent_contract_version": "3.0",
            "explicit_execution_target": observation.addressed_agent_ref,
            "formation_evidence": {
                "authority": "unified_semantic_observation",
                "confirmed_delta_indexes": [0],
            },
            "work_identity_envelope": {
                "schema_version": "2.0",
                "strict_existing_ref_allowlist": True,
                "eligible_existing_refs": [],
                "eligible_goal_context_refs": [],
                "mode": "minimal_work_view",
            },
            "task_projection_guard": {
                "required": False,
                "satisfied": True,
                "authority": "single_observation_no_cross_contract_guard",
            },
            "provider": "fixture",
            "model": "fixture",
        },
    )
    snapshot = response["snapshot"]
    assert response["merge_result"]["decision"]["action"] == "create_agent_task"
    assert len(snapshot["tasks"]) == 1
    assert len(snapshot["agent_tasks"]) == 1
    assert snapshot["agent_tasks"][0]["target_agent"] == "研究助手"
    assert response["model"]["explicit_execution_target"] == "研究助手"
    assert len(snapshot["work_streams"]) == 1, json.dumps(
        snapshot["work_streams"], ensure_ascii=False, indent=2
    )
    assert response["model"]["legacy_action_mutators"]["executed"] is False
    assert len(
        response["model"]["lifecycle_projection"]["suppressedDuplicateGoalActs"]
    ) == 1
