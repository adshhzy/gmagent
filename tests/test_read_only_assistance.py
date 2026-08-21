from __future__ import annotations

from gmagent.read_only_assistance import decide_read_only_assistance
from gmagent.schema import (
    ChatMessage,
    IntentResult,
    MessageAct,
    ModelExecutionDecision,
    TaskEvent,
)
from gmagent.state_merger import TaskStateStore


def _members(*, custom_policy: dict | None = None) -> list[dict]:
    capability: dict = {
        "id": "agent_registration_troubleshooting",
        "name": "Agent 注册权限排障",
    }
    if custom_policy is not None:
        capability["interaction_policy"] = custom_policy
    return [
        {"id": "human-owner", "name": "项目负责人", "actor_type": "human"},
        {
            "id": "platform-support",
            "name": "平台支持助手",
            "actor_type": "agent",
            "metadata": {"capabilities": [capability]},
        },
    ]


def _diagnostic_intent(message_id: str = "m1") -> IntentResult:
    return IntentResult(
        message_acts=[MessageAct(
            act_type="question",
            semantic_kind="diagnostic_request",
            operation="open",
            link_type="new_goal",
            goal_key="registration-diagnostic",
            requested_effect="read_only",
            durability="session",
            required_capabilities=["agent_registration_troubleshooting"],
            evidence_message_ids=[message_id],
            confidence=0.9,
        )],
        execution_decision=ModelExecutionDecision(
            action="skip",
            request_target="human_group",
            addressing_basis="group_human_question",
            reason_codes=["group_human_question"],
            confidence=0.9,
        ),
    )


def test_exact_typed_diagnostic_gets_catalog_backed_safe_first_response() -> None:
    directive = decide_read_only_assistance(
        _diagnostic_intent(),
        group_members=_members(),
    )

    assert directive is not None
    assert directive.action == "direct_answer"
    assert directive.target_agent == "平台支持助手"
    assert directive.capability_id == "agent_registration_troubleshooting"
    assert "权限与租户配置" in directive.content
    assert directive.profile_source == "builtin_capability_catalog"


def test_typed_agent_query_gets_same_side_effect_free_first_response() -> None:
    intent = _diagnostic_intent()
    intent.execution_decision = ModelExecutionDecision(
        action="execute_agent",
        request_target="agent",
        addressing_basis="explicit_assistant_request",
        kind="query",
        reason_codes=["explicit_assistant_request"],
        confidence=0.9,
    )

    directive = decide_read_only_assistance(
        intent,
        group_members=_members(),
    )

    assert directive is not None
    assert directive.action == "direct_answer"
    assert directive.target_agent == "平台支持助手"


def test_write_capable_agent_execution_never_uses_read_only_answer_lane() -> None:
    intent = _diagnostic_intent()
    intent.execution_decision = ModelExecutionDecision(
        action="execute_agent",
        request_target="agent",
        addressing_basis="explicit_assistant_request",
        kind="durable",
        reason_codes=["explicit_assistant_request"],
        confidence=0.9,
    )

    assert decide_read_only_assistance(
        intent,
        group_members=_members(),
    ) is None


def test_group_capability_profile_overrides_builtin_guidance() -> None:
    directive = decide_read_only_assistance(
        _diagnostic_intent(),
        group_members=_members(custom_policy={
            "mode": "safe_first_response",
            "initial_response": "先检查测试环境的租户绑定。",
        }),
    )

    assert directive is not None
    assert directive.content == "先检查测试环境的租户绑定。"
    assert directive.profile_source == "group_capability_catalog"


def test_explicit_human_mention_preserves_human_to_human_conversation() -> None:
    directive = decide_read_only_assistance(
        _diagnostic_intent(),
        group_members=_members(),
        mentions=["项目负责人"],
    )

    assert directive is None


def test_capable_human_author_suppresses_duplicate_safe_first_response() -> None:
    members = [
        {
            "id": "platform-human",
            "name": "平台工程师",
            "actor_type": "human",
            "role": "platform_engineer",
        },
        *_members(),
    ]
    directive = decide_read_only_assistance(
        _diagnostic_intent(),
        group_members=members,
        author="平台工程师",
    )
    assert directive is None


def test_same_message_diagnostic_candidate_keeps_safe_answer_lane() -> None:
    intent = _diagnostic_intent()
    intent.task_events = [TaskEvent(
        event_type="create",
        operation="propose_update",
        link_type="new_intent",
        formation_signal="task_proposed",
        task_title="排查 Agent 注册问题",
        evidence_message_ids=["m1"],
        confidence=0.9,
    )]

    assert decide_read_only_assistance(
        intent,
        group_members=_members(),
    ) is not None


def test_confirmed_task_event_does_not_use_read_only_answer_lane() -> None:
    intent = _diagnostic_intent()
    intent.task_events = [TaskEvent(
        event_type="create",
        operation="require_confirmation",
        link_type="new_intent",
        formation_signal="task_confirmed",
        task_title="排查 Agent 注册问题",
        evidence_message_ids=["m1"],
        reason_codes=["authorized_decision"],
        confidence=0.9,
    )]

    assert decide_read_only_assistance(
        intent,
        group_members=_members(),
    ) is None


def test_unknown_capability_fails_closed_without_generic_answer() -> None:
    intent = _diagnostic_intent()
    intent.message_acts[0].required_capabilities = ["unknown_support"]

    assert decide_read_only_assistance(
        intent,
        group_members=_members(),
    ) is None


def test_state_merger_projects_typed_assistance_to_outbound_decision() -> None:
    store = TaskStateStore(group_members=_members())
    message = ChatMessage(
        id="m1",
        groupId="support-group",
        author="新人",
        text="任意自然语言由模型负责理解；策略层不读取本字段。",
        timestamp="2026-08-17T10:00:00+08:00",
    )
    store.add_message(message)

    merged = store.merge_intent(
        message,
        _diagnostic_intent(),
        {
            "provider": "test",
            "model": "typed-fixture",
            "model_execution_decision": _diagnostic_intent()
            .execution_decision.model_dump(),
        },
    )

    plan = merged["actionPlan"]
    interaction = plan["effective_interaction_commands"][0]
    assert interaction["interaction_type"] == "direct_answer"
    assert interaction["effect_authority"] == "deterministic_interaction_policy"
    assert merged["decision"]["action"] == "direct_answer"
    assert merged["decision"]["external_action"] == "group_message"
    assert "权限与租户配置" in merged["decision"]["message_draft"]


def test_read_only_assistance_dedupes_by_capability_across_transient_goals() -> None:
    store = TaskStateStore(group_members=_members())
    first = ChatMessage(
        id="m1",
        groupId="support-group",
        author="新人",
        text="第一次权限诊断问题",
        timestamp="2026-08-17T10:00:00+08:00",
    )
    second = ChatMessage(
        id="m2",
        groupId="support-group",
        author="新人",
        text="同一能力范围内的后续诊断问题",
        timestamp="2026-08-17T10:01:00+08:00",
    )
    store.add_message(first)
    first_merged = store.merge_intent(
        first,
        _diagnostic_intent("m1"),
        {
            "provider": "test",
            "model": "typed-fixture",
            "model_execution_decision": _diagnostic_intent("m1")
            .execution_decision.model_dump(),
        },
    )
    store.add_message(second)
    second_merged = store.merge_intent(
        second,
        _diagnostic_intent("m2"),
        {
            "provider": "test",
            "model": "typed-fixture",
            "model_execution_decision": _diagnostic_intent("m2")
            .execution_decision.model_dump(),
        },
    )

    assert first_merged["decision"]["action"] == "direct_answer"
    assert second_merged["decision"]["action"] == "silence"
    verdicts = second_merged["llmCall"]["goal_intervention_policy"]["verdicts"]
    assert verdicts[0]["reason"] == "duplicate_intervention_for_goal"
    assert (
        first_merged["decision"]["intervention_fingerprint"]
        == second_merged["decision"]["intervention_fingerprint"]
    )
