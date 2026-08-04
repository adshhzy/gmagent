from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Literal

from .pre_filter import PrefilterResult
from .interaction_policy import is_goal_inquiry_text as _is_goal_inquiry_text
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
}

_EXACT_WEEKDAY_QUERY = re.compile(
    r"^(?:请问|请告诉我|麻烦问下)?\s*(?:今天|现在)(?:是)?"
    r"(?:星期几|周几)[\s?？。!！]*$",
    re.I,
)
_EXACT_DATE_QUERY = re.compile(
    r"^(?:请问|请告诉我|麻烦问下)?\s*(?:今天|现在)(?:是|的)?"
    r"(?:几号|什么日期|日期是什么)[\s?？。!！]*$",
    re.I,
)
_EXACT_TIME_QUERY = re.compile(
    r"^(?:请问|请告诉我|麻烦问下)?\s*(?:现在|当前)(?:是)?"
    r"(?:几点|什么时间|时间是什么)[\s?？。!！]*$",
    re.I,
)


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
    )
    task_ids, task_reasons = _relevant_records(
        message,
        active_tasks,
        id_key="id",
        text_builder=_task_text,
    )
    candidate_ids, candidate_reasons = _relevant_records(
        message,
        active_candidates,
        id_key="id",
        text_builder=_candidate_text,
    )

    contextual_followup = _is_weak_followup(message, signals)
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
        contextual_followup
        and not task_ids
        and not candidate_ids
        and len(active_tasks) + len(active_candidates) == 1
        and active_object_count == 1
    ):
        if active_tasks:
            task_ids = [str(active_tasks[0]["id"])]
        else:
            candidate_ids = [str(active_candidates[0]["id"])]
        task_reasons.append("single_active_task_followup")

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

    if relevant_task and followup:
        return RoutingDecision(
            route="task_intent",
            reason_codes=("relevant_task_followup", *context.relation_reason_codes),
            confidence=0.96,
            context_budget="standard",
            safety_lane=safety_lane,
            effect_hint=effect_hint,
            durability_hint="durable",
        )
    if relevant_goal and followup and not relevant_task:
        return RoutingDecision(
            route="message_act",
            reason_codes=("relevant_goal_followup", *context.relation_reason_codes),
            confidence=0.96,
            context_budget="small",
            safety_lane=safety_lane,
            effect_hint=effect_hint,
        )
    if weak_followup and context.active_task_count:
        return RoutingDecision(
            route="task_intent",
            reason_codes=("ambiguous_active_task_followup",),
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

    explicit_independent_work = bool(
        extract_explicit_independent_work_label(message.text)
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
            route="task_intent",
            reason_codes=("durable_task_signals",),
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
            route="task_intent",
            reason_codes=("relevant_task_context", *context.relation_reason_codes),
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


def build_deterministic_message_act(message: ChatMessage) -> MessageAct | None:
    text = str(message.text or "").strip()
    if not (
        _EXACT_WEEKDAY_QUERY.fullmatch(text)
        or _EXACT_DATE_QUERY.fullmatch(text)
        or _EXACT_TIME_QUERY.fullmatch(text)
    ):
        return None
    return MessageAct(
        act_type="question",
        semantic_kind="informational_query",
        operation="open",
        link_type="new_goal",
        goal_key="date_time_query",
        goal=text,
        requested_effect="read_only",
        durability="immediate",
        required_capabilities=[],
        evidence_message_ids=[message.id],
        confidence=1.0,
    )


def _relevant_records(
    message: ChatMessage,
    records: list[dict[str, Any]],
    *,
    id_key: str,
    text_builder: Any,
) -> tuple[list[str], list[str]]:
    related: list[str] = []
    reasons: list[str] = []
    query_tokens = _tokens(message.text)
    for record in records:
        record_id = str(record.get(id_key) or "").strip()
        if not record_id:
            continue
        record_text = text_builder(record)
        record_tokens = _tokens(record_text)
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
        title = str(record.get("title") or record.get("goal") or "").strip()
        title_match = bool(title and title.casefold() in message.text.casefold())
        if explicit_id or reply_match or thread_match or title_match or overlap >= 2:
            related.append(record_id)
            if explicit_id:
                reasons.append("explicit_state_id")
            if reply_match:
                reasons.append("reply_to_state_evidence")
            if thread_match:
                reasons.append("same_thread")
            if title_match:
                reasons.append("state_title_match")
            if overlap >= 2:
                reasons.append("state_semantic_overlap")
    return related, reasons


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
