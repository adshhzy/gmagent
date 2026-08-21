from __future__ import annotations

from types import SimpleNamespace

from gmagent.group_member_policy import (
    is_human_member,
    member_actor_type,
    resolve_agent_for_capabilities,
    resolve_human_reference,
)


def test_legacy_untyped_named_member_is_treated_as_human() -> None:
    member = {"name": "市场-阿宁", "role": "marketing_lead"}

    assert member_actor_type(member) == "human"
    assert is_human_member(member) is True


def test_human_reference_uses_exact_directory_identity() -> None:
    members = [
        {"id": "human-support", "name": "客服负责人", "actor_type": "human"},
        {"id": "agent-support", "name": "客服助手", "actor_type": "agent"},
    ]

    assert resolve_human_reference(members, "human-support") == "客服负责人"
    assert resolve_human_reference(members, "客服负责人") == "客服负责人"
    assert resolve_human_reference(members, "客服助手") is None
from gmagent.schema import (
    ChatMessage,
    ContextLink,
    IntentResult,
    MessageAct,
    ModelExecutionDecision,
    TaskEvent,
)
from gmagent.state_merger import TaskStateStore, _assign_candidate_participants
from gmagent.engine import (
    _build_work_identity_envelope,
    _identity_envelope_violations,
    _project_resolved_native_identity,
    _reconcile_native_message_act_with_exact_task_goal,
    _resolve_native_identity_before_validation,
    _scope_prompt_state_to_identity_envelope,
)
from gmagent.routing import RoutingContext
from gmagent.work_identity import WorkIdentityResolver


def _message(text: str) -> ChatMessage:
    return ChatMessage(
        id="m2", groupId="g", author="负责人", text=text,
        timestamp="2026-08-16T10:00:00+08:00",
    )


def _candidate(candidate_id: str, title: str) -> dict:
    return {
        "id": candidate_id,
        "status": "pending",
        "event": {"task_description": {"title": title}},
    }


def test_blocking_collaboration_requires_typed_work_reference() -> None:
    result = IntentResult(
        canonical_collaboration_signal={
            "kind": "blocking_ambiguity",
            "work_ref_type": "none",
        },
    )
    envelope = {
        "strict_existing_ref_allowlist": True,
        "eligible_existing_refs": [],
        "eligible_goal_context_refs": [],
    }

    violations = _identity_envelope_violations(result, envelope)

    assert [item["reason"] for item in violations] == [
        "blocking_collaboration_requires_work_reference"
    ]


def test_blocking_collaboration_can_reference_current_task_delta() -> None:
    result = IntentResult(
        canonical_task_deltas=[{"link_type": "new_intent"}],
        canonical_collaboration_signal={
            "kind": "blocking_ambiguity",
            "work_ref_type": "task_delta",
            "task_delta_index": 0,
            "blocking_fields": ["scope"],
        },
    )
    envelope = {
        "strict_existing_ref_allowlist": True,
        "eligible_existing_refs": [],
        "eligible_goal_context_refs": [],
    }

    assert _identity_envelope_violations(result, envelope) == []


def test_cancellation_binds_unique_candidate_from_cited_evidence() -> None:
    result = IntentResult(
        canonical_task_deltas=[{
            "event_type": "cancel",
            "link_type": "new_intent",
            "link_id": None,
            "work_relation": "independent_work",
            "formation_signal": "task_rejected",
            "field_ops": [{"evidence_message_ids": ["m1", "m2"]}],
            "evidence_message_ids": ["m2"],
        }],
        task_events=[TaskEvent(
            event_type="cancel",
            operation="require_confirmation",
            link_type="new_intent",
            work_relation="independent_work",
            formation_signal="task_rejected",
            task_description={"title": "直接接入生产"},
            evidence_message_ids=["m2"],
        )],
    )
    candidate = _candidate("candidate-production", "直接接入生产")
    candidate["origin_message_id"] = "m1"
    candidate["event"]["evidence_message_ids"] = ["m1"]

    resolutions = WorkIdentityResolver().reconcile_terminal_candidate_provenance(
        result,
        current_message_id="m2",
        candidates=[candidate],
        tasks={},
    )

    assert resolutions[0]["resolved_link_id"] == "candidate-production"
    assert result.canonical_task_deltas[0]["link_type"] == "candidate"
    assert result.task_events[0].link_id == "candidate-production"


def test_identity_envelope_rejects_duplicate_deltas_for_one_resolved_work() -> None:
    result = IntentResult(
        canonical_task_deltas=[
            {
                "event_type": "update",
                "link_type": "candidate",
                "link_id": "candidate-access",
                "work_relation": "same_work",
                "field_ops": [{"field": "deadline"}],
            },
            {
                "event_type": "update",
                "link_type": "candidate",
                "link_id": "candidate-access",
                "work_relation": "same_work",
                "field_ops": [{"field": "scope"}],
            },
        ],
        task_events=[
            TaskEvent(
                event_type="update",
                operation="require_confirmation",
                link_type="candidate",
                link_id="candidate-access",
                task_description={"title": "权限排障"},
            ),
            TaskEvent(
                event_type="update",
                operation="require_confirmation",
                link_type="candidate",
                link_id="candidate-access",
                task_description={"title": "补充接入说明"},
            ),
        ],
    )
    envelope = {
        "strict_existing_ref_allowlist": True,
        "eligible_existing_refs": [
            {"type": "candidate", "id": "candidate-access"},
        ],
        "eligible_goal_context_refs": [],
    }

    violations = _identity_envelope_violations(result, envelope)

    duplicate = [
        item
        for item in violations
        if item.get("reason") == "duplicate_resolved_work_delta"
    ]
    assert duplicate == [{
        "event_index": 1,
        "path": "task_deltas[1].link_id",
        "type": "candidate",
        "id": "candidate-access",
        "reason": "duplicate_resolved_work_delta",
        "first_event_index": 0,
    }]


def test_identity_envelope_rejects_distinct_goal_deltas_collapsed_to_candidate() -> None:
    """The invariant owns post-resolution identity, not provider input IDs."""

    result = IntentResult(
        canonical_task_deltas=[
            {
                "event_type": "update",
                "link_type": "goal",
                "link_id": "goal-access-delivery",
                "work_relation": "same_work",
                "field_ops": [{"field": "deadline"}],
            },
            {
                "event_type": "update",
                "link_type": "goal",
                "link_id": "goal-access-context",
                "work_relation": "same_work",
                "field_ops": [{"field": "constraints"}],
            },
        ],
        # WorkIdentityResolver has proven that both Goal projections belong to
        # the same durable Candidate lineage.
        task_events=[
            TaskEvent(
                event_type="update",
                operation="require_confirmation",
                link_type="candidate",
                link_id="candidate-access",
                task_description={"title": "权限排障"},
            ),
            TaskEvent(
                event_type="update",
                operation="require_confirmation",
                link_type="candidate",
                link_id="candidate-access",
                task_description={"title": "安全约束补充"},
            ),
        ],
    )
    envelope = {
        "strict_existing_ref_allowlist": True,
        "eligible_existing_refs": [
            {"type": "candidate", "id": "candidate-access"},
        ],
        "eligible_goal_context_refs": [
            {"id": "goal-access-delivery"},
            {"id": "goal-access-context"},
        ],
    }

    duplicate = [
        item
        for item in _identity_envelope_violations(result, envelope)
        if item.get("reason") == "duplicate_resolved_work_delta"
    ]

    assert duplicate == [{
        "event_index": 1,
        "path": "task_deltas[1].link_id",
        "type": "candidate",
        "id": "candidate-access",
        "reason": "duplicate_resolved_work_delta",
        "first_event_index": 0,
    }]


def test_nonterminal_update_cannot_revive_terminal_candidate() -> None:
    result = IntentResult(
        canonical_task_deltas=[{
            "event_type": "update",
            "link_type": "candidate",
            "link_id": "candidate-cancelled",
            "work_relation": "same_work",
            "field_ops": [],
        }],
        task_events=[TaskEvent(
            event_type="update",
            link_type="candidate",
            link_id="candidate-cancelled",
            work_relation="same_work",
        )],
    )
    envelope = {
        "strict_existing_ref_allowlist": True,
        "eligible_existing_refs": [{
            "type": "candidate",
            "id": "candidate-cancelled",
            "status": "ignored",
        }],
        "eligible_goal_context_refs": [],
    }

    violations = _identity_envelope_violations(result, envelope)

    assert any(
        item["reason"] == "nonterminal_update_targets_terminal_work"
        for item in violations
    )


def test_exact_title_binds_unique_candidate_without_fuzzy_matching() -> None:
    result = IntentResult(task_events=[TaskEvent(
        event_type="update",
        link_type="new_intent",
        task_description={"title": "支付异常排查"},
    )])
    resolutions = WorkIdentityResolver().resolve(
        result,
        _message("补充一下支付异常排查的验收口径"),
        candidates=[_candidate("candidate-1", "支付异常排查")],
        tasks={},
    )
    assert result.task_events[0].link_type == "candidate"
    assert result.task_events[0].link_id == "candidate-1"
    assert resolutions[0].evidence == "unique exact canonical title"


def test_verified_exact_runtime_id_materializes_identity_reason_code() -> None:
    candidate_result = IntentResult(task_events=[TaskEvent(
        event_type="update",
        link_type="candidate",
        link_id="candidate-1",
        affected_fields=["scope"],
        task_description={"scope": ["iOS+微信"]},
        confidence=0.9,
    )])
    task_result = IntentResult(task_events=[TaskEvent(
        event_type="update",
        link_type="task",
        link_id="task-1",
        affected_fields=["scope"],
        task_description={"scope": ["华东二区"]},
        confidence=0.9,
    )])
    resolver = WorkIdentityResolver()

    resolver.resolve(
        candidate_result,
        _message("我再补一下范围"),
        candidates=[_candidate("candidate-1", "支付异常排查")],
        tasks={"task-1": {"id": "task-1", "title": "支付恢复"}},
    )
    resolver.resolve(
        task_result,
        _message("我再补一下范围"),
        candidates=[],
        tasks={"task-1": {"id": "task-1", "title": "支付恢复"}},
    )

    assert "existing_candidate_match" in candidate_result.task_events[0].reason_codes
    assert "existing_task_match" in task_result.task_events[0].reason_codes


def test_existing_runtime_id_requires_message_identity_eligibility() -> None:
    result = IntentResult(task_events=[TaskEvent(
        event_type="update",
        operation="propose_update",
        link_type="candidate",
        link_id="candidate-campaign",
        affected_fields=["deadline"],
        task_description={"deadline": "2026-08-17T10:30:00+08:00"},
        confidence=0.9,
    )])

    resolutions = WorkIdentityResolver().resolve(
        result,
        _message("把周五四点销售复盘挪到下周一十点半"),
        candidates=[_candidate("candidate-campaign", "快闪活动发布")],
        tasks={},
        eligible_existing_refs=set(),
        eligible_goal_refs=set(),
    )

    assert resolutions[0].outcome == "rejected_unlisted_exact_reference"
    assert "insufficient_evidence" in result.task_events[0].reason_codes


def test_existing_runtime_id_is_preserved_when_router_made_it_eligible() -> None:
    result = IntentResult(task_events=[TaskEvent(
        event_type="update",
        operation="propose_update",
        link_type="candidate",
        link_id="candidate-campaign",
        affected_fields=["deadline"],
        task_description={"deadline": "2026-08-16T16:00:00+08:00"},
        confidence=0.9,
    )])

    resolutions = WorkIdentityResolver().resolve(
        result,
        _message("快闪活动整合包明天下午四点前给我"),
        candidates=[_candidate("candidate-campaign", "快闪活动发布")],
        tasks={},
        eligible_existing_refs={("candidate", "candidate-campaign")},
        eligible_goal_refs=set(),
    )

    assert resolutions[0].outcome == "preserved_exact_id"


def test_prompt_identity_envelope_hides_unrelated_runtime_ids() -> None:
    store = TaskStateStore()
    store.candidates = [
        _candidate("candidate-campaign", "快闪活动发布"),
        _candidate("candidate-sales", "销售复盘会议"),
    ]
    envelope = _build_work_identity_envelope(
        RoutingContext(
            relevant_candidate_ids=("candidate-sales",),
            active_task_count=2,
        ),
        store,
    )
    task_summary = {"task_index": [], "tasks": []}
    goal_summary = {"goal_tracks": []}
    candidates = [
        {"id": "candidate-campaign", "task_description": {"title": "快闪活动发布"}},
        {"id": "candidate-sales", "task_description": {"title": "销售复盘会议"}},
    ]

    _, _, scoped_candidates = _scope_prompt_state_to_identity_envelope(
        task_summary,
        goal_summary,
        candidates,
        envelope,
    )

    assert [item["id"] for item in scoped_candidates] == ["candidate-sales"]
    violating = IntentResult(task_events=[TaskEvent(
        event_type="update",
        link_type="candidate",
        link_id="candidate-campaign",
        task_description={"deadline": "2026-08-17T10:30:00+08:00"},
    )])
    assert _identity_envelope_violations(violating, envelope)[0]["id"] == (
        "candidate-campaign"
    )


def test_relevant_goal_exposes_its_exact_candidate_lineage() -> None:
    store = TaskStateStore()
    store.candidates = [_candidate("candidate-campaign", "快闪活动发布")]
    store.goal_tracks = [{
        "id": "goal-campaign",
        "goal": "快闪活动发布",
        "status": "ready",
        "task_refs": [{"type": "candidate", "id": "candidate-campaign"}],
    }]

    envelope = _build_work_identity_envelope(
        RoutingContext(relevant_goal_ids=("goal-campaign",)),
        store,
    )

    assert envelope["eligible_existing_refs"] == [{
        "type": "candidate",
        "id": "candidate-campaign",
        "title": "快闪活动发布",
        "status": "pending",
        "identity_basis": "eligible_goal_lineage",
        "source_goal_id": "goal-campaign",
        "revision": 0,
        "history_count": 0,
    }]


def test_explicit_independent_hint_requires_new_independent_delta() -> None:
    store = TaskStateStore()
    message = _message(
        "顺手把周五四点销售复盘挪到下周一十点半吧，人不变。"
    )
    envelope = _build_work_identity_envelope(
        RoutingContext(active_task_count=2),
        store,
        message,
    )

    missing = IntentResult()
    wrong_relation = IntentResult(task_events=[TaskEvent(
        event_type="update",
        link_type="new_intent",
        work_relation="same_work",
        task_description={"deadline": "2026-08-17T10:30:00+08:00"},
    )])
    correct = IntentResult(task_events=[TaskEvent(
        event_type="create",
        link_type="new_intent",
        work_relation="independent_work",
        task_description={
            "title": "销售复盘改期",
            "deadline": "2026-08-17T10:30:00+08:00",
        },
    )])

    assert envelope["independent_work_hint"]["present"] is True
    assert _identity_envelope_violations(missing, envelope)
    assert _identity_envelope_violations(wrong_relation, envelope)
    assert _identity_envelope_violations(correct, envelope) == []


def test_additive_clause_reuses_unique_existing_work_instead_of_duplicate() -> None:
    store = TaskStateStore()
    store.candidates = [_candidate(
        "candidate-reschedule",
        "调整周五四点内部复盘时间",
    )]
    message = _message(
        "明天中午前给我北河项目摘要；另外把周五四点内部复盘挪到下周一十点。"
    )
    envelope = _build_work_identity_envelope(
        RoutingContext(
            relevant_candidate_ids=("candidate-reschedule",),
            active_task_count=2,
        ),
        store,
        message,
    )

    hint = envelope["independent_work_hint"]
    assert hint["present"] is True
    assert hint["new_identity_required"] is False
    assert hint["matched_existing_ref"]["type"] == "candidate"
    assert hint["matched_existing_ref"]["id"] == "candidate-reschedule"

    correct = IntentResult(task_events=[TaskEvent(
        event_type="update",
        link_type="candidate",
        link_id="candidate-reschedule",
        work_relation="same_work",
        task_description={"deadline": "2026-08-17T10:00:00+08:00"},
    )])
    duplicate = IntentResult(task_events=[TaskEvent(
        event_type="create",
        link_type="new_intent",
        work_relation="independent_work",
        task_description={"title": "内部复盘改期"},
    )])

    assert _identity_envelope_violations(correct, envelope) == []
    assert _identity_envelope_violations(duplicate, envelope)[0]["reason"] == (
        "independent_clause_existing_work_not_reused"
    )


def test_resolver_preserves_exact_existing_ref_for_additive_clause() -> None:
    result = IntentResult(task_events=[TaskEvent(
        event_type="update",
        link_type="candidate",
        link_id="candidate-reschedule",
        work_relation="same_work",
        task_description={"title": "内部复盘改期"},
    )])

    resolutions = WorkIdentityResolver().resolve(
        result,
        _message("另外把周五四点内部复盘挪到下周一十点。"),
        candidates=[_candidate(
            "candidate-reschedule",
            "调整周五四点内部复盘时间",
        )],
        tasks={},
        eligible_existing_refs={("candidate", "candidate-reschedule")},
        independent_existing_refs={("candidate", "candidate-reschedule")},
    )

    assert result.task_events[0].link_type == "candidate"
    assert result.task_events[0].link_id == "candidate-reschedule"
    assert resolutions[0].outcome == "preserved_exact_id"


def test_same_work_without_exact_identity_is_a_semantic_violation() -> None:
    result = IntentResult(task_events=[TaskEvent(
        event_type="update",
        link_type="new_intent",
        work_relation="same_work",
        task_description={"title": "快闪活动发布调整"},
    )], canonical_task_deltas=[{
        "link_type": "new_intent",
        "work_relation": "same_work",
    }])
    envelope = {
        "strict_existing_ref_allowlist": True,
        "eligible_existing_refs": [],
        "eligible_goal_context_refs": [],
    }

    violations = _identity_envelope_violations(result, envelope)

    assert violations == [{
        "event_index": 0,
        "path": "task_deltas[0].work_relation",
        "type": "new_intent",
        "id": None,
        "reason": "same_work_requires_exact_existing_reference",
    }]


def test_exact_goal_same_work_is_not_rejected_after_legacy_projection() -> None:
    result = IntentResult(
        task_events=[TaskEvent(
            event_type="update",
            link_type="new_intent",
            work_relation="same_work",
            formation_signal="task_confirmed",
            task_description={"deadline": "周六十点"},
        )],
        context_links=[ContextLink(
            link_type="goal",
            link_id="goal-campaign",
            task_title="快闪活动发布",
        )],
        canonical_task_deltas=[{
            "link_type": "goal",
            "link_id": "goal-campaign",
            "work_relation": "same_work",
        }],
    )
    envelope = {
        "strict_existing_ref_allowlist": True,
        "eligible_existing_refs": [],
        "eligible_goal_context_refs": [{
            "type": "goal",
            "id": "goal-campaign",
        }],
        "relation_reason_codes": ["reply_to_state_evidence"],
        "independent_work_hint": {"present": False, "label": None},
    }

    assert _identity_envelope_violations(result, envelope) == []


def test_execute_observation_does_not_quarantine_a_valid_task_proposal() -> None:
    execution = ModelExecutionDecision(
        action="execute_agent",
        request_target="agent",
        addressing_basis="explicit_assistant_request",
        kind="durable",
        context_mode="full_context",
        reason_codes=["deliverable_request"],
        reason="交付请求已收敛",
        confidence=0.95,
    )
    result = IntentResult(
        task_events=[TaskEvent(
            event_type="create",
            operation="require_confirmation",
            link_type="new_intent",
            work_relation="same_work",
            formation_signal="none",
            task_description={"deliverable": "周六上线执行包"},
            confidence=0.95,
        )],
        canonical_task_deltas=[{
            "link_type": "goal",
            "link_id": "goal-campaign",
            "work_relation": "same_work",
            "formation_signal": "none",
        }],
    )
    envelope = {
        "strict_existing_ref_allowlist": True,
        "eligible_existing_refs": [],
        "eligible_goal_context_refs": [{
            "type": "goal",
            "id": "goal-campaign",
            "task_refs": [],
        }],
        "independent_work_hint": {"present": False, "label": None},
    }

    violations = _identity_envelope_violations(
        result,
        envelope,
        execution_decision=execution,
    )

    # MessageAct observes the user's execution request before TaskDelta is
    # reduced.  A proposed work item is therefore valid input to the reducer;
    # Policy decides after reduction whether it is dispatchable.  Treating the
    # pre-reduction action as an identity violation used to discard the entire
    # task proposal and leave only a Goal shell.
    assert violations == []

    result.canonical_task_deltas[0]["formation_signal"] = "task_confirmed"
    result.task_events[0].formation_signal = "task_confirmed"
    assert _identity_envelope_violations(
        result,
        envelope,
        execution_decision=execution,
    ) == []


def test_semantic_overlap_context_does_not_block_independent_work() -> None:
    result = IntentResult(
        task_events=[TaskEvent(
            event_type="create",
            operation="propose_update",
            link_type="new_intent",
            work_relation="independent_work",
            formation_signal="task_proposed",
            task_description={"title": "整合周六版执行包"},
        )],
        context_links=[ContextLink(
            link_type="goal",
            link_id="goal-poster",
            task_title="海报重导",
        )],
        canonical_task_deltas=[{
            "link_type": "new_intent",
            "work_relation": "independent_work",
        }],
    )
    envelope = {
        "strict_existing_ref_allowlist": True,
        "eligible_existing_refs": [],
        "eligible_goal_context_refs": [{
            "type": "goal",
            "id": "goal-poster",
        }],
        "relation_reason_codes": ["state_semantic_overlap"],
        "independent_work_hint": {"present": False, "label": None},
    }

    assert _identity_envelope_violations(result, envelope) == []

def test_independent_work_can_be_related_to_exact_active_context() -> None:
    result = IntentResult(
        task_events=[TaskEvent(
            event_type="create",
            operation="propose_update",
            link_type="new_intent",
            work_relation="independent_work",
            formation_signal="task_proposed",
            task_description={"title": "上线前清单"},
        )],
        context_links=[ContextLink(
            link_type="goal",
            link_id="goal-campaign",
            task_title="快闪活动发布",
        )],
        canonical_task_deltas=[{
            "link_type": "new_intent",
            "work_relation": "independent_work",
        }],
    )
    envelope = {
        "strict_existing_ref_allowlist": True,
        "eligible_existing_refs": [{
            "type": "candidate",
            "id": "candidate-campaign",
        }],
        "eligible_goal_context_refs": [{
            "type": "goal",
            "id": "goal-campaign",
        }],
        "relation_reason_codes": ["reply_to_state_evidence"],
        "independent_work_hint": {"present": False, "label": None},
    }

    violations = _identity_envelope_violations(result, envelope)

    assert violations == []


def test_confirmed_durable_execution_rebinds_to_single_exact_goal_after_retry() -> None:
    execution = ModelExecutionDecision(
        action="execute_agent",
        request_target="agent",
        addressing_basis="explicit_assistant_request",
        kind="durable",
        context_mode="full_context",
        confidence=0.95,
    )
    result = IntentResult(
        task_events=[TaskEvent(
            event_type="create",
            operation="require_confirmation",
            link_type="new_intent",
            work_relation="independent_work",
            formation_signal="task_confirmed",
            task_description={
                "title": "快闪活动周六上线执行包整合",
                "deliverable": "一个能照着走的完整执行包",
            },
            evidence_message_ids=["m2"],
        )],
        context_links=[ContextLink(
            link_type="goal",
            link_id="goal-campaign",
            task_title="快闪活动发布",
        )],
        canonical_task_deltas=[{
            "link_type": "new_intent",
            "link_id": None,
            "work_relation": "independent_work",
            "formation_signal": "task_confirmed",
        }],
    )
    resolver = WorkIdentityResolver()

    audit = resolver.reconcile_exact_goal_formation(
        result,
        execution_decision=execution,
        eligible_goal_refs={"goal-campaign"},
        independent_work_hint_present=False,
    )

    assert audit[0]["outcome"] == (
        "rebound_confirmed_formation_to_exact_goal"
    )
    assert result.canonical_task_deltas[0]["link_type"] == "goal"
    assert result.canonical_task_deltas[0]["link_id"] == "goal-campaign"
    assert result.canonical_task_deltas[0]["work_relation"] == "same_work"
    assert result.task_events[0].link_type == "new_intent"
    assert result.task_events[0].work_relation == "same_work"
    envelope = {
        "strict_existing_ref_allowlist": True,
        "eligible_existing_refs": [],
        "eligible_goal_context_refs": [{
            "type": "goal",
            "id": "goal-campaign",
            "task_refs": [],
        }],
        "independent_work_hint": {"present": False, "label": None},
    }
    assert _identity_envelope_violations(
        result,
        envelope,
        execution_decision=execution,
    ) == []


def test_confirmed_execution_rebinds_to_unique_candidate_evidence_lineage() -> None:
    candidate = _candidate("candidate-checklist", "快闪活动上线前清单")
    candidate["event"]["evidence_message_ids"] = ["m1"]
    result = IntentResult(
        task_events=[TaskEvent(
            event_type="create",
            operation="require_confirmation",
            link_type="new_intent",
            work_relation="independent_work",
            formation_signal="task_confirmed",
            task_description={
                "title": "周六版本整合交付包",
                "deliverable": "可照着执行的整合包",
            },
            evidence_message_ids=["m2"],
        )],
        canonical_task_deltas=[{
            "event_type": "create",
            "link_type": "new_intent",
            "link_id": None,
            "work_relation": "independent_work",
            "formation_signal": "task_confirmed",
            "evidence_message_ids": ["m2"],
            "field_ops": [{
                "field": "scope",
                "operation": "add",
                "value": "收拢上一轮清单内容",
                "evidence_message_ids": ["m1", "m2"],
            }],
        }],
    )

    audit = WorkIdentityResolver().reconcile_confirmed_candidate_provenance(
        result,
        current_message_id="m2",
        execution_decision=ModelExecutionDecision(
            action="execute_agent",
            request_target="agent",
            addressing_basis="explicit_assistant_request",
            kind="one_shot",
        ),
        candidates=[candidate],
        tasks={},
        independent_work_hint_present=False,
    )

    assert audit[0]["outcome"] == (
        "rebound_confirmed_formation_to_exact_candidate_provenance"
    )
    assert audit[0]["evidence_message_ids"] == ["m1"]
    assert result.canonical_task_deltas[0]["link_type"] == "candidate"
    assert result.canonical_task_deltas[0]["link_id"] == "candidate-checklist"
    assert result.canonical_task_deltas[0]["work_relation"] == "same_work"
    assert result.task_events[0].link_type == "candidate"
    assert result.task_events[0].link_id == "candidate-checklist"
    assert result.task_events[0].work_relation == "same_work"


def test_observation_only_confirmation_rebinds_to_unique_candidate_evidence() -> None:
    candidate = _candidate("candidate-research", "竞品结账调研")
    candidate["event"]["evidence_message_ids"] = ["m1"]
    result = IntentResult(
        task_events=[TaskEvent(
            event_type="update",
            operation="require_confirmation",
            link_type="new_intent",
            work_relation="independent_work",
            task_kind="research",
            formation_signal="task_confirmed",
            task_description={"title": "五家竞品结账调研"},
            evidence_message_ids=["m1", "m2"],
        )],
        canonical_task_deltas=[{
            "event_type": "update",
            "link_type": "new_intent",
            "link_id": None,
            "work_relation": "independent_work",
            "task_kind": "research",
            "formation_signal": "task_confirmed",
            "evidence_message_ids": ["m1", "m2"],
            "field_ops": [{
                "field": "deliverable",
                "operation": "set",
                "value": "一张表和三条建议",
                "evidence_message_ids": ["m1", "m2"],
            }],
        }],
    )

    audit = WorkIdentityResolver().reconcile_confirmed_candidate_provenance(
        result,
        current_message_id="m2",
        execution_decision=ModelExecutionDecision(action="skip"),
        candidates=[candidate],
        tasks={},
        independent_work_hint_present=False,
    )

    assert audit[0]["resolved_link_id"] == "candidate-research"
    assert result.task_events[0].link_type == "candidate"
    assert result.task_events[0].work_relation == "same_work"


def test_candidate_evidence_lineage_fails_closed_when_not_unique() -> None:
    candidates = [
        _candidate("candidate-a", "活动上线清单"),
        _candidate("candidate-b", "活动复盘清单"),
    ]
    for candidate in candidates:
        candidate["event"]["evidence_message_ids"] = ["m1"]
    result = IntentResult(
        task_events=[TaskEvent(
            event_type="create",
            link_type="new_intent",
            work_relation="independent_work",
            formation_signal="task_confirmed",
            task_description={"title": "活动整合包"},
        )],
        canonical_task_deltas=[{
            "link_type": "new_intent",
            "work_relation": "independent_work",
            "formation_signal": "task_confirmed",
            "field_ops": [{"evidence_message_ids": ["m1", "m2"]}],
        }],
    )

    audit = WorkIdentityResolver().reconcile_confirmed_candidate_provenance(
        result,
        current_message_id="m2",
        execution_decision=ModelExecutionDecision(
            action="execute_agent",
            request_target="agent",
            addressing_basis="explicit_assistant_request",
            kind="durable",
        ),
        candidates=candidates,
        tasks={},
        independent_work_hint_present=False,
    )

    assert audit == []
    assert result.canonical_task_deltas[0]["link_type"] == "new_intent"


def test_candidate_evidence_lineage_ignores_already_promoted_sibling_work() -> None:
    proposed = _candidate("candidate-checklist", "快闪活动上线前清单")
    proposed["event"]["evidence_message_ids"] = ["m1"]
    promoted = _candidate("candidate-list", "快闪活动会员名单")
    promoted.update({
        "status": "merged",
        "merged_task_id": "task-list",
        "target_task_id": "task-list",
    })
    promoted["event"]["evidence_message_ids"] = ["m0"]
    result = IntentResult(
        task_events=[TaskEvent(
            event_type="create",
            link_type="new_intent",
            work_relation="independent_work",
            formation_signal="task_confirmed",
            task_description={"title": "周六版本整合交付包"},
        )],
        canonical_task_deltas=[{
            "link_type": "new_intent",
            "work_relation": "independent_work",
            "formation_signal": "task_confirmed",
            "field_ops": [{"evidence_message_ids": ["m0", "m1", "m2"]}],
        }],
    )

    audit = WorkIdentityResolver().reconcile_confirmed_candidate_provenance(
        result,
        current_message_id="m2",
        execution_decision=ModelExecutionDecision(
            action="execute_agent",
            request_target="agent",
            addressing_basis="explicit_assistant_request",
            kind="durable",
        ),
        candidates=[promoted, proposed],
        tasks={"task-list": {"id": "task-list", "title": "快闪活动会员名单"}},
        independent_work_hint_present=False,
    )

    assert audit[0]["resolved_link_id"] == "candidate-checklist"
    assert result.task_events[0].link_id == "candidate-checklist"


def test_candidate_evidence_lineage_extends_strict_identity_envelope() -> None:
    store = TaskStateStore()
    candidate = _candidate("candidate-checklist", "快闪活动上线前清单")
    candidate["event"]["evidence_message_ids"] = ["m1"]
    store.candidates = [candidate]
    result = IntentResult(
        task_events=[TaskEvent(
            event_type="create",
            operation="require_confirmation",
            link_type="new_intent",
            work_relation="independent_work",
            formation_signal="task_confirmed",
            task_description={"title": "周六版本整合交付包"},
        )],
        canonical_task_deltas=[{
            "link_type": "new_intent",
            "link_id": None,
            "work_relation": "independent_work",
            "formation_signal": "task_confirmed",
            "field_ops": [{"evidence_message_ids": ["m1", "m2"]}],
        }],
    )
    envelope = {
        "strict_existing_ref_allowlist": True,
        "eligible_existing_refs": [],
        "eligible_goal_context_refs": [],
        "relation_reason_codes": [],
        "independent_work_hint": {"present": False, "label": None},
    }
    execution = ModelExecutionDecision(
        action="execute_agent",
        request_target="agent",
        addressing_basis="explicit_assistant_request",
        kind="one_shot",
    )

    resolutions = _resolve_native_identity_before_validation(
        result,
        _message("明天下午四点前给我整合好"),
        store,
        envelope,
        execution_decision=execution,
    )

    assert resolutions[0]["outcome"] == (
        "rebound_confirmed_formation_to_exact_candidate_provenance"
    )
    assert envelope["eligible_existing_refs"] == [{
        "type": "candidate",
        "id": "candidate-checklist",
        "identity_basis": "typed_delta_exact_evidence_lineage",
        "evidence_message_ids": ["m1"],
    }]
    assert _identity_envelope_violations(
        result,
        envelope,
        execution_decision=execution,
    ) == []


def test_resolved_exact_context_satisfies_same_work_identity_invariant() -> None:
    store = TaskStateStore()
    store.candidates = [_candidate(
        "candidate-checkout",
        "结账接口 500 突增故障处置",
    )]
    result = IntentResult(
        task_events=[TaskEvent(
            event_type="create",
            operation="require_confirmation",
            # The exact-ID resolver has already bound the compatibility shell;
            # canonical_task_deltas below intentionally preserves the provider
            # envelope so this test exercises the post-resolution invariant.
            link_type="candidate",
            link_id="candidate-checkout",
            work_relation="same_work",
            formation_signal="task_confirmed",
            task_description={"title": "结账接口 500 突增故障影响范围分析"},
        )],
        context_links=[ContextLink(
            link_type="candidate",
            link_id="candidate-checkout",
            task_title="结账接口 500 突增故障处置",
            reason_codes=["context_reference"],
        )],
        canonical_task_deltas=[{
            "event_type": "create",
            "link_type": "new_intent",
            "link_id": None,
            "work_relation": "same_work",
            "formation_signal": "task_confirmed",
        }],
    )
    envelope = {
        "strict_existing_ref_allowlist": True,
        "eligible_existing_refs": [{
            "type": "candidate",
            "id": "candidate-checkout",
        }],
        "eligible_goal_context_refs": [],
        "relation_reason_codes": ["state_semantic_overlap"],
        "independent_work_hint": {"present": False, "label": None},
    }

    assert result.task_events[0].link_type == "candidate"
    assert result.task_events[0].link_id == "candidate-checkout"
    assert _identity_envelope_violations(result, envelope) == []


def test_confirmation_reconciler_does_not_rebind_terminal_event() -> None:
    candidate = _candidate("candidate-old", "旧迁移计划")
    candidate["event"]["evidence_message_ids"] = ["m1"]
    result = IntentResult(
        task_events=[TaskEvent(
            event_type="cancel",
            operation="require_confirmation",
            link_type="new_intent",
            work_relation="independent_work",
            formation_signal="task_confirmed",
            evidence_message_ids=["m1", "m2"],
            reason_codes=["explicit_cancellation"],
        )],
        canonical_task_deltas=[{
            "event_type": "cancel",
            "link_type": "new_intent",
            "link_id": None,
            "work_relation": "independent_work",
            "formation_signal": "task_confirmed",
            "evidence_message_ids": ["m1", "m2"],
        }],
    )

    audit = WorkIdentityResolver().reconcile_confirmed_candidate_provenance(
        result,
        current_message_id="m2",
        execution_decision=ModelExecutionDecision(action="skip", kind="none"),
        candidates=[candidate],
        tasks={},
    )

    assert audit == []
    assert result.canonical_task_deltas[0]["link_type"] == "new_intent"
    assert result.task_events[0].link_type == "new_intent"


def test_explicit_independent_hint_prevents_exact_goal_rebinding() -> None:
    result = IntentResult(
        task_events=[TaskEvent(
            event_type="create",
            link_type="new_intent",
            work_relation="independent_work",
            formation_signal="task_confirmed",
            task_description={"title": "独立销售复盘改期"},
        )],
        context_links=[ContextLink(
            link_type="goal",
            link_id="goal-campaign",
            task_title="快闪活动发布",
        )],
        canonical_task_deltas=[{
            "link_type": "new_intent",
            "link_id": None,
            "work_relation": "independent_work",
            "formation_signal": "task_confirmed",
        }],
    )

    audit = WorkIdentityResolver().reconcile_exact_goal_formation(
        result,
        execution_decision=ModelExecutionDecision(
            action="execute_agent",
            request_target="agent",
            addressing_basis="explicit_assistant_request",
            kind="durable",
        ),
        eligible_goal_refs={"goal-campaign"},
        independent_work_hint_present=True,
    )

    assert audit == []
    assert result.canonical_task_deltas[0]["link_type"] == "new_intent"


def test_confirmed_task_goal_identity_prevents_duplicate_lightweight_goal() -> None:
    message = _message("明天下午四点前给我一个能照着走的包")
    result = IntentResult(
        message_acts=[MessageAct(
            act_type="request",
            semantic_kind="one_shot_action",
            operation="open",
            link_type="new_goal",
            goal="整理周六上线执行包",
            durability="durable",
            evidence_message_ids=[message.id],
        )],
        execution_decision=ModelExecutionDecision(
            action="execute_agent",
            request_target="agent",
            addressing_basis="explicit_assistant_request",
            kind="durable",
        ),
        canonical_task_deltas=[{
            "link_type": "goal",
            "link_id": "goal-campaign",
            "work_relation": "same_work",
            "formation_signal": "task_confirmed",
        }],
    )
    meta: dict = {}

    _reconcile_native_message_act_with_exact_task_goal(result, message, meta)

    act = result.message_acts[0]
    assert act.link_type == "goal"
    assert act.link_id == "goal-campaign"
    assert act.semantic_kind == "durable_work"
    assert act.operation == "confirm"
    assert meta["message_act_identity_projection"]["authority"] == (
        "canonical_task_identity"
    )


def test_independent_work_can_reference_existing_context_without_becoming_same_work() -> None:
    result = IntentResult(
        task_events=[TaskEvent(
            event_type="create",
            link_type="new_intent",
            work_relation="independent_work",
            task_description={"title": "周六快闪执行包"},
        )],
        canonical_task_deltas=[{
            "link_type": "new_intent",
            "work_relation": "independent_work",
        }],
    )
    envelope = {
        "strict_existing_ref_allowlist": True,
        "eligible_existing_refs": [{
            "type": "candidate",
            "id": "candidate-campaign",
        }],
        "eligible_goal_context_refs": [{
            "type": "goal",
            "id": "goal-campaign",
        }],
        "relation_reason_codes": ["typed_act_exact_goal_key"],
        "independent_work_hint": {"present": False, "label": None},
    }

    violations = _identity_envelope_violations(result, envelope)

    assert violations == []


def test_human_answer_cannot_confirm_an_informational_goal_as_task() -> None:
    execution = ModelExecutionDecision(
        action="skip",
        request_target="human_group",
        addressing_basis="none",
        kind="none",
        reason_codes=["human_group_answer", "group_human_question"],
    )
    result = IntentResult(
        task_events=[TaskEvent(
            event_type="update",
            operation="commit_update",
            # TaskEvent is the legacy adapter shell; canonical TaskDelta owns
            # the exact Goal reference.
            link_type="new_intent",
            link_id=None,
            work_relation="same_work",
            formation_signal="task_confirmed",
            task_description={"scope": ["本城会员"]},
        )],
        canonical_task_deltas=[{
            "link_type": "goal",
            "link_id": "goal-list-scope",
            "work_relation": "same_work",
            "formation_signal": "task_confirmed",
            "field_ops": [{
                "field": "scope",
                "operation": "set",
                "value": "本城会员",
                "evidence_message_ids": ["m2"],
            }],
        }],
    )
    envelope = {
        "strict_existing_ref_allowlist": True,
        "eligible_existing_refs": [],
        "eligible_goal_context_refs": [{
            "type": "goal",
            "id": "goal-list-scope",
            "semantic_kind": "business_lookup",
            "durability": "immediate",
            "requested_effect": "read_only",
            "task_refs": [],
        }],
        "active_object_counts": {"goals": 2, "tasks_and_candidates": 1},
        "independent_work_hint": {"present": False, "label": None},
    }

    violations = _identity_envelope_violations(
        result,
        envelope,
        execution_decision=execution,
    )

    assert any(
        item["reason"] == "human_information_answer_cannot_confirm_task"
        for item in violations
    )


def test_human_group_addressing_does_not_veto_parallel_independent_work() -> None:
    result = IntentResult(
        task_events=[TaskEvent(
            event_type="create",
            link_type="new_intent",
            work_relation="independent_work",
            formation_signal="task_proposed",
            task_description={"title": "生成会员名单"},
        )],
        execution_decision=ModelExecutionDecision(
            action="skip",
            request_target="unspecified",
            addressing_basis="none",
            kind="none",
            context_mode="current_message_only",
            reason_codes=["group_human_question"],
            reason="群成员正在确认名单范围",
            confidence=0.9,
        ),
        canonical_task_deltas=[{
            "link_type": "new_intent",
            "work_relation": "independent_work",
        }],
    )
    envelope = {
        "strict_existing_ref_allowlist": True,
        "eligible_existing_refs": [],
        "eligible_goal_context_refs": [],
        "active_object_counts": {"goals": 1, "tasks_and_candidates": 1},
        "independent_work_hint": {"present": False, "label": None},
    }

    violations = _identity_envelope_violations(result, envelope)

    assert violations == []


def test_scoped_human_delivery_cannot_overwrite_parent_owner_and_deadline() -> None:
    result = IntentResult(
        task_events=[TaskEvent(
            event_type="update",
            operation="require_confirmation",
            link_type="candidate",
            link_id="candidate-campaign",
            work_relation="same_work",
            formation_signal="none",
            task_description={
                "owner": "设计-小葵",
                "deadline": "2026-08-13T12:00:00+08:00",
            },
            confidence=0.9,
        )],
        canonical_task_deltas=[{
            "link_type": "candidate",
            "link_id": "candidate-campaign",
            "work_relation": "same_work",
            "formation_signal": "none",
            "field_ops": [
                {
                    "field": "owner",
                    "semantic_key": "poster_rework_owner",
                },
                {
                    "field": "deadline",
                    "semantic_key": "poster_rework_deadline",
                },
            ],
        }],
    )
    execution = ModelExecutionDecision(
        action="skip",
        request_target="human_group",
        addressing_basis="group_human_question",
        kind="none",
        context_mode="current_message_only",
        reason="群内成员正在承接子交付",
        confidence=0.9,
    )
    envelope = {
        "strict_existing_ref_allowlist": True,
        "eligible_existing_refs": [{
            "type": "candidate",
            "id": "candidate-campaign",
        }],
        "eligible_goal_context_refs": [],
        "independent_work_hint": {"present": False, "label": None},
    }

    violations = _identity_envelope_violations(
        result,
        envelope,
        execution_decision=execution,
    )

    assert len(violations) == 1
    assert violations[0]["reason"] == (
        "scoped_human_delivery_overwrites_parent_scalars"
    )
    assert violations[0]["semantic_scope"] == "poster_rework"


def test_component_owner_alone_cannot_overwrite_parent_owner() -> None:
    result = IntentResult(
        task_events=[TaskEvent(
            event_type="update",
            operation="propose_update",
            link_type="candidate",
            link_id="candidate-campaign",
            work_relation="same_work",
            formation_signal="none",
            task_description={"owner": "数据-大宇"},
            confidence=0.9,
        )],
        canonical_task_deltas=[{
            "link_type": "candidate",
            "link_id": "candidate-campaign",
            "work_relation": "same_work",
            "formation_signal": "none",
            "field_ops": [{
                "field": "owner",
                "semantic_key": "list_deliverable_by",
            }],
        }],
    )
    envelope = {
        "strict_existing_ref_allowlist": True,
        "eligible_existing_refs": [{
            "type": "candidate",
            "id": "candidate-campaign",
        }],
        "eligible_goal_context_refs": [],
        "independent_work_hint": {"present": False, "label": None},
    }

    violations = _identity_envelope_violations(result, envelope)

    assert len(violations) == 1
    assert violations[0]["reason"] == (
        "scoped_component_owner_overwrites_parent_owner"
    )
    assert violations[0]["semantic_scope"] == "list_deliverable_by"


def test_explicit_independent_hint_allows_new_work_despite_context_link() -> None:
    result = IntentResult(
        task_events=[TaskEvent(
            event_type="create",
            link_type="new_intent",
            work_relation="independent_work",
            task_description={"title": "销售复盘改期"},
        )],
        context_links=[ContextLink(
            link_type="goal",
            link_id="goal-campaign",
            task_title="快闪活动发布",
        )],
        canonical_task_deltas=[{
            "link_type": "new_intent",
            "work_relation": "independent_work",
        }],
    )
    envelope = {
        "strict_existing_ref_allowlist": True,
        "eligible_existing_refs": [],
        "eligible_goal_context_refs": [{
            "type": "goal",
            "id": "goal-campaign",
        }],
        "independent_work_hint": {
            "present": True,
            "label": "销售复盘",
        },
    }

    assert _identity_envelope_violations(result, envelope) == []


def test_pre_validation_resolver_fills_only_proven_missing_identity() -> None:
    store = TaskStateStore()
    store.candidates = [_candidate(
        "candidate-campaign",
        "快闪活动发布调整",
    )]
    result = IntentResult(task_events=[TaskEvent(
        event_type="update",
        link_type="candidate",
        link_id=None,
        work_relation="same_work",
        task_description={"title": "快闪活动发布调整"},
    )], canonical_task_deltas=[{
        "link_type": "candidate",
        "link_id": None,
        "work_relation": "same_work",
    }])
    envelope = {
        "strict_existing_ref_allowlist": True,
        "eligible_existing_refs": [{
            "type": "candidate",
            "id": "candidate-campaign",
        }],
        "eligible_goal_context_refs": [],
    }

    resolutions = _resolve_native_identity_before_validation(
        result,
        _message("对，改周六。"),
        store,
        envelope,
    )

    assert resolutions[0]["outcome"] == "bound_existing_work"
    assert result.task_events[0].link_id == "candidate-campaign"
    assert _identity_envelope_violations(result, envelope) == []


def test_explicit_independent_work_never_merges_same_title() -> None:
    result = IntentResult(task_events=[TaskEvent(
        event_type="create",
        link_type="candidate",
        link_id="bad-id",
        task_description={"title": "支付异常排查"},
    )])
    WorkIdentityResolver().resolve(
        result,
        _message("另外单独开一个支付异常排查，给演练环境用"),
        candidates=[_candidate("candidate-1", "支付异常排查")],
        tasks={},
    )
    assert result.task_events[0].link_type == "new_intent"
    assert result.task_events[0].link_id is None


def test_new_item_uses_central_independent_work_policy_before_goal_lineage() -> None:
    result = IntentResult(
        task_events=[TaskEvent(
            event_type="create",
            link_type="new_intent",
            task_description={"title": "高风险续费客户跟进名单"},
        )],
        context_links=[ContextLink(
            link_type="goal",
            link_id="goal-1",
            task_title="协作产品公开价格调研",
        )],
    )
    resolutions = WorkIdentityResolver().resolve(
        result,
        _message(
            "新增一项：高风险续费客户跟进名单，运营-唐负责，截止今天 17:00。"
        ),
        candidates=[_candidate("candidate-1", "协作产品公开价格调研")],
        tasks={},
        goals=[{
            "id": "goal-1",
            "status": "ready",
            "goal": "协作产品公开价格调研",
            "task_refs": [{"type": "candidate", "id": "candidate-1"}],
        }],
    )

    assert resolutions[0].outcome == "preserved_explicit_new_work"
    assert result.task_events[0].link_type == "new_intent"
    assert result.task_events[0].link_id is None


def test_colloquial_new_work_marker_combines_with_typed_create_evidence() -> None:
    result = IntentResult(
        task_events=[TaskEvent(
            event_type="create",
            link_type="new_intent",
            task_description={"title": "续费风险客户沟通邮件"},
            reason_codes=["explicit_task_request"],
        )],
        context_links=[ContextLink(
            link_type="goal",
            link_id="goal-1",
            task_title="支付失败修复",
        )],
    )
    resolutions = WorkIdentityResolver().resolve(
        result,
        _message("另一个事：明天要给续费风险客户发沟通邮件。"),
        candidates=[_candidate("candidate-1", "支付失败修复")],
        tasks={},
        goals=[{
            "id": "goal-1",
            "status": "ready",
            "goal": "支付失败修复",
            "task_refs": [{"type": "candidate", "id": "candidate-1"}],
        }],
    )

    assert resolutions[0].outcome == "preserved_explicit_new_work"
    assert result.task_events[0].link_type == "new_intent"


def test_typed_new_work_is_not_absorbed_by_context_link_without_marker() -> None:
    result = IntentResult(
        task_events=[TaskEvent(
            event_type="create",
            link_type="new_intent",
            formation_signal="task_proposed",
            task_description={
                "title": "与供应商联合宣传的合作案例",
                "deliverable": "合作案例文章",
            },
            reason_codes=["explicit_task_request"],
        )],
        context_links=[ContextLink(
            link_type="candidate",
            link_id="candidate-review",
            task_title="外部 AI 供应商受控试点评审包",
        )],
    )

    resolutions = WorkIdentityResolver().resolve(
        result,
        _message("既然要试点，下周能不能顺便发一篇合作案例？"),
        candidates=[_candidate(
            "candidate-review",
            "外部 AI 供应商受控试点评审包",
        )],
        tasks={},
    )

    assert resolutions[0].outcome == "preserved_typed_new_work"
    assert result.task_events[0].link_type == "new_intent"
    assert result.task_events[0].link_id is None


def test_typed_child_work_uses_exact_parent_without_title_guessing() -> None:
    result = IntentResult(task_events=[TaskEvent(
        event_type="create",
        operation="propose_update",
        link_type="new_intent",
        work_relation="child_work",
        parent_link_type="candidate",
        parent_link_id="candidate-refund",
        formation_signal="task_proposed",
        task_description={
            "title": "客服定向说明",
            "deliverable": "受影响客户通知稿",
        },
        evidence_message_ids=["m2"],
    )])

    resolutions = WorkIdentityResolver().resolve(
        result,
        _message("客服先写定向说明，别单独开项目"),
        candidates=[_candidate("candidate-refund", "退款异常恢复")],
        tasks={},
    )

    event = result.task_events[0]
    assert resolutions[0].outcome == "preserved_typed_child_work"
    assert event.link_type == "new_intent"
    assert event.link_id is None
    assert event.parent_link_id == "candidate-refund"


def test_duplicate_child_rebinds_to_exact_independent_clause_work() -> None:
    result = IntentResult(task_events=[TaskEvent(
        event_type="create",
        operation="require_confirmation",
        link_type="new_intent",
        work_relation="child_work",
        parent_link_type="candidate",
        parent_link_id="candidate-review",
        formation_signal="task_confirmed",
        task_description={"title": "把内部复盘挪到周一"},
        evidence_message_ids=["m2"],
    )])

    resolutions = WorkIdentityResolver().resolve(
        result,
        _message("另外把周五四点内部复盘挪到下周一十点"),
        candidates=[_candidate(
            "candidate-review",
            "调整周五四点内部复盘会议时间",
        )],
        tasks={},
        independent_existing_refs={
            ("candidate", "candidate-review"),
        },
    )

    event = result.task_events[0]
    assert resolutions[0].outcome == (
        "rebound_duplicate_child_to_exact_existing_work"
    )
    assert event.event_type == "update"
    assert event.link_type == "candidate"
    assert event.link_id == "candidate-review"
    assert event.work_relation == "same_work"
    assert event.parent_link_type is None
    assert event.parent_link_id is None


def test_native_identity_projection_aligns_and_quarantines_both_contracts() -> None:
    result = IntentResult(
        task_events=[
            TaskEvent(
                event_type="update",
                link_type="candidate",
                link_id="candidate-review",
                work_relation="same_work",
                task_description={"title": "内部复盘改期"},
            ),
            TaskEvent(
                event_type="create",
                link_type="new_intent",
                work_relation="independent_work",
                task_description={"title": "身份不明的工作"},
            ),
        ],
        canonical_task_deltas=[
            {
                "event_type": "create",
                "link_type": "new_intent",
                "link_id": None,
                "work_relation": "child_work",
                "parent_link_type": "candidate",
                "parent_link_id": "candidate-review",
                "field_ops": [],
            },
            {
                "event_type": "create",
                "link_type": "new_intent",
                "link_id": None,
                "work_relation": "independent_work",
                "field_ops": [],
            },
        ],
        canonical_collaboration_signal={
            "kind": "blocking_ambiguity",
            "work_ref_type": "task_delta",
            "task_delta_index": 1,
            "blocking_fields": ["owner"],
        },
    )
    meta: dict = {}

    _project_resolved_native_identity(
        result,
        [SimpleNamespace(event_index=0), SimpleNamespace(event_index=1)],
        quarantined_indexes={1},
        meta=meta,
    )

    assert len(result.task_events) == 1
    assert result.canonical_task_deltas == [{
        "event_type": "update",
        "link_type": "candidate",
        "link_id": "candidate-review",
        "work_relation": "same_work",
        "parent_link_type": None,
        "parent_link_id": None,
        "field_ops": [],
    }]
    assert result.canonical_collaboration_signal["kind"] == "none"
    assert result.canonical_collaboration_signal["task_delta_index"] is None
    projection = meta["identity_resolved_task_delta_projection"]
    assert projection["quarantinedDeltaIndexes"] == [1]
    assert projection["projectedTaskDeltaCount"] == 1


def test_typed_child_work_with_unknown_parent_fails_closed() -> None:
    result = IntentResult(task_events=[TaskEvent(
        event_type="create",
        operation="propose_update",
        link_type="new_intent",
        work_relation="child_work",
        parent_link_type="task",
        parent_link_id="missing-task",
        formation_signal="task_proposed",
        task_description={"title": "客户说明"},
        evidence_message_ids=["m2"],
    )])

    resolutions = WorkIdentityResolver().resolve(
        result,
        _message("客服补一份客户说明"),
        candidates=[],
        tasks={},
    )

    assert resolutions[0].outcome == "invalid_child_parent_unresolved"
    assert result.task_events[0].operation == "require_confirmation"
    assert "requires_human_confirmation" in result.task_events[0].reason_codes


def test_typed_child_work_without_parent_fails_closed_in_identity_layer() -> None:
    result = IntentResult(task_events=[TaskEvent(
        event_type="create",
        operation="propose_update",
        link_type="new_intent",
        work_relation="child_work",
        parent_link_type=None,
        parent_link_id=None,
        formation_signal="task_proposed",
        task_description={"title": "按地区切片"},
        evidence_message_ids=["m2"],
    )])

    resolutions = WorkIdentityResolver().resolve(
        result,
        _message("那个再加一个按地区的切片，可以吗？"),
        candidates=[],
        tasks={},
    )

    assert resolutions[0].outcome == "invalid_child_parent_unresolved"
    assert result.task_events[0].operation == "require_confirmation"
    assert "requires_human_confirmation" in result.task_events[0].reason_codes


def test_parent_envelope_collects_typed_child_work_by_exact_identity() -> None:
    store = TaskStateStore()
    parent = _candidate("candidate-refund", "退款异常恢复")
    child = _candidate("candidate-notice", "客服定向说明")
    child.update({
        "work_relation": "child_work",
        "parent_link_type": "candidate",
        "parent_link_id": "candidate-refund",
    })
    child["event"].update({
        "work_relation": "child_work",
        "parent_link_type": "candidate",
        "parent_link_id": "candidate-refund",
        "task_description": {
            "title": "客服定向说明",
            "deliverable": "受影响客户通知稿",
            "owner": "客服负责人",
            "deadline": "14:00",
        },
        "evidence_message_ids": ["m2"],
    })
    unrelated = _candidate("candidate-other", "发布公告")
    unrelated.update({
        "work_relation": "child_work",
        "parent_link_type": "candidate",
        "parent_link_id": "candidate-release",
    })
    store.candidates = [parent, child, unrelated]

    items = store._child_work_items_for_parent(
        candidate_record=parent,
        task_record=None,
    )

    assert [item["id"] for item in items] == ["candidate-notice"]
    assert items[0]["deliverable"] == "受影响客户通知稿"
    assert items[0]["owner"] == "客服负责人"
    assert items[0]["deadline"] == "14:00"


def test_exact_merged_candidate_id_redirects_to_promoted_task() -> None:
    result = IntentResult(task_events=[TaskEvent(
        event_type="update",
        operation="require_confirmation",
        link_type="candidate",
        link_id="candidate-1",
        task_description={"deadline": "14:30"},
        evidence_message_ids=["m2"],
    )])
    candidate = _candidate("candidate-1", "退款异常恢复")
    candidate.update({
        "status": "merged",
        "merged_task_id": "task-1",
        "target_task_id": "task-1",
    })

    resolutions = WorkIdentityResolver().resolve(
        result,
        _message("两点半前收齐恢复结果"),
        candidates=[candidate],
        tasks={"task-1": {"id": "task-1", "title": "退款异常恢复"}},
    )

    assert resolutions[0].outcome == "redirected_promoted_candidate_to_task"
    assert result.task_events[0].link_type == "task"
    assert result.task_events[0].link_id == "task-1"
    assert "existing_task_match" in result.task_events[0].reason_codes


def test_state_merger_cannot_reverse_preserved_new_work_identity() -> None:
    store = TaskStateStore()
    store.candidates.append(_candidate(
        "candidate-review",
        "AI 客服摘要服务接入可行性评估",
    ))
    result = IntentResult(task_events=[TaskEvent(
        event_type="create",
        operation="propose_update",
        link_type="new_intent",
        formation_signal="task_proposed",
        task_description={
            "title": "AI 客服摘要服务直接接入生产",
            "constraints": ["安全评估完成前不得接生产"],
        },
        evidence_message_ids=["m2"],
        reason_codes=["explicit_task_request", "proposal_only"],
        confidence=0.9,
    )])

    merge = store.merge_intent(
        _message("这周五直接接生产，先给一个小客户用"),
        result,
        {
            "provider": "test",
            "model": "test",
            "work_identity_resolution": [{
                "event_index": 0,
                "outcome": "preserved_typed_new_work",
            }],
        },
    )

    assert len(store.candidates) == 2
    assert merge["merge_actions"][0]["candidate_updated"] is False
    assert merge["merge_actions"][0]["candidate_id"] != "candidate-review"


def test_unique_context_link_binds_unnamed_increment() -> None:
    result = IntentResult(
        task_events=[TaskEvent(
            event_type="deadline_change",
            link_type="new_intent",
            task_description={"deadline": "今天 17:00"},
        )],
        context_links=[ContextLink(
            link_type="candidate",
            link_id="candidate-1",
            task_title="支付异常排查",
        )],
    )
    WorkIdentityResolver().resolve(
        result,
        _message("截止改成今天五点"),
        candidates=[_candidate("candidate-1", "支付异常排查")],
        tasks={},
    )
    assert result.task_events[0].link_id == "candidate-1"


def test_invalid_reference_fails_closed_instead_of_guessing() -> None:
    result = IntentResult(task_events=[TaskEvent(
        event_type="update",
        operation="propose_update",
        link_type="candidate",
        link_id="invented-id",
        task_description={"title": "不相同的任务"},
    )])
    resolutions = WorkIdentityResolver().resolve(
        result,
        _message("补一下"),
        candidates=[
            _candidate("candidate-1", "支付异常排查"),
            _candidate("candidate-2", "登录异常排查"),
        ],
        tasks={},
    )
    assert result.task_events[0].operation == "require_confirmation"
    assert result.task_events[0].link_id == "invented-id"
    assert resolutions[0].outcome == "invalid_reference_unresolved"


def test_exact_goal_context_seeds_identity_without_copying_goal_facts() -> None:
    result = IntentResult(
        task_events=[TaskEvent(
            event_type="update",
            operation="propose_update",
            link_type="new_intent",
            formation_signal="task_proposed",
            task_description={"risks": ["异步压缩改动尚未证实"]},
            evidence_message_ids=["m2"],
        )],
        context_links=[ContextLink(
            link_type="task",
            link_id="",
            task_title="排查报表导出卡99%问题",
        )],
    )
    resolutions = WorkIdentityResolver().resolve(
        result,
        _message("8.14 动过异步压缩，但先别认定它是根因"),
        candidates=[],
        tasks={},
        goals=[{
            "id": "goal-1",
            "status": "collecting",
            "goal": "排查报表导出卡99%问题",
            "facts": {"private": "must-not-copy"},
        }],
    )
    event = result.task_events[0]
    assert resolutions[0].outcome == "seeded_from_exact_goal_context"
    assert event.task_description.title == "排查报表导出卡99%问题"
    assert event.task_description.objective == "排查报表导出卡99%问题"
    assert event.task_description.risks == ["异步压缩改动尚未证实"]
    assert "must-not-copy" not in event.model_dump_json()


def test_goal_context_does_not_form_task_for_fact_only_supplement() -> None:
    result = IntentResult(
        task_events=[TaskEvent(
            event_type="update",
            operation="propose_update",
            link_type="new_intent",
            formation_signal="none",
            task_description={"risks": ["异步压缩改动尚未证实"]},
            evidence_message_ids=["m2"],
        )],
        context_links=[ContextLink(
            link_type="goal",
            link_id="goal-1",
            task_title="",
        )],
    )
    resolutions = WorkIdentityResolver().resolve(
        result,
        _message("8.14 动过异步压缩，但先别认定它是根因"),
        candidates=[],
        tasks={},
        goals=[{
            "id": "goal-1",
            "status": "collecting",
            "goal": "排查报表导出卡99%问题",
        }],
    )

    assert resolutions[0].outcome == "new_or_ambiguous"
    assert result.task_events[0].task_description.title == "未命名任务"


def test_goal_context_binds_exact_candidate_lineage() -> None:
    result = IntentResult(
        task_events=[TaskEvent(
            event_type="update",
            operation="propose_update",
            link_type="new_intent",
            formation_signal="none",
            task_description={"dependencies": ["等待退款回冲入仓确认"]},
            evidence_message_ids=["m2"],
        )],
        context_links=[ContextLink(
            link_type="goal",
            link_id="goal-1",
            task_title="业务指标周报",
        )],
    )
    resolutions = WorkIdentityResolver().resolve(
        result,
        _message("退款回冲十点入仓，等我确认"),
        candidates=[_candidate("candidate-1", "一页业务指标周报")],
        tasks={},
        goals=[{
            "id": "goal-1",
            "status": "ready",
            "goal": "业务指标周报",
            "task_refs": [{"type": "candidate", "id": "candidate-1"}],
        }],
    )

    assert resolutions[0].outcome == "bound_existing_work"
    assert resolutions[0].evidence == "unique exact Goal lineage"
    assert result.task_events[0].link_type == "candidate"
    assert result.task_events[0].link_id == "candidate-1"


def test_exact_goal_id_misplaced_in_task_slot_becomes_named_new_intent() -> None:
    result = IntentResult(task_events=[TaskEvent(
        event_type="update",
        operation="propose_update",
        link_type="task",
        link_id="goal-1",
        task_description={"constraints": ["日志只保留必要字段"]},
        evidence_message_ids=["m2"],
    )])
    resolutions = WorkIdentityResolver().resolve(
        result,
        _message("日志别复制整段，只留必要字段"),
        candidates=[],
        tasks={},
        goals=[{
            "id": "goal-1",
            "status": "collecting",
            "goal": "排查企业客户报表导出卡99%问题",
        }],
    )
    event = result.task_events[0]
    assert resolutions[0].outcome == (
        "projected_exact_goal_reference_to_new_intent"
    )
    assert event.link_type == "new_intent"
    assert event.link_id is None
    assert event.task_description.title == "排查企业客户报表导出卡99%问题"


def test_risk_only_delta_without_identity_does_not_create_unnamed_candidate() -> None:
    store = TaskStateStore()
    result = store.merge_intent(
        _message("8.14 动过异步压缩，但先别认定它是根因"),
        IntentResult(task_events=[TaskEvent(
            event_type="update",
            operation="propose_update",
            affected_fields=["risk"],
            link_type="new_intent",
            task_description={"risks": ["异步压缩改动尚未证实"]},
            evidence_message_ids=["m2"],
            reason_codes=["explicit_risk", "context_reference"],
            confidence=0.9,
        )]),
        {"provider": "test", "model": "test"},
    )
    assert result["merge_actions"][0]["mode"] == "ignored"
    assert store.candidates == []


def test_material_fact_contributor_is_a_provenance_participant() -> None:
    event = TaskEvent(
        event_type="update",
        operation="propose_update",
        affected_fields=["risk"],
        link_type="candidate",
        link_id="candidate-1",
        task_description={"risks": ["退款回冲未入仓会使收入偏高"]},
        evidence_message_ids=["m2"],
        reason_codes=["context_reference"],
        confidence=0.9,
    )
    message = _message("退款回冲未入仓会使收入偏高")

    _assign_candidate_participants(event, message)

    assert event.task_description.participants == ["负责人"]


def test_exact_capability_id_outranks_free_text_overlap() -> None:
    members = [
        {
            "id": "agent-product",
            "displayName": "产品诊断助手",
            "actorType": "agent",
            "roles": ["product_diagnosis"],
            "metadata": {"capabilities": [{"id": "product_diagnosis"}]},
        },
        {
            "id": "agent-impact",
            "displayName": "客户影响分析助手",
            "actorType": "agent",
            "metadata": {"capabilities": [{"id": "impact_analysis"}]},
        },
    ]
    assert resolve_agent_for_capabilities(
        members,
        ["product_diagnosis"],
    ) == "产品诊断助手"
