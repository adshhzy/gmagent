from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from typing import Any, Literal

from .pre_filter import PrefilterResult
from .interaction_policy import is_goal_inquiry_text as _is_goal_inquiry_text
from .intent_shared.deterministic_capabilities import (
    match_deterministic_capability,
)
from .schema import ChatMessage, MessageAct
from .semantic_policy import extract_explicit_independent_work_label


RouteMode = Literal[
    "drop",
    "observe",
    "deterministic",
    "message_act",
    "task_intent",
    "hybrid",
]

ACTIVE_GOAL_STATUSES = {
    "collecting",
    "ready",
    "awaiting_confirmation",
    "authorized",
    "queued",
    "executing",
    "waiting",
}
INACTIVE_TASK_STATUSES = {
    "cancelled",
    "completed",
    "closed",
    "done",
    "rejected",
    "superseded",
}
INACTIVE_CANDIDATE_STATUSES = {
    "ignored",
    "rejected",
    "promoted",
    "merged",
    "cancelled",
}
FOLLOWUP_SIGNALS = {
    "approval_ack",
    "approval",
    "cancel_followup",
    "change",
    "context_reference",
    "decision",
    "deadline",
    "progress_update",
    "reply_context",
    "thread_context",
}
WEAK_FOLLOWUP_SIGNALS = {
    "approval_ack",
    "cancel_followup",
    "change",
    "context_reference",
    "progress_update",
    "reply_context",
    "thread_context",
}
TASK_LIFECYCLE_FOLLOWUP_SIGNALS = {
    "approval_ack",
    "approval",
    "cancel_followup",
    "change",
    "decision",
    "deadline",
    "progress_update",
    "risk",
    "scope",
}
LIGHT_SEMANTIC_SIGNALS = {
    "service_request",
    "service_context",
    "question",
    "transformation_request",
    "one_shot_action",
    "privileged_effect",
    "destructive_effect",
    "english_request",
}
SEMANTIC_SCOPE_SIGNALS = {
    "quoted_content",
    "reported_speech",
    "negated_action",
    "hypothetical",
}
DURABLE_SIGNALS = {
    "agent_handoff",
    "owner",
    "deadline",
    "scope",
    "approval",
    "decision",
    "implicit_work",
    "multi_action",
    "current_work_plan",
}

@dataclass(frozen=True)
class RoutingContext:
    relevant_goal_ids: tuple[str, ...] = ()
    relevant_task_ids: tuple[str, ...] = ()
    relevant_candidate_ids: tuple[str, ...] = ()
    relation_reason_codes: tuple[str, ...] = ()
    active_goal_count: int = 0
    active_task_count: int = 0

    @property
    def has_relevant_goal(self) -> bool:
        return bool(self.relevant_goal_ids)

    @property
    def has_relevant_task(self) -> bool:
        return bool(self.relevant_task_ids or self.relevant_candidate_ids)

    def to_dict(self) -> dict[str, Any]:
        return {
            "relevantGoalIds": list(self.relevant_goal_ids),
            "relevantTaskIds": list(self.relevant_task_ids),
            "relevantCandidateIds": list(self.relevant_candidate_ids),
            "relationReasonCodes": list(self.relation_reason_codes),
            "activeGoalCount": self.active_goal_count,
            "activeTaskCount": self.active_task_count,
        }


@dataclass(frozen=True)
class RoutingDecision:
    route: RouteMode
    reason_codes: tuple[str, ...]
    confidence: float
    context_budget: Literal["none", "small", "standard", "expanded"]
    safety_lane: bool = False
    effect_hint: Literal[
        "none",
        "read_only",
        "reversible",
        "privileged",
        "destructive",
    ] = "none"
    durability_hint: Literal[
        "immediate",
        "session",
        "durable",
        "scheduled",
    ] = "session"

    @property
    def should_analyze(self) -> bool:
        return self.route not in {"drop", "observe"}

    @property
    def needs_message_acts(self) -> bool:
        return self.route in {"message_act", "hybrid"}

    @property
    def needs_task_intent(self) -> bool:
        return self.route in {"task_intent", "hybrid"}

    def to_dict(self) -> dict[str, Any]:
        return {
            "route": self.route,
            "reasonCodes": list(self.reason_codes),
            "confidence": self.confidence,
            "contextBudget": self.context_budget,
            "safetyLane": self.safety_lane,
            "effectHint": self.effect_hint,
            "durabilityHint": self.durability_hint,
            "shouldAnalyze": self.should_analyze,
            "needsMessageActs": self.needs_message_acts,
            "needsTaskIntent": self.needs_task_intent,
        }


def build_routing_context(
    message: ChatMessage,
    *,
    goal_tracks: list[dict[str, Any]],
    tasks: dict[str, dict[str, Any]],
    candidates: list[dict[str, Any]],
    prefilter: PrefilterResult,
) -> RoutingContext:
    signals = set(prefilter.matched_signals)
    explicit_independent_work = bool(
        extract_explicit_independent_work_label(message.text)
    )
    # An additive marker in a later clause proves that the message contains at
    # least one new work item; it does *not* prove that an earlier clause stops
    # referring to existing work.  Applying exact-only retrieval to the whole
    # utterance turned messages such as ``先补旧任务的验收；另外做一份报告``
    # into a single new-task lane and removed the context needed by the first
    # clause.  Only a message whose first substantive clause introduces the
    # independent work may narrow fuzzy existing-work retrieval globally.
    first_substantive_clause = next(
        (
            clause.strip()
            for clause in re.split(r"[，,；;。！？!?\n]+", message.text)
            if clause.strip()
        ),
        "",
    )
    standalone_explicit_independent_work = bool(
        first_substantive_clause
        and extract_explicit_independent_work_label(first_substantive_clause)
    )
    active_goals = [
        goal
        for goal in goal_tracks
        if isinstance(goal, dict)
        and goal.get("id")
        and str(goal.get("status") or "") in ACTIVE_GOAL_STATUSES
    ]
    active_tasks = [
        task
        for task in tasks.values()
        if isinstance(task, dict)
        and task.get("id")
        and str(task.get("status") or "").casefold() not in INACTIVE_TASK_STATUSES
    ]
    active_candidates = [
        candidate
        for candidate in candidates
        if isinstance(candidate, dict)
        and candidate.get("id")
        and str(candidate.get("status") or "pending").casefold()
        not in INACTIVE_CANDIDATE_STATUSES
    ]

    goal_ids, goal_reasons = _relevant_records(
        message,
        active_goals,
        id_key="id",
        text_builder=_goal_text,
        exact_identity_only=standalone_explicit_independent_work,
        allow_unique_anaphor=False,
    )
    task_ids, task_reasons = _relevant_records(
        message,
        active_tasks,
        id_key="id",
        text_builder=_task_text,
        exact_identity_only=standalone_explicit_independent_work,
        allow_unique_anaphor=True,
    )
    candidate_ids, candidate_reasons = _relevant_records(
        message,
        active_candidates,
        id_key="id",
        text_builder=_candidate_text,
        exact_identity_only=standalone_explicit_independent_work,
        allow_unique_anaphor=True,
    )

    if (
        not task_ids
        and not candidate_ids
        and not standalone_explicit_independent_work
    ):
        owned_records = [
            ("task", item)
            for item in active_tasks
            if _record_owner_matches_message(item, message)
        ] + [
            ("candidate", item)
            for item in active_candidates
            if _record_owner_matches_message(item, message)
        ]
        owned_lineages = {
            str(item.get("work_intent_id") or f"{kind}:{item.get('id')}")
            for kind, item in owned_records
        }
        if len(owned_lineages) == 1:
            task_ids = [
                str(item["id"])
                for kind, item in owned_records
                if kind == "task"
            ]
            candidate_ids = [
                str(item["id"])
                for kind, item in owned_records
                if kind == "candidate"
            ]
            task_reasons.append("unique_active_work_owned_by_author")

    contextual_followup = _is_weak_followup(message, signals)
    task_lifecycle_followup = bool(
        signals.intersection(TASK_LIFECYCLE_FOLLOWUP_SIGNALS)
        and not extract_explicit_independent_work_label(message.text)
    )
    goal_inquiry = _is_goal_inquiry_text(message.text)
    active_object_count = (
        len(active_goals) + len(active_tasks) + len(active_candidates)
    )
    if (
        goal_inquiry
        and not goal_ids
        and len(active_goals) == 1
        and active_object_count == 1
        and _same_goal_requester(message, active_goals[0])
    ):
        goal_ids = [str(active_goals[0]["id"])]
        goal_reasons.append("recent_requester_goal_inquiry")
    if (
        contextual_followup
        and not goal_ids
        and len(active_goals) == 1
        and active_object_count == 1
    ):
        goal_ids = [str(active_goals[0]["id"])]
        goal_reasons.append("single_active_goal_followup")
    if (
        (contextual_followup or task_lifecycle_followup)
        and not task_ids
        and not candidate_ids
        and len(active_tasks) + len(active_candidates) == 1
        and active_object_count == 1
    ):
        if active_tasks:
            task_ids = [str(active_tasks[0]["id"])]
        else:
            candidate_ids = [str(active_candidates[0]["id"])]
        task_reasons.append(
            "single_active_task_lifecycle_followup"
            if task_lifecycle_followup
            else "single_active_task_followup"
        )

    return RoutingContext(
        relevant_goal_ids=tuple(_unique(goal_ids)),
        relevant_task_ids=tuple(_unique(task_ids)),
        relevant_candidate_ids=tuple(_unique(candidate_ids)),
        relation_reason_codes=tuple(_unique([
            *goal_reasons,
            *task_reasons,
            *candidate_reasons,
        ])),
        active_goal_count=len(active_goals),
        active_task_count=len(active_tasks) + len(active_candidates),
    )


def refine_routing_context_from_typed_acts(
    context: RoutingContext,
    message: ChatMessage,
    message_acts: list[MessageAct],
    *,
    tasks: dict[str, dict[str, Any]],
    candidates: list[dict[str, Any]],
    goal_tracks: list[dict[str, Any]] | None = None,
) -> RoutingContext:
    """Expose one unambiguous active work item for a typed task update.

    Initial routing intentionally uses cheap local evidence and can miss a
    colloquial continuation such as ``所以改周六？``. MessageAct extraction
    runs before TaskDelta extraction and gives us a stronger typed observation
    without adding another free-text repair rule. When exactly one active
    Task/Candidate exists, a ``task_update`` act proves that it is safe to make
    that ID visible to the identity resolver. Two active objects remain
    ambiguous and are never collapsed.

    Explicit independent-work wording keeps its new-intent lane even if a
    provider happens to label the act as ``task_update``.
    """

    active_goals = [
        goal
        for goal in goal_tracks or []
        if isinstance(goal, dict)
        and goal.get("id")
        and str(goal.get("status") or "") in ACTIVE_GOAL_STATUSES
    ]
    active_goal_ids = {str(goal.get("id")) for goal in active_goals}
    exact_link_goal_ids = [
        str(act.link_id)
        for act in message_acts
        if act.link_type == "goal"
        and str(act.link_id or "") in active_goal_ids
    ]
    exact_goal_key_ids: list[str] = []
    for act in message_acts:
        goal_key = str(act.goal_key or "").strip()
        if not goal_key:
            continue
        matches = [
            str(goal.get("id"))
            for goal in active_goals
            if str(goal.get("semantic_key") or "").strip() == goal_key
        ]
        if len(matches) == 1:
            exact_goal_key_ids.extend(matches)
    exact_typed_goal_ids = tuple(_unique([
        *exact_link_goal_ids,
        *exact_goal_key_ids,
    ]))
    if exact_typed_goal_ids:
        # MessageAct extraction precedes TaskDelta extraction. An exact typed
        # Goal reference is stronger than the lexical router and is safe to
        # expose even when another act in the same message opens a possible
        # child/new work item. It supplies context only; the identity resolver
        # still decides same_work/child_work/independent_work and never mutates
        # a Goal merely because it was made visible.
        exact_goal_refs = [
            ref
            for goal in goal_tracks or []
            if isinstance(goal, dict)
            and str(goal.get("id") or "") in exact_typed_goal_ids
            for ref in goal.get("task_refs") or []
            if isinstance(ref, dict)
        ]
        owned_task_ids = {
            str(ref.get("id") or "")
            for ref in exact_goal_refs
            if str(ref.get("type") or "") == "task"
        }
        owned_candidate_ids = {
            str(ref.get("id") or "")
            for ref in exact_goal_refs
            if str(ref.get("type") or "") == "candidate"
        }
        # The typed act has already selected an exact Goal. A lexical router
        # hit for a different Task/Candidate must not remain co-equal context:
        # that lets the compatibility lane overwrite a correct Goal identity.
        # Retain only exact persisted lineage owned by the selected Goal.
        context = replace(
            context,
            relevant_goal_ids=tuple(_unique([
                *context.relevant_goal_ids,
                *exact_typed_goal_ids,
            ])),
            relevant_task_ids=tuple(
                task_id
                for task_id in context.relevant_task_ids
                if task_id in owned_task_ids
            ),
            relevant_candidate_ids=tuple(
                candidate_id
                for candidate_id in context.relevant_candidate_ids
                if candidate_id in owned_candidate_ids
            ),
            relation_reason_codes=tuple(_unique([
                *context.relation_reason_codes,
                *(
                    ["typed_act_exact_goal_reference"]
                    if exact_link_goal_ids
                    else []
                ),
                *(
                    ["typed_act_exact_goal_key"]
                    if exact_goal_key_ids
                    else []
                ),
            ])),
        )
        return context

    if context.has_relevant_task:
        return context
    if extract_explicit_independent_work_label(message.text):
        return context
    typed_update = any(
        act.semantic_kind == "task_update"
        and act.operation in {
            "refine",
            "correct",
            "resolve",
            "block",
            "cancel",
            "close",
        }
        for act in message_acts
    )
    if not typed_update:
        return context

    active_tasks = [
        task
        for task in tasks.values()
        if isinstance(task, dict)
        and task.get("id")
        and str(task.get("status") or "").casefold()
        not in INACTIVE_TASK_STATUSES
    ]
    active_candidates = [
        candidate
        for candidate in candidates
        if isinstance(candidate, dict)
        and candidate.get("id")
        and str(candidate.get("status") or "pending").casefold()
        not in INACTIVE_CANDIDATE_STATUSES
    ]
    if len(active_tasks) + len(active_candidates) != 1:
        return context
    reasons = tuple(_unique([
        *context.relation_reason_codes,
        "typed_task_update_single_active_work",
    ]))
    if active_tasks:
        return replace(
            context,
            relevant_task_ids=(str(active_tasks[0]["id"]),),
            relation_reason_codes=reasons,
        )
    return replace(
        context,
        relevant_candidate_ids=(str(active_candidates[0]["id"]),),
        relation_reason_codes=reasons,
    )


def decide_route(
    message: ChatMessage,
    prefilter: PrefilterResult,
    context: RoutingContext,
) -> RoutingDecision:
    signals = set(prefilter.matched_signals)
    structural_context = bool(
        signals.intersection({
            "reply_context",
            "thread_context",
            "attachment",
            "agent_message",
            "gm_mention",
        })
    )
    if prefilter.hard_skip and not structural_context:
        return RoutingDecision(
            route="drop",
            reason_codes=("hard_skip",),
            confidence=1.0,
            context_budget="none",
        )
    if "social_ping" in signals and "gm_mention" not in signals:
        return RoutingDecision(
            route="observe",
            reason_codes=("social_ping_to_other_member",),
            confidence=0.98,
            context_budget="none",
        )

    deterministic_act = build_deterministic_message_act(message)
    if deterministic_act is not None:
        return RoutingDecision(
            route="deterministic",
            reason_codes=("exact_deterministic_query",),
            confidence=1.0,
            context_budget="none",
            effect_hint="read_only",
            durability_hint="immediate",
        )

    safety_lane = "safety_threat" in signals
    effect_hint = _effect_hint(signals)
    light_semantics = bool(signals.intersection(LIGHT_SEMANTIC_SIGNALS))
    relevant_goal = context.has_relevant_goal
    relevant_task = context.has_relevant_task
    followup = bool(
        signals.intersection(FOLLOWUP_SIGNALS)
        or _is_goal_inquiry_text(message.text)
    )
    weak_followup = _is_weak_followup(message, signals)
    explicit_independent_work = bool(
        extract_explicit_independent_work_label(message.text)
    )
    execution_closure_candidate = _needs_execution_closure_control_lane(
        signals
    )
    candidate_formation_control = _needs_candidate_formation_control_lane(
        message.text,
        context,
    )

    if relevant_task and followup:
        return RoutingDecision(
            route=(
                "hybrid"
                if (
                    explicit_independent_work
                    or execution_closure_candidate
                    or candidate_formation_control
                    or "agent_handoff" in signals
                )
                else "task_intent"
            ),
            reason_codes=(
                "relevant_task_followup",
                *(
                    ("explicit_independent_work_followup",)
                    if explicit_independent_work
                    else ()
                ),
                *(
                    ("execution_closure_control_lane",)
                    if execution_closure_candidate
                    else ()
                ),
                *(
                    ("candidate_formation_control_lane",)
                    if candidate_formation_control
                    else ()
                ),
                *(
                    ("agent_handoff_requires_execution_observation",)
                    if "agent_handoff" in signals
                    else ()
                ),
                *context.relation_reason_codes,
            ),
            confidence=0.96,
            context_budget="standard",
            safety_lane=safety_lane,
            effect_hint=effect_hint,
            durability_hint="durable",
        )
    if relevant_goal and followup and not relevant_task:
        parallel_task_requires_identity = context.active_task_count > 0
        return RoutingDecision(
            route=(
                "hybrid"
                if (
                    explicit_independent_work
                    or execution_closure_candidate
                    or parallel_task_requires_identity
                    or "agent_handoff" in signals
                )
                else "message_act"
            ),
            reason_codes=(
                "relevant_goal_followup",
                *(
                    ("explicit_independent_work_followup",)
                    if explicit_independent_work
                    else ()
                ),
                *(
                    ("execution_closure_control_lane",)
                    if execution_closure_candidate
                    else ()
                ),
                *(
                    ("parallel_task_requires_typed_identity",)
                    if parallel_task_requires_identity
                    else ()
                ),
                *(
                    ("agent_handoff_requires_execution_observation",)
                    if "agent_handoff" in signals
                    else ()
                ),
                *context.relation_reason_codes,
            ),
            confidence=0.96,
            context_budget=(
                "standard"
                if (
                    explicit_independent_work
                    or execution_closure_candidate
                    or parallel_task_requires_identity
                    or "agent_handoff" in signals
                )
                else "small"
            ),
            safety_lane=safety_lane,
            effect_hint=effect_hint,
            durability_hint=(
                "durable"
                if (
                    explicit_independent_work
                    or execution_closure_candidate
                    or parallel_task_requires_identity
                    or "agent_handoff" in signals
                )
                else "session"
            ),
        )
    if weak_followup and context.active_task_count:
        multiple_active_work = (
            context.active_task_count + context.active_goal_count > 1
        )
        return RoutingDecision(
            route=(
                "hybrid"
                if multiple_active_work
                else "task_intent"
            ),
            reason_codes=(
                "ambiguous_multi_task_followup_requires_typed_identity"
                if multiple_active_work
                else "ambiguous_active_task_followup",
            ),
            confidence=0.78,
            context_budget="standard",
            safety_lane=safety_lane,
            effect_hint=effect_hint,
            durability_hint="durable",
        )
    if weak_followup and context.active_goal_count:
        return RoutingDecision(
            route="message_act",
            reason_codes=("ambiguous_active_goal_followup",),
            confidence=0.78,
            context_budget="small",
            safety_lane=safety_lane,
            effect_hint=effect_hint,
        )

    task_score, multiple_deliverables = _task_score(message.text, signals)
    simple_one_shot = bool(
        signals.intersection({
            "one_shot_action",
            "transformation_request",
            "privileged_effect",
            "destructive_effect",
        })
        and not signals.intersection(DURABLE_SIGNALS)
        and not multiple_deliverables
        and not explicit_independent_work
    )
    if simple_one_shot:
        task_score = min(task_score, 2)

    if safety_lane:
        return RoutingDecision(
            route="hybrid" if light_semantics else "task_intent",
            reason_codes=("safety_lane",),
            confidence=0.99,
            context_budget="expanded",
            safety_lane=True,
            effect_hint=effect_hint,
            durability_hint="durable" if task_score >= 3 else "session",
        )

    # Quoted, reported, negated and hypothetical language changes the scope of
    # task-looking words. Do not create durable task state from lexical scores
    # alone; let MessageAct resolve whether there is an independent request.
    # A genuinely durable act can still promote this route to hybrid in engine.
    semantic_scope = signals.intersection(SEMANTIC_SCOPE_SIGNALS)
    # A clause-local negative constraint must not negate a positive work
    # commitment elsewhere in the same utterance. For example, "今晚十点我切
    # 只读副本，旧连接先别删" starts durable work and merely constrains cleanup.
    positive_commitment_with_negative_constraint = bool(
        semantic_scope == {"negated_action"}
        and re.search(
            r"(?:今天|明天|今晚|明早|本周|这周|下周|周[一二三四五六日天]|"
            r"\d{1,2}[:：]\d{2}|[一二两三四五六七八九十]{1,3}点)"
            r".{0,28}(?:我|我们|由|让|请|安排|帮我)?.{0,12}"
            r"(?:切|迁|挪|改期|调整|改到|发布|上线|执行|推进|交付|完成|产出|提交|监控|验证)",
            message.text,
            re.I,
        )
        and re.search(
            r"(?:先别|不要|无需|不用).{0,16}"
            r"(?:删|删除|清空|下线|断开|撤|全撤|暴露|发送|贴)|"
            r"(?:人|参会人|地点|会议室).{0,6}(?:别动|不变|别改)",
            message.text,
            re.I,
        )
    )
    if positive_commitment_with_negative_constraint:
        semantic_scope = set()
        task_score = max(task_score, 4)
    if semantic_scope:
        return RoutingDecision(
            route="message_act",
            reason_codes=(
                "semantic_scope_requires_interpretation",
                *sorted(semantic_scope),
            ),
            confidence=0.84,
            context_budget="small",
            effect_hint=effect_hint,
            durability_hint="session",
        )

    if _needs_ownership_control_lane(message.text, signals):
        # A concrete unresolved responsibility/permission statement needs both
        # views: MessageAct maintains the ownership interaction, while task
        # intent can still form or update a real durable task.
        return RoutingDecision(
            route="hybrid",
            reason_codes=("ownership_gap_and_work_semantics",),
            confidence=0.94,
            context_budget="standard",
            safety_lane=safety_lane,
            effect_hint=effect_hint,
            durability_hint="durable",
        )

    durable = bool(
        "agent_handoff" in signals
        or multiple_deliverables
        or task_score >= 4
    )
    if durable and light_semantics:
        meaningful_light = bool(signals.intersection(
            LIGHT_SEMANTIC_SIGNALS - {"question"}
        ))
        if meaningful_light:
            return RoutingDecision(
                route="hybrid",
                reason_codes=("mixed_goal_and_durable_task",),
                confidence=0.9,
                context_budget="standard",
                effect_hint=effect_hint,
                durability_hint="durable",
            )
    if durable:
        return RoutingDecision(
            # A direct Agent handoff has two independent meanings: durable
            # task facts and an execution request.  TaskDelta deliberately
            # does not author execution_decision, so routing this lane to the
            # task extractor alone silently replaces the model verdict with
            # the default ``skip``.  Keep the prefilter as a routing hint only
            # and let MessageAct produce the typed execution observation.
            route="hybrid" if "agent_handoff" in signals else "task_intent",
            reason_codes=(
                "durable_task_signals",
                *(
                    ("agent_handoff_requires_execution_observation",)
                    if "agent_handoff" in signals
                    else ()
                ),
            ),
            confidence=0.92,
            context_budget="standard",
            effect_hint=effect_hint,
            durability_hint="durable",
        )

    if light_semantics:
        return RoutingDecision(
            route="message_act",
            reason_codes=("lightweight_goal_signals",),
            confidence=0.9,
            context_budget="small",
            effect_hint=effect_hint,
            durability_hint=(
                "scheduled" if "service_request" in signals
                and re.search(r"(提醒|闹钟|到点|remind)", message.text, re.I)
                else "session"
            ),
        )

    if relevant_task:
        return RoutingDecision(
            route="hybrid" if candidate_formation_control else "task_intent",
            reason_codes=(
                "relevant_task_context",
                *(
                    ("candidate_formation_control_lane",)
                    if candidate_formation_control
                    else ()
                ),
                *context.relation_reason_codes,
            ),
            confidence=0.82,
            context_budget="standard",
            effect_hint=effect_hint,
            durability_hint="durable",
        )
    if relevant_goal or structural_context:
        return RoutingDecision(
            route="message_act",
            reason_codes=(
                "contextual_message",
                *context.relation_reason_codes,
            ),
            confidence=0.75,
            context_budget="small",
            effect_hint=effect_hint,
        )

    if prefilter.should_analyze:
        return RoutingDecision(
            route="message_act",
            reason_codes=("semantic_fallback_work_signals",),
            confidence=0.72,
            context_budget="small",
            effect_hint=effect_hint,
        )
    return RoutingDecision(
        route="message_act",
        reason_codes=("semantic_fallback_nontrivial",),
        confidence=0.62,
        context_budget="small",
        effect_hint=effect_hint,
    )


def _needs_ownership_control_lane(text: str, signals: set[str]) -> bool:
    if not signals.intersection({"owner", "implicit_work"}):
        return False
    value = str(text or "")
    return bool(re.search(
        r"谁(?:来|去|能|可以)?.{0,10}(?:负责|认领|配置|配|发布|跟进|处理|承接)|"
        r"(?:没人|没有人|无人|尚未有人|还没有人).{0,12}"
        r"(?:负责|处理|跟进|认领|承接|配置|发布|创建|准备|补)|"
        r"(?:没|没有|无).{0,4}(?:owner|负责人)|"
        r"我(?:能|可以|来).{0,10}(?:配|做|处理|负责|配置|发布).{0,28}"
        r"(?:但|可是|不过|拿不到|没权限|没有权限|还缺|仍缺)",
        value,
        re.I,
    ))


def _needs_execution_closure_control_lane(signals: set[str]) -> bool:
    """Route likely task authorization through the typed MessageAct lane.

    A durable follow-up can both finalize task state and authorize execution.
    TaskDelta owns the former; MessageAct owns the latter.  This boundary is
    intentionally structural rather than phrase based: a contextual reference
    plus both a deliverable and deadline is a strong closure candidate, as is
    an explicit approval/decision combined with material durable state.  The
    downstream authority policy still decides whether execution is permitted.
    """

    if {"context_reference", "deliverable", "deadline"}.issubset(signals):
        return True
    # A cancellation or withdrawal changes durable lifecycle state even when
    # the only currently linked object is a Goal.  Run both MessageAct and
    # TaskDelta lanes so destructive identity checks do not erase the semantic
    # update before it reaches the reducer.
    if "cancel_followup" in signals:
        return True
    return False


def _needs_candidate_formation_control_lane(
    text: str,
    context: RoutingContext,
) -> bool:
    """Request both typed lanes for a pending Candidate lifecycle decision.

    The regex is only a cost-aware routing trigger.  It never grants formation
    or mutation authority: TaskDelta must still confirm the exact Candidate,
    MessageAct must independently classify the utterance, and the directory
    authorization layer must verify the actor.
    """

    if not context.relevant_candidate_ids:
        return False
    return bool(re.search(
        r"(?:确认|同意|批准|拒绝|取消).{0,16}(?:立项|建任务|正式任务|执行)|"
        r"(?:确认|正式)立项|任务成立|"
        r"(?:建成|建立|创建|转成|转为|立为).{0,20}(?:正式)?任务|"
        r"(?:正式)?任务.{0,10}(?:建起来|建立起来|立起来)|"
        r"(?:也|就|先|直接)?\s*(?:建起来|立起来)|"
        r"(?:暂时|先)?(?:不要|别|不).{0,12}(?:建|立项)",
        str(text or ""),
        re.I,
    ))


def build_deterministic_message_act(message: ChatMessage) -> MessageAct | None:
    result = match_deterministic_capability(message)
    return result.message_act if result is not None else None


def _relevant_records(
    message: ChatMessage,
    records: list[dict[str, Any]],
    *,
    id_key: str,
    text_builder: Any,
    exact_identity_only: bool = False,
    allow_unique_anaphor: bool = False,
) -> tuple[list[str], list[str]]:
    related: list[str] = []
    reasons: list[str] = []
    query_tokens = _tokens(message.text)
    record_token_sets = [
        _tokens(text_builder(record))
        for record in records
    ]
    identity_token_sets = [
        _tokens(_record_identity_text(record))
        for record in records
    ]
    token_record_counts: dict[str, int] = {}
    for token_set in identity_token_sets:
        for token in token_set:
            token_record_counts[token] = token_record_counts.get(token, 0) + 1
    anaphoric_reference = bool(
        allow_unique_anaphor
        and _has_anaphoric_work_reference(message.text)
    )
    for record_index, record in enumerate(records):
        record_id = str(record.get(id_key) or "").strip()
        if not record_id:
            continue
        record_text = text_builder(record)
        record_tokens = record_token_sets[record_index]
        record_message_ids = _record_message_ids(record)
        explicit_id = record_id.casefold() in message.text.casefold()
        reply_match = bool(
            message.reply_to_message_id
            and message.reply_to_message_id in record_message_ids
        )
        thread_match = bool(
            message.thread_id
            and str(record.get("thread_id") or "") == message.thread_id
        )
        overlap = len(query_tokens & record_tokens)
        unique_token_overlap = {
            token
            for token in query_tokens & identity_token_sets[record_index]
            if len(token) >= 2 and token_record_counts.get(token) == 1
        }
        title = str(record.get("title") or record.get("goal") or "").strip()
        title_match = bool(title and title.casefold() in message.text.casefold())
        related_by_context = bool(
            explicit_id
            or title_match
            or (
                not exact_identity_only
                and (
                    reply_match
                    or thread_match
                    or overlap >= 2
                    or anaphoric_reference and bool(unique_token_overlap)
                )
            )
        )
        if related_by_context:
            related.append(record_id)
            if explicit_id:
                reasons.append("explicit_state_id")
            if reply_match and not exact_identity_only:
                reasons.append("reply_to_state_evidence")
            if thread_match and not exact_identity_only:
                reasons.append("same_thread")
            if title_match:
                reasons.append("state_title_match")
            if overlap >= 2 and not exact_identity_only:
                reasons.append("state_semantic_overlap")
            if (
                anaphoric_reference
                and unique_token_overlap
                and overlap < 2
                and not exact_identity_only
            ):
                # This is prompt-context retrieval, not mutation authority. A
                # deictic reference plus one token that discriminates exactly
                # one active record is enough to show that record to the typed
                # extractor, but it deliberately remains outside the engine's
                # hard identity evidence allowlist.
                reasons.append("unique_state_token_anaphor")
    return related, reasons


def _has_anaphoric_work_reference(text: str) -> bool:
    return bool(re.search(
        r"(?:这|那|该)(?:个|项|条|份|件|边|块|任务|工作|需求|调研|报告|方案)",
        str(text or ""),
    ))


def _record_identity_text(record: dict[str, Any]) -> str:
    title = str(record.get("title") or record.get("goal") or "").strip()
    if title:
        return title
    event = record.get("event")
    if not isinstance(event, dict):
        return ""
    description = event.get("task_description")
    if not isinstance(description, dict):
        return str(event.get("task_title") or "")
    return str(
        description.get("title")
        or event.get("task_title")
        or ""
    )


def _goal_text(goal: dict[str, Any]) -> str:
    return " ".join([
        str(goal.get("semantic_key") or ""),
        str(goal.get("goal") or ""),
        " ".join(
            f"{key} {value}"
            for key, value in (goal.get("facts") or {}).items()
        ),
    ])


def _task_text(task: dict[str, Any]) -> str:
    return _flatten_text([
        task.get("title"),
        task.get("objective"),
        task.get("deliverable"),
        task.get("owner"),
        task.get("participants"),
        task.get("scope"),
        task.get("inputs"),
        task.get("constraints"),
        task.get("dependencies"),
        task.get("risks"),
    ])


def _candidate_text(candidate: dict[str, Any]) -> str:
    event = candidate.get("event") if isinstance(candidate.get("event"), dict) else {}
    description = (
        event.get("task_description")
        if isinstance(event.get("task_description"), dict)
        else {}
    )
    return _flatten_text([
        candidate.get("title"),
        event.get("task_title"),
        description,
    ])


def _record_message_ids(record: dict[str, Any]) -> set[str]:
    values: set[str] = set()
    for key in (
        "message_id",
        "anchor_message_id",
        "reply_to_message_id",
        "source_message_id",
    ):
        if record.get(key):
            values.add(str(record[key]))
    for key in ("evidence_message_ids", "message_ids"):
        raw = record.get(key)
        if isinstance(raw, list):
            values.update(str(value) for value in raw if value)
    event = record.get("event")
    if isinstance(event, dict):
        values.update(_record_message_ids(event))
    history = record.get("history")
    if isinstance(history, list):
        for item in history[-20:]:
            if isinstance(item, dict):
                values.update(_record_message_ids(item))
    return values


def _task_score(text: str, signals: set[str]) -> tuple[int, bool]:
    score = 0
    score += 4 if "agent_handoff" in signals else 0
    score += 2 if "owner" in signals else 0
    score += 2 if "deliverable" in signals else 0
    score += 1 if "task_verb" in signals else 0
    # “需求/任务/调研”等任务对象不是单独的成立条件，但与执行动词、
    # 负责人请求或交付物组合时，应能把明确工作请求推过 durable 阈值。
    score += 1 if "task_noun" in signals else 0
    score += 1 if "deadline" in signals else 0
    score += 1 if "scope" in signals else 0
    score += 1 if "approval" in signals or "decision" in signals else 0
    score += 1 if "numeric_policy" in signals else 0
    score += 1 if "risk" in signals else 0
    score += 2 if "implicit_work" in signals else 0
    score += 2 if "multi_action" in signals else 0
    # A declared work plan remains durable state when the speaker asks whether
    # it should pause. The LLM resolves exact identity/lifecycle; routing must
    # not truncate that semantic evidence to the lightweight Goal lane.
    score += 3 if "current_work_plan" in signals else 0
    # Conversational formation such as “另外提一个培训文档任务” or
    # “另做一份价盘分析” is durable even without an imperative verb. The
    # shared extractor is narrower than a generic artifact keyword, so
    # “帮我分析一下” remains on the one-shot lane.
    if extract_explicit_independent_work_label(text):
        score += 4
    deliverable_terms = re.findall(
        r"(方案|文档|报告|清单|计划|排期|接口|脚本|代码|补丁|邮件|"
        r"材料|摘要|表格|页面|流程|SOP|结果|结论|看板|软文|名单|"
        r"文案|稿件|媒体稿|白皮书|"
        r"(?:设计|开发|构建|实现|创建|新建).{0,20}(?:Agent|智能体)|runbook|"
        r"report|plan|checklist|document|brief|proposal|article|post|copy)",
        str(text or ""),
        re.I,
    )
    multiple = len({value.casefold() for value in deliverable_terms}) >= 2
    if multiple:
        score += 2
    return score, multiple


def _is_weak_followup(message: ChatMessage, signals: set[str]) -> bool:
    if signals.intersection(WEAK_FOLLOWUP_SIGNALS):
        return True
    if "deadline" not in signals:
        return False
    independent_markers = {
        "agent_handoff",
        "deliverable",
        "one_shot_action",
        "service_request",
        "transformation_request",
    }
    return bool(
        len(str(message.text or "").strip()) <= 20
        and not signals.intersection(independent_markers)
    )


def _same_goal_requester(message: ChatMessage, goal: dict[str, Any]) -> bool:
    requester_id = str(goal.get("requester_id") or "").strip()
    if requester_id and message.author_id:
        return requester_id == str(message.author_id).strip()
    requester = str(goal.get("requester") or "").strip()
    return bool(requester and requester == str(message.author or "").strip())


def _record_owner_matches_message(
    record: dict[str, Any],
    message: ChatMessage,
) -> bool:
    description = (
        record.get("event", {}).get("task_description", {})
        if isinstance(record.get("event"), dict)
        else {}
    )
    owners = {
        str(value).strip()
        for value in (
            record.get("owner"),
            record.get("accountable_owner"),
            record.get("execution_owner"),
            description.get("owner") if isinstance(description, dict) else None,
        )
        if str(value or "").strip()
    }
    author_refs = {
        str(message.author or "").strip(),
        str(message.author_id or "").strip(),
    }
    author_refs.discard("")
    return bool(owners.intersection(author_refs))


def _effect_hint(
    signals: set[str],
) -> Literal["none", "read_only", "reversible", "privileged", "destructive"]:
    if "destructive_effect" in signals:
        return "destructive"
    if "privileged_effect" in signals:
        return "privileged"
    if signals.intersection({
        "service_request",
        "service_context",
        "question",
        "transformation_request",
    }):
        return "read_only"
    if signals.intersection({"one_shot_action", "task_verb"}):
        return "reversible"
    return "none"


def _tokens(value: Any) -> set[str]:
    normalized = str(value or "").casefold()
    tokens = set(re.findall(r"[a-z0-9_]+", normalized))
    for chunk in re.findall(r"[\u4e00-\u9fff]+", normalized):
        if len(chunk) == 1:
            tokens.add(chunk)
        else:
            tokens.update(
                chunk[index:index + 2]
                for index in range(len(chunk) - 1)
            )
    return tokens


def _flatten_text(value: Any) -> str:
    if isinstance(value, dict):
        return " ".join(
            f"{key} {_flatten_text(item)}"
            for key, item in value.items()
        )
    if isinstance(value, list):
        return " ".join(_flatten_text(item) for item in value)
    return str(value or "")


def _unique(values: list[str]) -> list[str]:
    return list(dict.fromkeys(value for value in values if value))


__all__ = [
    "RouteMode",
    "RoutingContext",
    "RoutingDecision",
    "build_deterministic_message_act",
    "build_routing_context",
    "decide_route",
]
