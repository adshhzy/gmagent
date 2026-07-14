from __future__ import annotations

import os
import re
import uuid
from datetime import UTC, datetime
from typing import Any

from .intent_skill import build_intent_skill_payload
from .llm_client import run_intent_skill
from .model_catalog import (
    BAILIAN_DISCOVERED_MODEL_COUNT,
    BAILIAN_MODELS,
    BAILIAN_VERIFIED_ACCESSIBLE_MODELS,
    DEEPSEEK_DISCOVERED_MODEL_COUNT,
    DEEPSEEK_MODELS,
    DEEPSEEK_VERIFIED_ACCESSIBLE_MODELS,
    DEFAULT_GM_MODEL,
    MODELARTS_DISCOVERED_MODEL_COUNT,
    MODELARTS_MODELS,
    MODELARTS_VERIFIED_ACCESSIBLE_MODELS,
    api_model_name,
    build_model_options,
    default_available_models,
    is_model_accessible,
    provider_for_model,
)
from .pre_filter import prefilter_message
from .schema import (
    ChatMessage,
    ChatMessageIn,
    CollaborationIntent,
    FieldMutation,
    IntentResult,
    StructuredTaskDescription,
    TaskEvent,
    split_gm_action,
)
from .state_merger import TaskStateStore, _merge_candidate_event, _score_task_readiness


class GMAgentEngine:
    def __init__(
        self,
        *,
        recent_message_limit: int = 20,
        expanded_recent_message_limit: int = 50,
        group_members: list[dict[str, Any]] | None = None,
    ) -> None:
        self.recent_message_limit = recent_message_limit
        self.expanded_recent_message_limit = expanded_recent_message_limit
        self.group_members = group_members or []
        self.task_formation_policy = _load_task_formation_policy()
        self.available_models = _load_available_models()
        self.selected_model = _initial_model(self.available_models)
        self.store = TaskStateStore(
            group_members=self.group_members,
            formation_policy=self.task_formation_policy,
        )

    def reset(self) -> None:
        self.store.reset()

    def set_group_members(self, group_members: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
        self.group_members = [
            dict(member)
            for member in (group_members or [])
            if isinstance(member, dict) and member.get("name")
        ]
        self.store.set_formation_context(group_members=self.group_members)
        return self.group_members

    def confirm_candidate(
        self,
        candidate_id: str,
        *,
        actor: str = "human",
        reason: str | None = None,
    ) -> dict[str, Any]:
        result = self.store.confirm_candidate(candidate_id, actor=actor, reason=reason)
        return {
            **result,
            "snapshot": self.snapshot(),
        }

    def reject_candidate(
        self,
        candidate_id: str,
        *,
        actor: str = "human",
        reason: str | None = None,
    ) -> dict[str, Any]:
        result = self.store.reject_candidate(candidate_id, actor=actor, reason=reason)
        return {
            **result,
            "snapshot": self.snapshot(),
        }

    async def ingest_message(
        self,
        raw_message: ChatMessageIn | dict[str, Any],
        *,
        force_mock: bool = False,
    ) -> dict[str, Any]:
        message = _normalize_message(raw_message)
        prefilter = prefilter_message(message)
        recent_limit = (
            self.expanded_recent_message_limit
            if prefilter.priority == "high"
            else self.recent_message_limit
        )

        recent_messages = [
            ChatMessage.model_validate(item) for item in self.store.get_recent_messages(recent_limit)
        ]
        self.store.add_message(message)

        if not prefilter.should_analyze:
            decision = self.store.record_skipped(message, prefilter)
            return {
                "message": message.model_dump(by_alias=True),
                "prefilter": prefilter.to_dict(),
                "analyzed": False,
                "decision": decision,
                "snapshot": self.store.snapshot(),
            }

        payload = build_intent_skill_payload(
            current_message=message,
            recent_messages=recent_messages,
            task_state_summary=self.store.build_state_summary(),
            unresolved_candidates=self.store.get_unresolved_candidates(
                5,
                include_recent_ignored=True,
            ),
            prefilter_result=prefilter.to_dict(),
            group_members=self.group_members,
        )

        result, meta = await run_intent_skill(
            payload,
            force_mock=force_mock,
            model=self.selected_model,
        )
        _repair_implementation_change_links(
            result,
            message,
            self.store.candidates,
            meta,
        )
        _normalize_task_event_semantics(result, message, meta, self.group_members)
        _repair_authoritative_context_updates(
            result,
            message,
            self.group_members,
            self.store.candidates,
            meta,
        )
        _enforce_downstream_impact_action(
            result,
            message,
            self.store.candidates,
            meta,
        )
        _enforce_collaboration_action(
            result,
            message,
            self.store.candidates,
            meta,
        )
        _normalize_agent_task_action(
            result,
            prefilter.to_dict(),
            message,
            meta,
            candidate_context=self.store.candidates,
            state_store=self.store,
            group_members=self.group_members,
        )
        merge_result = self.store.merge_intent(message, result, meta)

        return {
            "message": message.model_dump(by_alias=True),
            "prefilter": prefilter.to_dict(),
            "analyzed": True,
            "model": meta,
            "skill_result": result.model_dump(),
            "merge_result": merge_result,
            "snapshot": self.store.snapshot(),
        }

    def snapshot(self) -> dict[str, Any]:
        snapshot = self.store.snapshot()
        model_config = self.get_model_config()
        snapshot["modelConfig"] = model_config
        snapshot["model_config"] = model_config
        return snapshot

    def get_model_config(self) -> dict[str, Any]:
        current_provider = provider_for_model(self.selected_model)
        provider_status = {
            "deepseek": {
                "configured": bool(os.getenv("DEEPSEEK_API_KEY")),
                "selected_model_count": len(DEEPSEEK_MODELS),
                "verified_accessible_count": len(DEEPSEEK_VERIFIED_ACCESSIBLE_MODELS),
                "catalog_model_count": DEEPSEEK_DISCOVERED_MODEL_COUNT,
                "api_mode": "strict-function-calling",
            },
            "modelarts": {
                "configured": bool(
                    os.getenv("MODELARTS_API_KEY")
                    or os.getenv("HUAWEI_MODELARTS_API_KEY")
                ),
                "selected_model_count": len(MODELARTS_MODELS),
                "verified_accessible_count": len(
                    MODELARTS_VERIFIED_ACCESSIBLE_MODELS
                ),
                "catalog_model_count": MODELARTS_DISCOVERED_MODEL_COUNT,
                "api_mode": os.getenv(
                    "MODELARTS_API_MODE", "openai-completions"
                ),
            },
            "openai": {
                "configured": bool(os.getenv("OPENAI_API_KEY")),
                "selected_model_count": len([
                    model for model in self.available_models
                    if provider_for_model(model) == "openai"
                ]),
            },
            "bailian": {
                "configured": bool(
                    os.getenv("DASHSCOPE_API_KEY") or os.getenv("BAILIAN_API_KEY")
                ),
                "selected_model_count": len(BAILIAN_MODELS),
                "verified_accessible_count": len(BAILIAN_VERIFIED_ACCESSIBLE_MODELS),
                "catalog_model_count": BAILIAN_DISCOVERED_MODEL_COUNT,
                "api_key_id_configured": bool(os.getenv("BAILIAN_API_KEY_ID")),
            },
        }
        current_api_ready = bool(provider_status[current_provider]["configured"])
        return {
            "current_model": self.selected_model,
            "currentModel": self.selected_model,
            "current_model_name": api_model_name(self.selected_model),
            "currentModelName": api_model_name(self.selected_model),
            "current_provider": current_provider,
            "currentProvider": current_provider,
            "default_model": DEFAULT_GM_MODEL,
            "defaultModel": DEFAULT_GM_MODEL,
            "available_models": self.available_models,
            "availableModels": self.available_models,
            "model_options": build_model_options(self.available_models),
            "modelOptions": build_model_options(self.available_models),
            "provider_status": provider_status,
            "providerStatus": provider_status,
            "api_key_configured": current_api_ready,
            "apiKeyConfigured": current_api_ready,
            "task_formation_policy": self.task_formation_policy,
            "taskFormationPolicy": self.task_formation_policy,
        }

    def set_model(self, model: str) -> dict[str, Any]:
        normalized = str(model or "").strip()
        if not normalized:
            raise ValueError("model_required")
        if normalized not in self.available_models:
            raise ValueError("model_not_available")
        if not is_model_accessible(normalized):
            raise ValueError("model_access_denied")
        self.selected_model = normalized
        return self.get_model_config()


def _repair_authoritative_context_updates(
    result: IntentResult,
    message: ChatMessage,
    group_members: list[dict[str, Any]],
    candidates: list[dict[str, Any]],
    meta: dict[str, Any],
) -> None:
    """Repair an explicit acceptance clause that the model returned as context-only."""
    if not _author_has_decision_authority(message.author, group_members):
        return
    acceptance_phrases = _unique([
        match.strip(" ，；。")
        for match in re.findall(r"[^，；。]{0,16}验收[^，；。]{0,24}", message.text)
        if match.strip(" ，；。")
    ])
    if not acceptance_phrases:
        return

    event_link_ids = {event.link_id for event in result.task_events if event.link_id}
    unmatched_links = [
        link
        for link in result.context_links
        if link.link_type == "candidate"
        and link.link_id not in event_link_ids
        and any(item.get("id") == link.link_id and item.get("status") == "pending" for item in candidates)
    ]
    if len(unmatched_links) != 1:
        return

    link = unmatched_links[0]
    participants = _participants_named_by_acceptance(acceptance_phrases, group_members)
    mutations = [
        FieldMutation(
            field="acceptance_criteria",
            operation="add",
            semantic_key=f"acceptance.{_safe_semantic_slug(phrase)}",
            value_mode="additive",
            conflict_group=None,
            value=phrase,
            reason="权威消息明确补充验收要求",
            evidence_message_ids=[message.id],
        )
        for phrase in acceptance_phrases
    ]
    result.task_events.append(TaskEvent(
        event_type="update",
        operation="propose_update",
        affected_fields=["participants", "acceptance_criteria"] if participants else ["acceptance_criteria"],
        link_type="candidate",
        link_id=link.link_id,
        formation_signal="none",
        task_description=StructuredTaskDescription(
            title=link.task_title,
            participants=participants,
            acceptance_criteria=acceptance_phrases,
        ),
        field_mutations=mutations,
        evidence_message_ids=[message.id],
        reason_codes=[
            "existing_candidate_match",
            "authorized_decision",
            "explicit_constraint",
            "context_reference",
        ],
        reason_summary="从权威多子句决策中补全被遗漏的验收状态增量。",
        confidence=max(0.9, link.confidence),
    ))
    if result.gm_agent_decision.state_effect == "none":
        result.gm_agent_decision.state_effect = "update_intent_track"
    meta["coverage_repair"] = "authoritative_acceptance_context_promoted_to_event"


def _repair_implementation_change_links(
    result: IntentResult,
    message: ChatMessage,
    candidates: list[dict[str, Any]],
    meta: dict[str, Any],
) -> None:
    """Turn a model-split implementation change back into an update of its deliverable track."""
    if not re.search(r"(改为|改成|换成|调整为|切换到|不再.{0,16}改)", message.text):
        return
    pending_by_id = {
        str(item.get("id")): item
        for item in candidates
        if item.get("id") and item.get("status") == "pending"
    }
    repaired: list[str] = []
    for event in result.task_events:
        if event.link_type != "new_intent" or event.event_type not in {"create", "update"}:
            continue
        possible: list[tuple[Any, dict[str, Any], str]] = []
        for link in result.context_links:
            candidate = pending_by_id.get(link.link_id)
            if not candidate or link.relation not in {"references", "impacts"}:
                continue
            event_data = candidate.get("event") if isinstance(candidate.get("event"), dict) else {}
            description = (
                event_data.get("task_description")
                if isinstance(event_data.get("task_description"), dict)
                else event_data
            )
            canonical_title = str(description.get("title") or link.task_title or "").strip()
            comparison_text = " ".join([
                event.task_title,
                str(event.task_description.objective or ""),
                str(event.task_description.deliverable or ""),
            ])
            candidate_text = " ".join([
                canonical_title,
                str(description.get("objective") or ""),
                str(description.get("deliverable") or ""),
            ])
            if _shared_work_object(comparison_text, candidate_text):
                possible.append((link, candidate, canonical_title))
        if len(possible) != 1:
            continue

        link, _, canonical_title = possible[0]
        event.link_type = "candidate"
        event.link_id = link.link_id
        event.event_type = "update"
        event.formation_signal = "none"
        event.task_description.title = canonical_title or event.task_title
        event.affected_fields = [field for field in event.affected_fields if field != "title"]
        if "explicit_owner" not in event.reason_codes and "self_commitment" not in event.reason_codes:
            event.task_description.owner = None
            event.affected_fields = [field for field in event.affected_fields if field != "owner"]
        event.reason_codes = _unique([
            *[code for code in event.reason_codes if code != "explicit_task_formation"],
            "existing_candidate_match",
            "context_reference",
        ])
        repaired.append(link.link_id)

    if repaired:
        meta["link_repairs"] = _unique([
            *meta.get("link_repairs", []),
            *[f"implementation_change_to_candidate:{candidate_id}" for candidate_id in repaired],
        ])


def _shared_work_object(left: str, right: str) -> bool:
    work_objects = {
        "对账", "调研", "报告", "公告", "测试", "回归", "看板", "页面", "文档",
        "接口", "迁移", "上线", "发布", "审批", "邮件", "分析", "监控", "告警",
        "reconciliation", "research", "report", "notice", "test", "dashboard",
        "page", "document", "api", "migration", "release", "analysis", "alert",
    }
    left_value = str(left or "").lower()
    right_value = str(right or "").lower()
    return bool({item for item in work_objects if item in left_value and item in right_value})


def _normalize_task_event_semantics(
    result: IntentResult,
    message: ChatMessage,
    meta: dict[str, Any],
    group_members: list[dict[str, Any]],
) -> None:
    normalized: list[str] = []
    for event in result.task_events:
        if _event_cites_message(event, message.id):
            reason_codes = list(event.reason_codes)
            deadline = str(event.task_description.deadline or "").strip()
            if (
                deadline
                and "deadline" in event.affected_fields
                and _message_has_deadline_evidence(message.text)
                and "explicit_deadline" not in reason_codes
            ):
                reason_codes.append("explicit_deadline")
                normalized.append("explicit_deadline_from_current_message")

            deliverable_value = str(event.task_description.deliverable or "").strip()
            if (
                deliverable_value
                and "deliverable" in event.affected_fields
                and _message_supports_deliverable(deliverable_value, message.text)
                and "explicit_deliverable" not in reason_codes
            ):
                reason_codes.append("explicit_deliverable")
                normalized.append("explicit_deliverable_from_current_message")

            owner = str(event.task_description.owner or "").strip()
            canonical_owner = _canonical_member_name(owner, group_members)
            if canonical_owner and canonical_owner != owner:
                event.task_description.owner = canonical_owner
                owner = canonical_owner
                normalized.append("owner_canonicalized_from_group_members")
            if owner:
                event.task_description.participants = _unique([
                    *event.task_description.participants,
                    owner,
                ])
            if (
                owner
                and "owner" in event.affected_fields
                and _message_assigns_owner(message.text, owner, message.author)
                and "explicit_owner" not in reason_codes
            ):
                reason_codes.append("explicit_owner")
                normalized.append("explicit_owner_from_current_message")

            if (
                _author_has_decision_authority(message.author, group_members)
                and "authorized_decision" not in reason_codes
            ):
                reason_codes.append("authorized_decision")
                normalized.append("author_decision_authority_verified")
            event.reason_codes = _unique(reason_codes)

        deliverable = str(event.task_description.deliverable or "").strip()
        if deliverable and re.search(r"(停机|中断|维护窗口).{0,12}(小时|分钟|窗口)", deliverable):
            event.task_description.deliverable = None
            event.task_description.constraints = _unique([
                *event.task_description.constraints,
                deliverable,
            ])
            event.field_mutations.append(FieldMutation(
                field="constraints",
                operation="add",
                semantic_key=f"constraint.{_safe_semantic_slug(deliverable)}",
                value_mode="additive",
                conflict_group=None,
                value=deliverable,
                reason="停机或维护时长属于执行约束，不是交付物",
                evidence_message_ids=[message.id],
            ))
            event.affected_fields = [
                field for field in event.affected_fields if field != "deliverable"
            ]
            if "constraints" not in event.affected_fields:
                event.affected_fields.append("constraints")
            event.reason_codes = _unique([*event.reason_codes, "explicit_constraint"])
            normalized.append("downtime_deliverable_to_constraint")

    dependency_links = [link for link in result.context_links if link.relation == "depends_on"]
    if len(result.task_events) == 1:
        event = result.task_events[0]
        for link in dependency_links:
            if event.link_id == link.link_id or link.task_title in event.dependencies:
                continue
            event.task_description.dependencies = _unique([
                *event.task_description.dependencies,
                link.task_title,
            ])
            event.field_mutations.append(FieldMutation(
                field="dependencies",
                operation="add",
                semantic_key=f"dependency.{_safe_semantic_slug(link.task_title)}",
                value_mode="additive",
                conflict_group=None,
                value=link.task_title,
                reason="模型已明确识别上游 depends_on 关系",
                evidence_message_ids=[message.id],
            ))
            if "dependency" not in event.affected_fields:
                event.affected_fields.append("dependency")
            event.reason_codes = _unique([
                *event.reason_codes,
                "context_reference",
                "downstream_dependency_impact",
            ])
            normalized.append("context_dependency_materialized")

    if normalized:
        meta["semantic_normalizations"] = _unique([
            *meta.get("semantic_normalizations", []),
            *normalized,
        ])


def _event_cites_message(event: TaskEvent, message_id: str) -> bool:
    if message_id in event.evidence_message_ids:
        return True
    return any(message_id in mutation.evidence_message_ids for mutation in event.field_mutations)


def _message_has_deadline_evidence(text: str) -> bool:
    return bool(re.search(
        r"(今天|明天|今晚|明早|本周|这周|下周|截止|下班前|"
        r"\d{1,2}\s*[点时：:]\s*\d{0,2}|\d{4}[-/.]\d{1,2}[-/.]\d{1,2})",
        str(text or ""),
    ))


def _message_supports_deliverable(deliverable: str, text: str) -> bool:
    normalized_value = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", deliverable.lower())
    normalized_text = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", str(text or "").lower())
    if normalized_value and normalized_value in normalized_text:
        return True
    phrases = [
        item for item in re.split(r"[+＋、，；;和与/]", deliverable)
        if len(re.sub(r"\s+", "", item)) >= 2
    ]
    return bool(phrases and all(
        re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", phrase.lower()) in normalized_text
        for phrase in phrases
    ))


def _canonical_member_name(value: str, group_members: list[dict[str, Any]]) -> str:
    normalized = str(value or "").strip().lstrip("@").casefold()
    if not normalized:
        return ""
    exact = [
        str(member.get("name") or "").strip()
        for member in group_members
        if str(member.get("name") or "").strip().lstrip("@").casefold() == normalized
    ]
    if len(exact) == 1:
        return exact[0]
    suffix_matches = [
        str(member.get("name") or "").strip()
        for member in group_members
        if re.split(r"[-—_·:：]", str(member.get("name") or "").strip().casefold())[-1]
        == re.split(r"[-—_·:：]", normalized)[-1]
    ]
    return suffix_matches[0] if len(suffix_matches) == 1 else str(value or "").strip()


def _message_assigns_owner(text: str, owner: str, author: str) -> bool:
    aliases = _unique([
        str(owner or "").strip().lstrip("@"),
        re.split(r"[-—_·:：]", str(owner or "").strip().lstrip("@"))[-1],
    ])
    for alias in aliases:
        if not alias:
            continue
        escaped = re.escape(alias)
        if re.search(
            rf"(@?{escaped}.{{0,8}}(负责|完成|承接|执行|交付)|"
            rf"(由|请|让|安排|指定)\s*@?{escaped})",
            str(text or ""),
        ):
            return True
    return bool(
        _canonical_member_name(owner, [{"name": author}]) == str(author or "").strip()
        and re.search(r"(我来|我负责|我会完成|我来做|我承接)", str(text or ""))
    )


def _enforce_downstream_impact_action(
    result: IntentResult,
    message: ChatMessage,
    candidates: list[dict[str, Any]],
    meta: dict[str, Any],
) -> None:
    decision = result.gm_agent_decision
    if not any(event.event_type == "cancel" for event in result.task_events):
        return

    changed_ids = {event.link_id for event in result.task_events if event.link_id}
    candidate_by_id = {str(item.get("id")): item for item in candidates}
    cancelled_titles = _unique([
        event.task_title for event in result.task_events if event.event_type == "cancel"
    ])
    impacted_by_id: dict[str, str] = {}
    for link in result.context_links:
        if link.link_id in changed_ids:
            continue
        if "downstream_dependency_impact" not in link.reason_codes:
            continue
        candidate = candidate_by_id.get(link.link_id)
        if not candidate or candidate.get("status") != "pending":
            continue
        impacted_by_id[link.link_id] = link.task_title

    for candidate in candidates:
        candidate_id = str(candidate.get("id") or "")
        if not candidate_id or candidate_id in changed_ids or candidate.get("status") != "pending":
            continue
        event_data = candidate.get("event") if isinstance(candidate.get("event"), dict) else {}
        description = (
            event_data.get("task_description")
            if isinstance(event_data.get("task_description"), dict)
            else event_data
        )
        dependencies = description.get("dependencies") or []
        if not any(
            _dependency_refers_to_cancelled(str(dependency), cancelled_title)
            for dependency in dependencies
            for cancelled_title in cancelled_titles
        ):
            continue
        impacted_by_id[candidate_id] = str(
            description.get("title") or event_data.get("task_title") or "下游事项"
        )

    if not impacted_by_id:
        return

    impacted_titles = _unique(list(impacted_by_id.values()))
    cancelled_text = "、".join(cancelled_titles) or "上游任务"
    impacted_text = "、".join(impacted_titles)
    draft = (
        f"{cancelled_text}已取消，但{impacted_text}仍受到该变更影响。"
        f"请确认这些下游事项是否同步取消或调整，避免继续执行失效方案。"
    )
    reason = f"上游取消已经影响仍处于活跃状态的下游意图：{impacted_text}。"
    if decision.external_action != "none":
        if decision.external_action == "group_message":
            combined = f"{decision.reason or ''} {decision.message_draft or ''}"
            missing_titles = [title for title in impacted_titles if title not in combined]
            if missing_titles:
                impact_sentence = (
                    f"另外，{'、'.join(missing_titles)}依赖已取消的{cancelled_text}，"
                    "请确认是否同步取消或调整。"
                )
                decision.message_draft = "".join([
                    str(decision.message_draft or "").rstrip(),
                    " " if decision.message_draft else "",
                    impact_sentence,
                ])
                decision.reason = " ".join([
                    str(decision.reason or "").strip(),
                    reason,
                ]).strip()
                decision.reason_codes = _unique([
                    *decision.reason_codes,
                    "explicit_cancellation",
                    "downstream_dependency_impact",
                    "collaboration_value",
                ])
                result.should_gm_agent_speak = True
                meta["decision_override"] = "downstream_dependency_context_augmented"
        return

    _set_decision_action(decision, "risk_reminder")
    decision.target_scope = "group"
    decision.message_draft = draft
    decision.reason = reason
    decision.reason_codes = _unique([
        *decision.reason_codes,
        "explicit_cancellation",
        "downstream_dependency_impact",
        "collaboration_value",
    ])
    decision.confidence = max(decision.confidence, 0.92)
    result.collaboration_intents = [CollaborationIntent(
        intent_type="remind",
        target_scope="group",
        reason=reason,
        reason_codes=["downstream_dependency_impact", "collaboration_value"],
        urgency="high",
        confidence=0.92,
    )]
    result.should_gm_agent_speak = True
    meta["decision_override"] = "downstream_dependency_risk_reminder"


def _enforce_collaboration_action(
    result: IntentResult,
    message: ChatMessage,
    candidates: list[dict[str, Any]],
    meta: dict[str, Any],
) -> None:
    """Apply high-value collaboration policies that should not vary by provider wording."""
    decision = result.gm_agent_decision
    if decision.external_action != "none" or not result.task_events:
        return

    text = str(message.text or "").strip()
    candidate_by_id = {str(item.get("id") or ""): item for item in candidates}
    reopened_change = any(
        event.link_type == "task"
        or (
            event.link_type == "candidate"
            and event.link_id
            and (candidate := candidate_by_id.get(str(event.link_id)))
            and (
                candidate.get("status") == "merged"
                or candidate.get("target_task_id")
                or candidate.get("merged_task_id")
            )
        )
        for event in result.task_events
    )
    affected = {
        field
        for event in result.task_events
        for field in event.affected_fields
    }
    deadline_conflict = _detect_candidate_deadline_conflict(
        result,
        candidate_by_id,
    )
    competing_values = deadline_conflict or any(
        "competing_values" in event.reason_codes
        for event in result.task_events
    )
    if competing_values:
        if deadline_conflict:
            for event in result.task_events:
                if "deadline" in event.affected_fields:
                    event.reason_codes = _unique([*event.reason_codes, "competing_values"])
        title = next((event.task_title for event in result.task_events if event.task_title), "当前任务")
        _set_group_collaboration_action(
            result,
            action="ask_clarification",
            intent_type="ask_clarification",
            draft=f"{title}存在相互竞争的时间、范围或口径，请有决策权的负责人确认最终值后再继续。",
            reason="当前消息保留了互斥候选值，不能把讨论中的提议直接当作最终共识。",
            reason_codes=[
                "competing_values",
                "requires_human_confirmation",
                "collaboration_value",
            ],
            urgency="medium",
            confidence=0.92,
        )
        meta["decision_override"] = "competing_values_clarification"
        return

    pending_candidates = [
        item for item in candidates
        if item.get("status") == "pending"
    ]
    ambiguous_scope_change = bool(
        len(pending_candidates) >= 2
        and affected.intersection(
            {"scope", "deadline", "owner", "constraints", "acceptance_criteria", "dependency"}
        )
        and re.search(r"(再加|再补|也加|也补|加一个|补一个|这个.*(?:改|调整)|那个.*(?:改|调整))", text)
    )
    if ambiguous_scope_change:
        titles = _unique([
            str((item.get("event") or {}).get("task_description", {}).get("title") or "").strip()
            for item in pending_candidates
        ])
        explicitly_named = any(title and title in text for title in titles)
        if not explicitly_named:
            options = "、".join(titles[:3]) or "现有意图轨迹"
            _set_group_collaboration_action(
                result,
                action="ask_clarification",
                intent_type="ask_clarification",
                draft=f"“{text}”可能关联多个意图轨迹（{options}）。请明确要补充哪一项，避免更新错任务。",
                reason="当前补充使用模糊指代，且群聊中同时存在多条活跃意图轨迹。",
                reason_codes=[
                    "requires_human_confirmation",
                    "insufficient_evidence",
                    "collaboration_value",
                ],
                urgency="medium",
                confidence=0.9,
            )
            meta["decision_override"] = "ambiguous_multi_track_reference_clarification"
            return
    unresolved_scope = bool(
        affected.intersection({"scope", "constraints", "acceptance_criteria", "dependency"})
        and re.search(
            r"(口径.{0,12}(待|再|还要|需要|下午)?确认|待.{0,12}确认|"
            r"需要.{0,16}确认|确认后再|还没定|尚未确定|未确定|再锁)",
            text,
        )
    )
    if reopened_change and unresolved_scope:
        title = next((event.task_title for event in result.task_events if event.task_title), "当前任务")
        draft = f"{title}新增了尚未确认的范围或口径。请先明确口径，再更新正式任务，避免按旧结构继续执行。"
        _set_group_collaboration_action(
            result,
            action="ask_clarification",
            intent_type="ask_clarification",
            draft=draft,
            reason="已合入任务出现未决范围变更，需要在修改当前任务前澄清。",
            reason_codes=["requires_human_confirmation", "collaboration_value"],
            urgency="medium",
            confidence=0.9,
        )
        meta["decision_override"] = "reopened_task_change_clarification"
        return

    resolved_blocker = bool(re.search(
        r"(已批准|已经批准|审批通过|已开通|已经开通|已生效|已经生效|"
        r"已解除|已经解除|阻塞解除|白名单.{0,12}(通过|批准|生效)|可以连接|已恢复)",
        text,
    ))
    if resolved_blocker:
        return

    approval_pending = bool(re.search(
        r"(法务|审批|批准|安全审核|合规).{0,16}(过|确认|审批|批准)|"
        r"(先给|等待|待|需要).{0,12}(法务|审批|批准|安全审核|合规)",
        text,
    ))
    blocker = bool(re.search(
        r"(卡在|卡着|受阻|阻塞|白名单|未批准|没批|未开通|无法连接|不能连|"
        r"依赖未满足|等待审批|待审批|前置条件|blocked|blocker)",
        text,
        re.I,
    ))
    if not (approval_pending or blocker):
        return

    topic = "法务或审批依赖" if approval_pending else "安全组白名单或前置依赖"
    draft = f"当前任务仍有{topic}未闭环，可能阻塞后续执行。请确认责任人和解除时间，并在完成后同步状态。"
    _set_group_collaboration_action(
        result,
        action="risk_reminder",
        intent_type="remind",
        draft=draft,
        reason=f"当前消息引入了未闭环的{topic}。",
        reason_codes=["risk_or_blocker", "collaboration_value"],
        urgency="high",
        confidence=0.92,
    )
    meta["decision_override"] = (
        "approval_dependency_risk_reminder"
        if approval_pending
        else "blocking_dependency_risk_reminder"
    )


def _set_group_collaboration_action(
    result: IntentResult,
    *,
    action: str,
    intent_type: str,
    draft: str,
    reason: str,
    reason_codes: list[str],
    urgency: str,
    confidence: float,
) -> None:
    decision = result.gm_agent_decision
    _set_decision_action(decision, action)
    decision.target_scope = "group"
    decision.message_draft = draft
    decision.reason = reason
    decision.reason_codes = _unique([*decision.reason_codes, *reason_codes])
    decision.confidence = max(decision.confidence, confidence)
    result.collaboration_intents = [CollaborationIntent(
        intent_type=intent_type,
        target_scope="group",
        reason=reason,
        reason_codes=reason_codes,
        urgency=urgency,
        confidence=confidence,
    )]
    result.should_gm_agent_speak = True


def _detect_candidate_deadline_conflict(
    result: IntentResult,
    candidate_by_id: dict[str, dict[str, Any]],
) -> bool:
    for event in result.task_events:
        if (
            event.link_type != "candidate"
            or not event.link_id
            or "deadline" not in event.affected_fields
            or not event.deadline
        ):
            continue
        candidate = candidate_by_id.get(str(event.link_id))
        candidate_event = candidate.get("event") if isinstance(candidate, dict) else None
        description = (
            candidate_event.get("task_description")
            if isinstance(candidate_event, dict)
            else None
        )
        prior_deadline = str(
            (description or {}).get("deadline")
            or (candidate_event or {}).get("deadline")
            or ""
        ).strip()
        if not prior_deadline or _deadline_values_equivalent(prior_deadline, event.deadline):
            continue
        reason_codes = set(event.reason_codes)
        authoritative_final = bool(
            "authorized_decision" in reason_codes
            and "explicit_decision" in reason_codes
            and "proposal_only" not in reason_codes
        )
        if not authoritative_final:
            return True
    return False


def _deadline_values_equivalent(left: str, right: str) -> bool:
    left_norm = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", str(left or "").lower())
    right_norm = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", str(right or "").lower())
    if left_norm == right_norm or left_norm in right_norm or right_norm in left_norm:
        return True
    left_weekday = re.search(r"(?:周|星期)([一二三四五六日天])", left)
    right_weekday = re.search(r"(?:周|星期)([一二三四五六日天])", right)
    if left_weekday and right_weekday:
        return left_weekday.group(1) == right_weekday.group(1)
    return False


def _dependency_refers_to_cancelled(dependency: str, cancelled_title: str) -> bool:
    left = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", "", str(dependency or "")).lower()
    right = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", "", str(cancelled_title or "")).lower()
    if not left or not right:
        return False
    if left in right or right in left:
        return True
    stop_bigrams = {"任务", "计划", "确认", "完成", "相关", "系统", "数据"}
    left_bigrams = {left[index:index + 2] for index in range(max(0, len(left) - 1))}
    right_bigrams = {right[index:index + 2] for index in range(max(0, len(right) - 1))}
    if (left_bigrams & right_bigrams) - stop_bigrams:
        return True
    left_words = {item for item in re.findall(r"[a-z0-9]+", left) if len(item) >= 4}
    right_words = {item for item in re.findall(r"[a-z0-9]+", right) if len(item) >= 4}
    return bool(left_words & right_words)


def _author_has_decision_authority(author: str, group_members: list[dict[str, Any]]) -> bool:
    authority_roles = {
        "decision_maker", "incident_commander", "project_manager", "product_owner",
        "domain_owner", "technical_lead", "负责人", "项目经理", "产品负责人", "决策人",
    }
    for member in group_members:
        if str(member.get("name") or "").strip() != str(author or "").strip():
            continue
        role = str(member.get("role") or "").strip().lower()
        return bool(
            member.get("decision_authority") is True
            or member.get("decisionAuthority") is True
            or role in authority_roles
        )
    return False


def _participants_named_by_acceptance(
    phrases: list[str],
    group_members: list[dict[str, Any]],
) -> list[str]:
    prefixes = _unique([
        phrase.split("验收", 1)[0].strip("由 ，；。")
        for phrase in phrases
        if "验收" in phrase and phrase.split("验收", 1)[0].strip("由 ，；。")
    ])
    participants: list[str] = []
    for prefix in prefixes:
        for member in group_members:
            name = str(member.get("name") or "")
            role = str(member.get("role") or "")
            if prefix in name or (prefix == "财务" and "finance" in role.lower()):
                participants.append(name)
    return _unique(participants)


def _safe_semantic_slug(value: str) -> str:
    ascii_slug = re.sub(r"[^a-z0-9]+", ".", value.lower()).strip(".")
    if ascii_slug:
        return ascii_slug[:48]
    return uuid.uuid5(uuid.NAMESPACE_URL, value).hex[:16]


def _normalize_agent_task_action(
    result: IntentResult,
    prefilter: dict[str, Any],
    message: ChatMessage,
    meta: dict[str, Any],
    candidate_context: list[dict[str, Any]] | None = None,
    state_store: TaskStateStore | None = None,
    group_members: list[dict[str, Any]] | None = None,
) -> None:
    matched = set(prefilter.get("matched_signals") or prefilter.get("matchedSignals") or [])
    if _is_explicit_agent_execution_deferral(message.text):
        decision = result.gm_agent_decision
        _set_decision_action(decision, "silence")
        decision.target_scope = "agent_only"
        decision.message_draft = ""
        decision.reason = (
            "the current message explicitly defers Agent execution; preserve the task "
            "update but wait for a later authorized dispatch decision."
        )
        decision.reason_codes = _unique([
            *decision.reason_codes,
            "agent_execution_deferred",
            "requires_human_confirmation",
        ])
        result.should_gm_agent_speak = False
        meta["decision_override"] = "agent_execution_deferral_blocks_action"
        return
    dispatch_requested = _is_explicit_agent_dispatch(message.text)
    explicit_dispatch = dispatch_requested and _author_can_dispatch_agent(
        message.author,
        group_members or [],
    )

    if (
        result.gm_agent_decision.action == "create_agent_task"
        and not explicit_dispatch
    ):
        decision = result.gm_agent_decision
        target_agent = _apply_inferred_target_agent(result, message)
        projection = _agent_task_projection(
            result, message, target_agent, state_store, candidate_context
        )
        if not _projection_allows_agent_suggestion(projection):
            _demote_agent_action_for_projection(result, projection, meta)
            return
        _set_decision_action(decision, "suggest_agent_task")
        decision.target_scope = "group"
        if not decision.message_draft:
            decision.message_draft = _build_suggestion_draft(result, target_agent)
        decision.reason = (
            "the message does not contain an authorized imperative Agent dispatch; keep the "
            f"runnable task as a human-confirmed suggestion. {decision.reason}"
        ).strip()
        decision.reason_codes = _unique([*decision.reason_codes, "requires_human_confirmation"])
        result.should_gm_agent_speak = True
        meta["decision_override"] = "auto_create_demoted_to_suggest_agent_task"
        return

    if "agent_handoff" not in matched:
        if (
            result.gm_agent_decision.action == "suggest_agent_task"
            and _has_convergence_signal(message.text)
        ):
            target_agent = _apply_inferred_target_agent(result, message)
            projection = _agent_task_projection(
                result, message, target_agent, state_store, candidate_context
            )
            if _projection_allows_agent_suggestion(projection):
                decision = result.gm_agent_decision
                decision.target_scope = "group"
                decision.confidence = max(
                    decision.confidence,
                    max((event.confidence for event in result.task_events), default=0),
                    0.86,
                )
                decision.message_draft = decision.message_draft or _build_suggestion_draft(
                    result, target_agent
                )
                decision.reason_codes = _unique([
                    *decision.reason_codes,
                    "consensus_reached",
                    "agent_task_runnable",
                    "collaboration_value",
                ])
                result.should_gm_agent_speak = True
                meta["decision_override"] = "converged_agent_suggestion_normalized"
            return
        if _should_promote_converged_task_to_suggestion(
            result,
            message,
            state_store=state_store,
            candidate_context=candidate_context,
        ):
            target_agent = _apply_inferred_target_agent(result, message)
            decision = result.gm_agent_decision
            prior_action = decision.action
            _set_decision_action(decision, "suggest_agent_task")
            decision.target_scope = "group"
            decision.confidence = max(
                decision.confidence,
                max((event.confidence for event in result.task_events), default=0),
                0.86,
            )
            decision.message_draft = decision.message_draft or _build_suggestion_draft(result, target_agent)
            decision.reason = (
                "convergence signal plus runnable task fields detected; promoted "
                f"from {prior_action} to suggest_agent_task for human confirmation."
            )
            decision.reason_codes = _unique([
                *decision.reason_codes,
                "consensus_reached",
                "agent_task_runnable",
                "collaboration_value",
            ])
            result.should_gm_agent_speak = True
            meta["decision_override"] = "converged_task_promoted_to_suggest_agent_task"
        return

    if not explicit_dispatch:
        if result.gm_agent_decision.action in {"suggest_agent_task", "ask_clarification"}:
            if result.gm_agent_decision.action == "suggest_agent_task":
                target_agent = _apply_inferred_target_agent(result, message)
                projection = _agent_task_projection(
                    result, message, target_agent, state_store, candidate_context
                )
                if not _projection_allows_agent_suggestion(projection):
                    _demote_agent_action_for_projection(result, projection, meta)
                    return
                result.should_gm_agent_speak = True
            return
        if not result.task_events:
            return
        confidence = max((event.confidence for event in result.task_events), default=0)
        target_agent = _infer_target_agent(result, message)
        _apply_inferred_target_agent(result, message)
        projection = _agent_task_projection(
            result, message, target_agent, state_store, candidate_context
        )
        if (
            confidence < 0.7
            or not target_agent
            or not _projection_allows_agent_suggestion(projection)
        ):
            return
        decision = result.gm_agent_decision
        prior_action = decision.action
        _set_decision_action(decision, "suggest_agent_task")
        decision.target_scope = "group"
        _apply_inferred_target_agent(result, message)
        decision.message_draft = decision.message_draft or _build_suggestion_draft(result, target_agent)
        decision.confidence = max(decision.confidence, confidence, 0.85)
        decision.reason = (
            "the message expresses Agent readiness rather than an imperative dispatch; "
            f"promoted from {prior_action} to a human-confirmed suggestion."
        )
        decision.reason_codes = _unique([
            *decision.reason_codes,
            "agent_handoff_requested",
            "agent_task_runnable",
            "requires_human_confirmation",
        ])
        result.should_gm_agent_speak = True
        meta["decision_override"] = "agent_readiness_promoted_to_suggest_agent_task"
        return

    if result.gm_agent_decision.action in {"create_agent_task", "ask_clarification"}:
        if result.gm_agent_decision.action == "create_agent_task":
            target_agent = _apply_inferred_target_agent(result, message)
            projection = _agent_task_projection(
                result, message, target_agent, state_store, candidate_context
            )
            if not _projection_allows_agent_suggestion(projection):
                _demote_agent_action_for_projection(result, projection, meta)
        return

    if not result.task_events:
        return

    confidence = max((event.confidence for event in result.task_events), default=0)
    if confidence < 0.7:
        return

    decision = result.gm_agent_decision
    target_agent = _apply_inferred_target_agent(result, message)
    projection = _agent_task_projection(
        result, message, target_agent, state_store, candidate_context
    )
    if not _projection_allows_agent_suggestion(projection):
        _demote_agent_action_for_projection(result, projection, meta)
        return
    _set_decision_action(decision, "create_agent_task")
    decision.target_scope = "agent_only"
    if not decision.message_draft:
        decision.message_draft = _build_suggestion_draft(result, target_agent)
    decision.confidence = max(decision.confidence, confidence, 0.85)
    decision.reason = (
        "prefilter detected an explicit Agent handoff, and the skill extracted "
        f"a runnable task event; promoted from model action to create_agent_task. {decision.reason}"
    ).strip()
    decision.reason_codes = _unique([
        *decision.reason_codes,
        "agent_handoff_requested",
        "agent_task_runnable",
    ])
    result.should_gm_agent_speak = False
    meta["decision_override"] = "agent_handoff_promoted_to_create_agent_task"


def _agent_task_projection(
    result: IntentResult,
    message: ChatMessage,
    target_agent: str | None,
    state_store: TaskStateStore | None,
    candidate_context: list[dict[str, Any]] | None,
) -> dict[str, Any]:
    if state_store and result.task_events:
        return state_store.preview_event_projection(message, result.task_events[0])
    readiness = _result_readiness_score(
        result,
        message,
        target_agent,
        candidate_context=candidate_context,
    )
    return {
        "readiness_score": readiness["score"],
        "spec_readiness_score": readiness["score"],
        "missing_fields": readiness["missing_fields"],
        "has_unresolved_conflicts": False,
        "conflicts": [],
        "status": "active",
        "suggestion_ready": readiness["is_runnable"],
    }


def _projection_allows_agent_suggestion(projection: dict[str, Any]) -> bool:
    return bool(
        projection.get("suggestion_ready")
        and not projection.get("has_unresolved_conflicts")
        and projection.get("status") not in {"cancelled", "ignored"}
    )


def _demote_agent_action_for_projection(
    result: IntentResult,
    projection: dict[str, Any],
    meta: dict[str, Any],
) -> None:
    decision = result.gm_agent_decision
    conflicts = projection.get("conflicts") or []
    missing = projection.get("missing_fields") or []
    if conflicts:
        slots = _unique([
            str(item.get("conflict_group") or item.get("semantic_key") or item.get("field") or "")
            for item in conflicts
        ])
        detail = "、".join(slots) or "关键字段"
        draft = f"任务仍存在未解决的互斥信息（{detail}），请先确认当前有效值，再决定是否交给 Agent 执行。"
        reason_codes = ["competing_values", "requires_human_confirmation"]
    else:
        detail = "、".join(str(item) for item in missing) or "关键任务信息"
        draft = f"任务信息尚未达到可建议执行的条件，仍需补充或确认：{detail}。"
        reason_codes = ["missing_required_fields", "requires_human_confirmation"]
    _set_decision_action(decision, "ask_clarification")
    decision.target_scope = "group"
    decision.message_draft = draft
    decision.reason = draft
    decision.reason_codes = _unique([*decision.reason_codes, *reason_codes])
    decision.confidence = max(decision.confidence, 0.9)
    result.collaboration_intents = [CollaborationIntent(
        intent_type="ask_clarification",
        target_scope="group",
        reason=draft,
        reason_codes=reason_codes,
        urgency="high" if conflicts else "medium",
        confidence=0.9,
    )]
    result.should_gm_agent_speak = True
    meta["decision_override"] = "agent_action_blocked_by_track_projection"


def _is_explicit_agent_dispatch(text: str) -> bool:
    normalized = str(text or "").strip()
    if not normalized:
        return False
    strong_imperative = re.search(
        r"(立即|马上|现在就|直接开始|直接执行|请立即|请马上|务必).{0,20}"
        r"(Agent|agent|智能体|机器人|助手)|"
        r"(Agent|agent|智能体|机器人|助手).{0,20}(立即|马上|现在就|直接开始|直接执行)",
        normalized,
        re.I,
    )
    if strong_imperative:
        return True
    permissive = re.search(
        r"(可以|可由|能够|能由|适合|条件满足|数据齐了|信息齐了|准备好|之后|以后|再)"
        r".{0,24}(Agent|agent|智能体|机器人|助手)",
        normalized,
        re.I,
    )
    if permissive:
        return False
    return bool(re.search(
        r"(请|麻烦|交给|让|派给|派|安排|分配|指派).{0,20}"
        r"(?:[\u4e00-\u9fffA-Za-z0-9_-]{0,16}\s*)?(Agent|agent|智能体|机器人|助手)"
        r"(?:.{0,16}(执行|跑|处理|生成|完成|产出|开始))?|"
        r"(Agent|agent|智能体|机器人|助手).{0,16}(请|现在|开始)?(执行|跑|处理|生成|完成|产出)",
        normalized,
        re.I,
    ))


def _is_explicit_agent_execution_deferral(text: str) -> bool:
    normalized = str(text or "").strip()
    if not normalized:
        return False
    agent = r"(?:Agent|agent|智能体|机器人|助手)"
    patterns = (
        rf"{agent}.{{0,20}}(?:是否|要不要|需不需要)?.{{0,12}}(?:稍后|后续|另行|待).{{0,12}}(?:确认|决定|授权)",
        rf"(?:先不|暂不|不要|尚未授权|未授权).{{0,20}}{agent}",
        rf"{agent}.{{0,20}}(?:先不|暂不|不要|尚未授权|未授权|停止|取消)",
        rf"(?:确认|授权|审批)(?:后|通过后)再.{{0,20}}{agent}",
    )
    return any(re.search(pattern, normalized, re.I) for pattern in patterns)


def _author_can_dispatch_agent(author: str, group_members: list[dict[str, Any]]) -> bool:
    """Require known group members to have decision authority; preserve legacy behavior without metadata."""
    if not group_members:
        return True
    member = next(
        (
            item for item in group_members
            if str(item.get("name") or "").strip() == str(author or "").strip()
        ),
        None,
    )
    if member is None:
        return False
    return _author_has_decision_authority(author, group_members)


def _set_decision_action(decision: Any, action: str) -> None:
    decision.action = action
    decision.external_action, decision.internal_policy = split_gm_action(action)


def _load_task_formation_policy() -> str:
    value = os.getenv("GM_AGENT_TASK_FORMATION_POLICY", "assisted").strip().lower()
    if value not in {"manual", "assisted", "auto_authorized"}:
        return "assisted"
    return value


def _load_available_models() -> list[str]:
    raw = os.getenv("GM_AGENT_AVAILABLE_MODELS", "")
    configured = [item.strip() for item in raw.split(",") if item.strip()]
    return default_available_models(configured or None)


def _initial_model(available_models: list[str]) -> str:
    selected = os.getenv("GM_AGENT_MODEL", DEFAULT_GM_MODEL).strip() or DEFAULT_GM_MODEL
    if selected not in available_models:
        available_models.insert(0, selected)
    return selected


def _should_promote_converged_task_to_suggestion(
    result: IntentResult,
    message: ChatMessage,
    *,
    state_store: TaskStateStore | None = None,
    candidate_context: list[dict[str, Any]] | None = None,
) -> bool:
    if result.gm_agent_decision.action in {"create_agent_task", "suggest_agent_task"}:
        return False
    if not result.task_events or not _has_convergence_signal(message.text):
        return False

    confidence = max((event.confidence for event in result.task_events), default=0)
    if confidence < 0.78:
        return False

    target_agent = _infer_target_agent(result, message)
    if not target_agent:
        return False

    _apply_inferred_target_agent(result, message)
    projection = _agent_task_projection(
        result,
        message,
        target_agent,
        state_store,
        candidate_context,
    )
    return _projection_allows_agent_suggestion(projection)


def _apply_inferred_target_agent(result: IntentResult, message: ChatMessage) -> str | None:
    target_agent = _infer_target_agent(result, message)
    if not target_agent:
        return None

    for event in result.task_events:
        if event.owner and not event.owner.endswith("Agent"):
            event.task_description.participants = _unique([*event.participants, event.owner])
        event.task_description.owner = target_agent
        if "owner" not in event.affected_fields:
            event.affected_fields.append("owner")
        event.reason_codes = _unique([*event.reason_codes, "agent_task_runnable"])
    return target_agent


def _result_readiness_score(
    result: IntentResult,
    message: ChatMessage,
    target_agent: str | None,
    *,
    candidate_context: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    title = result.task_events[0].task_title if result.task_events else "未命名任务"
    constraints: list[str] = []
    scope: list[str] = []
    acceptance_criteria: list[str] = []
    dependencies: list[str] = []
    risks: list[str] = []
    evidence: list[str] = []
    deadline = None
    effective_events = [
        _event_with_candidate_context(event, candidate_context or [])
        for event in result.task_events
    ]
    for event in effective_events:
        deadline = deadline or event.deadline
        constraints.extend(event.constraints)
        scope.extend(event.task_description.scope)
        acceptance_criteria.extend(event.task_description.acceptance_criteria)
        dependencies.extend(event.dependencies)
        risks.extend(event.risks)
        evidence.extend(event.evidence_message_ids)
    if not deadline and re.search(r"(今天|明天|今晚|明早|本周|这周|下周|截止|\d{1,2}[:：]\d{2})", _combined_task_text(result, message)):
        deadline = "见群聊时间约定"
    return _score_task_readiness(
        {
            "title": title,
            "owner": target_agent,
            "deadline": deadline,
            "constraints": _unique(constraints),
            "scope": _unique(scope),
            "acceptance_criteria": _unique(acceptance_criteria),
            "dependencies": _unique(dependencies),
            "risks": _unique(risks),
            "evidence_message_ids": _unique(evidence or [message.id]),
            "status": "active",
        }
    )


def _event_with_candidate_context(
    event: Any,
    candidates: list[dict[str, Any]],
) -> Any:
    if event.link_type != "candidate" or not event.link_id:
        return event
    candidate = next(
        (item for item in candidates if item.get("id") == event.link_id),
        None,
    )
    if not candidate or not isinstance(candidate.get("event"), dict):
        return event
    return type(event).model_validate(_merge_candidate_event(candidate["event"], event))


def _infer_target_agent(result: IntentResult, message: ChatMessage) -> str | None:
    text = _combined_task_text(result, message)
    explicit = re.search(r"\b([A-Za-z][A-Za-z0-9_-]*Agent)\b", text)
    if explicit:
        return explicit.group(1)
    if re.search(r"(竞品|价格|价盘|公开来源|引用链接|调研|官网|帮助中心|新闻稿)", text, re.I):
        return "ResearchAgent"
    if re.search(r"(用例|测试|冒烟|回归|P0|P1|QA)", text, re.I):
        return "TestCaseAgent"
    if re.search(r"(核对|对账|SQL|流水|订单|异常|read replica|只读|汇总|脱敏)", text, re.I):
        return "DataOpsAgent"
    if re.search(r"(邮件|草稿|发布说明|公告|客户|标题|文案|changelog)", text, re.I):
        return "WritingAgent"
    if re.search(r"(纪要|总结|行动项|决策|recap)", text, re.I):
        return "SummaryAgent"
    return None


def _combined_task_text(result: IntentResult, message: ChatMessage) -> str:
    parts = [message.text, result.gm_agent_decision.message_draft or "", result.gm_agent_decision.reason or ""]
    for event in result.task_events:
        parts.extend([
            event.task_title or "",
            event.owner or "",
            event.deadline or "",
            " ".join(event.participants),
            event.task_description.objective or "",
            event.task_description.deliverable or "",
            " ".join(event.task_description.scope),
            " ".join(event.task_description.inputs),
            " ".join(event.task_description.execution_steps),
            " ".join(event.task_description.acceptance_criteria),
            " ".join(event.constraints),
            " ".join(event.dependencies),
            " ".join(event.risks),
        ])
    return "\n".join(part for part in parts if part)


def _has_convergence_signal(text: str) -> bool:
    return bool(re.search(
        r"(那就这样定|这样定|按这个口径|规则齐了|信息齐了|信息够了|就按这个|"
        r"口径定了|口径齐了|口径已齐|口径就按这些|范围齐了|条件齐了|"
        r"范围和交付都定了|信息够用了|可以执行了|可以开始了)",
        text,
    ))


def _build_suggestion_draft(result: IntentResult, target_agent: str | None) -> str:
    event = result.task_events[0] if result.task_events else None
    title = event.task_title if event else "未命名任务"
    deadline = event.deadline if event else None
    constraints = "；".join(event.constraints[:5]) if event and event.constraints else "见群聊上下文"
    objective = event.task_description.objective if event else None
    deliverable = event.task_description.deliverable if event else None
    scope = "；".join(event.task_description.scope[:4]) if event and event.task_description.scope else "见任务描述"
    acceptance = "；".join(event.task_description.acceptance_criteria[:4]) if event and event.task_description.acceptance_criteria else "待人类确认"
    dependencies = "；".join(event.dependencies[:4]) if event and event.dependencies else "无明确阻塞依赖"
    risks = "；".join(event.risks[:4]) if event and event.risks else "暂无明确风险"
    evidence = "，".join(event.evidence_message_ids) if event and event.evidence_message_ids else "见最近上下文"
    return (
        f"当前任务信息已基本完整，建议交给 {target_agent or 'GeneralTaskAgent'} 执行。请确认是否执行：\n"
        f"- 任务：{title}\n"
        f"- 目标：{objective or title}\n"
        f"- 交付物：{deliverable or title}\n"
        f"- 执行者：{target_agent or 'GeneralTaskAgent'}\n"
        f"- 截止：{deadline or '见群聊约定'}\n"
        f"- 范围：{scope}\n"
        f"- 要求：{constraints}\n"
        f"- 验收：{acceptance}\n"
        f"- 依赖：{dependencies}\n"
        f"- 风险：{risks}\n"
        f"- 证据：{evidence}"
    )


def _unique(values: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        normalized = str(value).strip()
        if normalized and normalized not in seen:
            result.append(normalized)
            seen.add(normalized)
    return result


def _normalize_message(raw_message: ChatMessageIn | dict[str, Any]) -> ChatMessage:
    if isinstance(raw_message, ChatMessageIn):
        parsed = raw_message
    else:
        parsed = ChatMessageIn.model_validate(raw_message)

    now = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    return ChatMessage(
        id=parsed.id or f"m_{uuid.uuid4().hex[:10]}",
        groupId=parsed.group_id or "default",
        author=parsed.author or "anonymous",
        text=parsed.text or "",
        timestamp=parsed.timestamp or now,
    )
