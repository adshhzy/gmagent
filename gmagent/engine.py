from __future__ import annotations

import os
import re
import uuid
from datetime import UTC, datetime
from typing import Any

from .execution_intent import (
    is_natural_task_execution_commitment as _is_natural_task_execution_commitment,
    message_defines_execution_topology as _message_defines_execution_topology,
)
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
from .pre_filter import has_explicit_agent_handoff, prefilter_message
from .schema import (
    ChatMessage,
    ChatMessageIn,
    CollaborationIntent,
    FieldMutation,
    IntentResult,
    StructuredTaskDescription,
    TaskEvent,
    UserExecutionPlan,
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

    def confirm_agent_task(
        self,
        agent_task_id: str,
        *,
        actor: str = "human",
        reason: str | None = None,
    ) -> dict[str, Any]:
        result = self.store.confirm_agent_task(
            agent_task_id,
            actor=actor,
            reason=reason,
        )
        return {
            **result,
            "snapshot": self.snapshot(),
        }

    async def ingest_message(
        self,
        raw_message: ChatMessageIn | dict[str, Any],
        *,
        force_mock: bool = False,
        external_context: dict[str, Any] | None = None,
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
        recent_messages = _merge_external_recent_messages(
            external_context,
            recent_messages,
            message,
            recent_limit,
        )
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
            task_state_summary=self.store.build_state_summary(query_text=message.text),
            unresolved_candidates=self.store.get_unresolved_candidates(
                5,
                include_recent_ignored=True,
                query_text=message.text,
            ),
            prefilter_result=prefilter.to_dict(),
            group_members=self.group_members,
            external_context=external_context,
        )

        result, meta = await run_intent_skill(
            payload,
            force_mock=force_mock,
            model=self.selected_model,
        )
        model_decision = result.gm_agent_decision
        meta["prefilter_matched_signals"] = list(prefilter.matched_signals)
        meta["model_action"] = model_decision.action
        meta["model_external_action"] = model_decision.external_action
        meta["model_internal_policy"] = model_decision.internal_policy
        meta["model_should_speak"] = result.should_gm_agent_speak
        _repair_implementation_change_links(
            result,
            message,
            self.store.candidates,
            meta,
        )
        _strip_repeated_event_content(result, self.store, meta)
        _reconcile_execution_plan_delta(
            result,
            message,
            self.store,
            self.group_members,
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
        _enforce_group_safety_action(result, message, meta)
        _normalize_result_consistency(result, message, meta)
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
    if not _author_has_decision_authority(message.author, group_members, message.author_id):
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


def _strip_repeated_event_content(
    result: IntentResult,
    state_store: TaskStateStore,
    meta: dict[str, Any],
) -> None:
    """Turn provider-authored full cards back into true per-message deltas."""
    normalized: list[str] = []
    kept_events: list[TaskEvent] = []
    candidate_by_id = {
        str(item.get("id") or ""): item
        for item in state_store.candidates
        if isinstance(item, dict)
    }
    for event in result.task_events:
        current: dict[str, Any] | None = None
        if event.link_type == "task" and event.link_id:
            current = state_store.tasks.get(str(event.link_id))
        elif event.link_type == "candidate" and event.link_id:
            candidate = candidate_by_id.get(str(event.link_id))
            if candidate:
                raw_event = candidate.get("event") if isinstance(candidate.get("event"), dict) else {}
                current = raw_event.get("task_description") or raw_event
        if not isinstance(current, dict):
            kept_events.append(event)
            continue

        description = event.task_description
        scalar_fields = ("title", "objective", "deliverable", "owner", "deadline")
        for field_name in scalar_fields:
            incoming = getattr(description, field_name)
            existing = current.get(field_name)
            if not _same_prompt_value(incoming, existing):
                continue
            if field_name != "title":
                setattr(description, field_name, None)
            event.affected_fields = [
                field for field in event.affected_fields if field != field_name
            ]
            normalized.append(f"repeated_{field_name}_removed")

        if (
            "priority" in event.affected_fields
            and _same_prompt_value(description.priority, current.get("priority", "normal"))
        ):
            event.affected_fields = [
                field for field in event.affected_fields if field != "priority"
            ]
            normalized.append("repeated_priority_removed")

        incoming_plan = description.user_execution_plan
        current_plan = current.get("user_execution_plan")
        if (
            incoming_plan is not None
            and isinstance(current_plan, dict)
            and incoming_plan.model_dump() == current_plan
        ):
            description.user_execution_plan = None
            event.affected_fields = [
                field for field in event.affected_fields if field != "execution_plan"
            ]
            normalized.append("repeated_execution_plan_removed")

        current_participants = {
            _normalize_prompt_value(item)
            for item in current.get("participants", [])
            if item not in (None, "")
        }
        new_participants = [
            item
            for item in description.participants
            if _normalize_prompt_value(item) not in current_participants
        ]
        if new_participants != description.participants:
            description.participants = new_participants
            normalized.append("repeated_participants_removed")
        if not description.participants:
            event.affected_fields = [
                field for field in event.affected_fields if field != "participants"
            ]

        list_fields = (
            "scope", "inputs", "execution_steps", "acceptance_criteria",
            "constraints", "dependencies", "risks",
        )
        current_values_by_field = {
            field_name: {
                _normalize_prompt_value(item)
                for item in current.get(field_name, [])
                if item not in (None, "")
            }
            for field_name in list_fields
        }
        for field_name in list_fields:
            incoming_values = list(getattr(description, field_name))
            new_values = [
                item
                for item in incoming_values
                if _normalize_prompt_value(item) not in current_values_by_field[field_name]
            ]
            if new_values != incoming_values:
                setattr(description, field_name, new_values)
                normalized.append(f"repeated_{field_name}_removed")

        kept_mutations: list[FieldMutation] = []
        for mutation in event.field_mutations:
            current_values = current_values_by_field.get(mutation.field, set())
            if (
                mutation.value
                and mutation.operation in {"add", "set", "supersede"}
                and _normalize_prompt_value(mutation.value) in current_values
                and not mutation.target_fact_ids
            ):
                normalized.append(f"repeated_{mutation.field}_mutation_removed")
                continue
            kept_mutations.append(mutation)
        event.field_mutations = kept_mutations

        mutation_affected = {
            "dependencies" if mutation.field == "dependencies" else
            "risks" if mutation.field == "risks" else mutation.field
            for mutation in event.field_mutations
        }
        field_map = {"dependencies": "dependency", "risks": "risk"}
        for field_name in list_fields:
            affected_name = field_map.get(field_name, field_name)
            if getattr(description, field_name) or field_name in mutation_affected:
                continue
            event.affected_fields = [
                field for field in event.affected_fields if field != affected_name
            ]

        if (
            not event.affected_fields
            and event.formation_signal == "none"
            and event.event_type in {
                "create", "update", "assign", "deadline_change", "priority_change", "decision",
            }
        ):
            normalized.append("empty_repeated_event_removed")
            continue
        kept_events.append(event)

    result.task_events = kept_events
    if normalized:
        meta["semantic_normalizations"] = _unique([
            *meta.get("semantic_normalizations", []),
            *normalized,
        ])


def _normalize_prompt_value(value: Any) -> str:
    return re.sub(r"\s+", "", str(value or "")).casefold()


def _same_prompt_value(left: Any, right: Any) -> bool:
    return bool(left not in (None, "") and _normalize_prompt_value(left) == _normalize_prompt_value(right))


def _reconcile_execution_plan_delta(
    result: IntentResult,
    message: ChatMessage,
    state_store: TaskStateStore,
    group_members: list[dict[str, Any]],
    meta: dict[str, Any],
) -> None:
    """Fill an omitted atomic plan when the current message adds explicit Agent steps."""
    normalizations: list[str] = []
    for event in result.task_events:
        description = event.task_description
        base_plan = _linked_user_execution_plan(event, state_store)
        if _is_system_planning_delegation(message.text):
            if description.user_execution_plan is not None:
                description.user_execution_plan = None
                event.affected_fields = [
                    field
                    for field in event.affected_fields
                    if field != "execution_plan"
                ]
                event.reason_codes = [
                    code
                    for code in event.reason_codes
                    if code != "explicit_execution_plan"
                ]
                normalizations.append(
                    "invented_user_execution_plan_removed_for_system_planning"
                )
            if (
                description.owner
                and _is_group_agent_reference(
                    description.owner,
                    group_members,
                )
                and not _message_assigns_owner(
                    message.text,
                    description.owner,
                    message.author,
                )
            ):
                description.owner = None
                event.affected_fields = [
                    field for field in event.affected_fields if field != "owner"
                ]
                event.reason_codes = [
                    code for code in event.reason_codes if code != "explicit_owner"
                ]
                normalizations.append(
                    "inferred_agent_owner_removed_for_system_planning"
                )
            event.reason_codes = _unique([
                *event.reason_codes,
                "system_planning_requested",
            ])
            continue
        if description.user_execution_plan is not None:
            restored = _restore_omitted_base_plan_nodes(
                description.user_execution_plan,
                base_plan,
                message.text,
                group_members,
            )
            if restored:
                normalizations.append(
                    "omitted_base_execution_plan_nodes_restored:"
                    + ",".join(restored)
                )
            removed = _remove_unsupported_cross_branch_dependencies(
                description.user_execution_plan,
                base_plan,
                message.text,
                group_members,
            )
            if removed:
                normalizations.append(
                    "unsupported_cross_branch_dependencies_removed:"
                    + ",".join(removed)
                )
            continue
        if (
            "execution_steps" not in event.affected_fields
            or not description.execution_steps
        ):
            continue

        referenced_agents = _referenced_agents_in_order(
            "\n".join(description.execution_steps),
            group_members,
        )
        if not referenced_agents:
            continue
        if base_plan is None and len(referenced_agents) < 2:
            continue

        plan_data = (
            UserExecutionPlan.model_validate(base_plan).model_dump()
            if isinstance(base_plan, dict)
            else {
                "origin": "user",
                "mode": "user_defined",
                "preserve_topology": True,
                "subtasks": [],
            }
        )
        subtasks = list(plan_data.get("subtasks") or [])
        known_ids = {
            str(item.get("id") or "")
            for item in subtasks
            if isinstance(item, dict)
        }
        node_by_agent = {
            str(item.get("assigned_agent") or "").strip(): str(item.get("id") or "")
            for item in subtasks
            if isinstance(item, dict) and item.get("assigned_agent")
        }
        previous_node_id: str | None = None
        added = 0
        for member, step_text in referenced_agents:
            agent_id = str(member.get("id") or "").strip()
            existing_node_id = node_by_agent.get(agent_id)
            if existing_node_id:
                previous_node_id = existing_node_id
                continue

            node_id = _new_execution_plan_node_id(agent_id, known_ids)
            label = _agent_execution_step_label(step_text, member)
            capabilities = _member_capability_ids(member)
            subtasks.append({
                "id": node_id,
                "label": label,
                "objective": label,
                "deliverable": f"{label}结果",
                "assigned_agent": agent_id,
                "assignment_source": "explicit_user",
                "assignment_policy": "hard",
                "assignment_evidence_message_ids": [message.id],
                "deps": [previous_node_id] if previous_node_id else [],
                "acceptance_criteria": [],
                "required_capabilities": capabilities,
            })
            known_ids.add(node_id)
            node_by_agent[agent_id] = node_id
            previous_node_id = node_id
            added += 1

        if not added:
            continue
        plan_data["subtasks"] = subtasks
        if any(
            str(item.get("assignment_policy") or "") != "hard"
            for item in subtasks
            if isinstance(item, dict)
        ):
            plan_data["mode"] = "user_guided"
        description.user_execution_plan = UserExecutionPlan.model_validate(plan_data)
        event.affected_fields = _unique([
            *event.affected_fields,
            "execution_plan",
        ])
        event.reason_codes = _unique([
            *event.reason_codes,
            "explicit_execution_plan",
        ])
        normalizations.append(
            f"execution_plan_augmented_from_explicit_agent_steps:{added}"
        )

    if normalizations:
        meta["semantic_normalizations"] = _unique([
            *meta.get("semantic_normalizations", []),
            *normalizations,
        ])


def _restore_omitted_base_plan_nodes(
    plan: UserExecutionPlan,
    base_plan: dict[str, Any] | None,
    message_text: str,
    group_members: list[dict[str, Any]],
) -> list[str]:
    if not isinstance(base_plan, dict):
        return []
    base_subtasks = [
        item
        for item in base_plan.get("subtasks") or []
        if isinstance(item, dict) and item.get("id")
    ]
    incoming_ids = {item.id for item in plan.subtasks}
    restored = [
        item for item in base_subtasks
        if str(item.get("id") or "") not in incoming_ids
        and not _message_explicitly_removes_plan_node(
            message_text,
            item,
            group_members,
        )
    ]
    if not restored:
        return []
    merged_data = plan.model_dump()
    merged_data["subtasks"] = [
        *restored,
        *merged_data.get("subtasks", []),
    ]
    if any(
        str(item.get("assignment_policy") or "") != "hard"
        for item in merged_data["subtasks"]
        if isinstance(item, dict)
    ):
        merged_data["mode"] = "user_guided"
    merged = UserExecutionPlan.model_validate(merged_data)
    plan.mode = merged.mode
    plan.preserve_topology = merged.preserve_topology
    plan.subtasks = merged.subtasks
    return [str(item.get("id") or "") for item in restored]


def _message_explicitly_removes_plan_node(
    message_text: str,
    subtask: dict[str, Any],
    group_members: list[dict[str, Any]],
) -> bool:
    normalized = str(message_text or "").casefold()
    if not re.search(r"(取消|删除|去掉|移除|不再|停止|放弃)", normalized):
        return False
    references = _unique([
        str(subtask.get("label") or ""),
        str(subtask.get("objective") or ""),
        str(subtask.get("assigned_agent") or ""),
    ])
    assigned_agent = str(subtask.get("assigned_agent") or "").strip()
    for member in group_members:
        if not isinstance(member, dict):
            continue
        aliases = {
            str(member.get("id") or "").strip(),
            str(member.get("name") or member.get("displayName") or "").strip(),
        }
        if assigned_agent in aliases:
            references.extend(aliases)
    return any(
        reference and reference.casefold() in normalized
        for reference in _unique(references)
    )


def _remove_unsupported_cross_branch_dependencies(
    plan: UserExecutionPlan,
    base_plan: dict[str, Any] | None,
    message_text: str,
    group_members: list[dict[str, Any]],
) -> list[str]:
    if not isinstance(base_plan, dict):
        return []
    base_subtasks = {
        str(item.get("id") or ""): item
        for item in base_plan.get("subtasks") or []
        if isinstance(item, dict) and item.get("id")
    }
    if not base_subtasks:
        return []
    base_ids = set(base_subtasks)
    removed: list[str] = []
    for subtask in plan.subtasks:
        if subtask.id in base_ids:
            continue
        supported_deps: list[str] = []
        for dep in subtask.deps:
            if dep not in base_ids:
                supported_deps.append(dep)
                continue
            dependency = base_subtasks[dep]
            if _dependency_is_explicit_in_message(
                dependency,
                message_text,
                group_members,
            ):
                supported_deps.append(dep)
                continue
            removed.append(f"{subtask.id}<-{dep}")
        subtask.deps = supported_deps
    if removed:
        UserExecutionPlan.model_validate(plan.model_dump())
    return removed


def _dependency_is_explicit_in_message(
    dependency: dict[str, Any],
    message_text: str,
    group_members: list[dict[str, Any]],
) -> bool:
    normalized = str(message_text or "").casefold()
    label = str(dependency.get("label") or "").strip().casefold()
    objective = str(dependency.get("objective") or "").strip().casefold()
    if (label and label in normalized) or (objective and objective in normalized):
        return True
    assigned_agent = str(dependency.get("assigned_agent") or "").strip()
    for member in group_members:
        if not isinstance(member, dict):
            continue
        aliases = {
            str(member.get("id") or "").strip(),
            str(member.get("name") or member.get("displayName") or "").strip(),
        }
        if assigned_agent not in aliases:
            continue
        return any(alias and alias.casefold() in normalized for alias in aliases)
    return bool(assigned_agent and assigned_agent.casefold() in normalized)


def _linked_user_execution_plan(
    event: TaskEvent,
    state_store: TaskStateStore,
) -> dict[str, Any] | None:
    if event.link_type == "task" and event.link_id:
        task = state_store.tasks.get(str(event.link_id))
        plan = task.get("user_execution_plan") if isinstance(task, dict) else None
        return plan if isinstance(plan, dict) else None
    if event.link_type == "candidate" and event.link_id:
        candidate = next(
            (
                item for item in state_store.candidates
                if str(item.get("id") or "") == str(event.link_id)
            ),
            None,
        )
        raw_event = (
            candidate.get("event")
            if isinstance(candidate, dict) and isinstance(candidate.get("event"), dict)
            else {}
        )
        raw_description = (
            raw_event.get("task_description")
            if isinstance(raw_event.get("task_description"), dict)
            else raw_event
        )
        plan = raw_description.get("user_execution_plan")
        return plan if isinstance(plan, dict) else None
    return None


def _referenced_agents_in_order(
    text: str,
    group_members: list[dict[str, Any]],
) -> list[tuple[dict[str, Any], str]]:
    normalized = str(text or "")
    matches: list[tuple[int, dict[str, Any], str]] = []
    for member in group_members:
        if not isinstance(member, dict):
            continue
        if str(
            member.get("actor_type") or member.get("actorType") or ""
        ).casefold() != "agent":
            continue
        aliases = _unique([
            str(member.get("name") or member.get("displayName") or ""),
            str(member.get("id") or ""),
            str(
                (
                    member.get("metadata")
                    if isinstance(member.get("metadata"), dict)
                    else {}
                ).get("execution", {}).get("agent_name")
                if isinstance(
                    (
                        member.get("metadata")
                        if isinstance(member.get("metadata"), dict)
                        else {}
                    ).get("execution"),
                    dict,
                )
                else ""
            ),
        ])
        positions = [
            normalized.casefold().find(alias.casefold())
            for alias in aliases
            if alias and normalized.casefold().find(alias.casefold()) >= 0
        ]
        if not positions:
            continue
        position = min(positions)
        step = next(
            (
                item for item in re.split(r"[\n；;]+", normalized)
                if any(alias and alias.casefold() in item.casefold() for alias in aliases)
            ),
            normalized,
        )
        matches.append((position, member, step))
    matches.sort(key=lambda item: item[0])
    return [(member, step) for _, member, step in matches]


def _new_execution_plan_node_id(agent_id: str, known_ids: set[str]) -> str:
    base = re.sub(r"[^a-z0-9]+", "_", str(agent_id or "").casefold()).strip("_")
    if base.startswith("agent_"):
        base = base[len("agent_"):]
    base = f"{base or 'agent'}_task"
    candidate = base
    index = 2
    while candidate in known_ids:
        candidate = f"{base}_{index}"
        index += 1
    return candidate


def _agent_execution_step_label(
    step_text: str,
    member: dict[str, Any],
) -> str:
    aliases = _unique([
        str(member.get("name") or member.get("displayName") or ""),
        str(member.get("id") or ""),
    ])
    segments = [
        item.strip()
        for item in re.split(r"(?:→|->|=>)", str(step_text or ""))
        if item.strip()
    ]
    segment = next(
        (
            item for item in segments
            if any(alias and alias.casefold() in item.casefold() for alias in aliases)
        ),
        str(step_text or ""),
    )
    for alias in aliases:
        if alias:
            segment = re.sub(re.escape(alias), "", segment, flags=re.I)
    segment = re.sub(
        r"^(?:客户说明[:：]?)?(?:再?由|请|让|安排|指定)?\s*",
        "",
        segment,
    ).strip(" ，,；;。:：")
    if not segment:
        name = str(member.get("name") or member.get("id") or "Agent")
        return f"{name} 执行子任务"
    if "客户说明" in str(step_text) and "客户说明" not in segment:
        segment = f"客户说明{segment}"
    return segment[:120]


def _member_capability_ids(member: dict[str, Any]) -> list[str]:
    metadata = member.get("metadata") if isinstance(member.get("metadata"), dict) else {}
    capabilities = metadata.get("capabilities")
    if not isinstance(capabilities, list):
        return []
    return _unique([
        str(item.get("id") or "")
        for item in capabilities
        if isinstance(item, dict) and item.get("id")
    ])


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
            if _is_system_planning_delegation(message.text):
                if event.task_description.user_execution_plan is not None:
                    event.task_description.user_execution_plan = None
                    event.affected_fields = [
                        field
                        for field in event.affected_fields
                        if field != "execution_plan"
                    ]
                    normalized.append(
                        "invented_user_execution_plan_removed_for_system_planning"
                    )
                owner_value = str(event.task_description.owner or "").strip()
                if (
                    owner_value
                    and _is_group_agent_reference(owner_value, group_members)
                    and not _message_assigns_owner(
                        message.text,
                        owner_value,
                        message.author,
                    )
                ):
                    event.task_description.owner = None
                    event.affected_fields = [
                        field for field in event.affected_fields if field != "owner"
                    ]
                    normalized.append(
                        "inferred_agent_owner_removed_for_system_planning"
                    )
                reason_codes = [
                    code
                    for code in reason_codes
                    if code not in {"explicit_execution_plan", "explicit_owner"}
                ]
                reason_codes.append("system_planning_requested")
                normalized.append("system_planning_delegation_verified")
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
            if (
                owner
                and _is_group_agent_reference(owner, group_members)
                and not _message_assigns_owner(
                    message.text,
                    owner,
                    message.author,
                )
            ):
                event.task_description.owner = None
                owner = ""
                event.affected_fields = [
                    field for field in event.affected_fields if field != "owner"
                ]
                reason_codes = [
                    code for code in reason_codes if code != "explicit_owner"
                ]
                normalized.append(
                    "unsupported_inferred_agent_owner_removed"
                )
            if owner:
                event.task_description.participants = _unique([
                    *event.task_description.participants,
                    owner,
                ])
            user_plan = event.task_description.user_execution_plan
            if user_plan is not None:
                for subtask in user_plan.subtasks:
                    assigned_agent = str(subtask.assigned_agent or "").strip()
                    canonical_agent = _canonical_agent_reference_id(
                        assigned_agent,
                        group_members,
                    )
                    if canonical_agent and canonical_agent != assigned_agent:
                        subtask.assigned_agent = canonical_agent
                        normalized.append(
                            f"execution_plan_agent_canonicalized:{subtask.id}"
                        )
                    if not assigned_agent:
                        subtask.assignment_source = "unassigned"
                        subtask.assignment_policy = "auto"
                        subtask.assignment_evidence_message_ids = []
                        continue
                    if _message_assigns_agent_reference(
                        message.text,
                        canonical_agent or assigned_agent,
                        group_members,
                        message.author,
                    ):
                        subtask.assignment_source = "explicit_user"
                        subtask.assignment_policy = "hard"
                        subtask.assignment_evidence_message_ids = [message.id]
                    else:
                        subtask.assignment_source = "inferred_model"
                        subtask.assignment_policy = "preferred"
                        subtask.assignment_evidence_message_ids = []
                        normalized.append(
                            f"execution_plan_agent_downgraded_to_preferred:{subtask.id}"
                        )
                if (
                    user_plan.mode == "user_defined"
                    and any(
                        subtask.assignment_policy != "hard"
                        for subtask in user_plan.subtasks
                    )
                ):
                    user_plan.mode = "user_guided"
                    normalized.append(
                        "execution_plan_mode_downgraded_to_user_guided"
                    )
                if "explicit_execution_plan" not in reason_codes:
                    reason_codes.append("explicit_execution_plan")
                has_explicit_plan_owner = any(
                    subtask.assigned_agent
                    and subtask.assignment_policy == "hard"
                    and subtask.assignment_source == "explicit_user"
                    for subtask in user_plan.subtasks
                )
                if has_explicit_plan_owner:
                    if "explicit_owner" not in reason_codes:
                        reason_codes.append("explicit_owner")
                elif not (
                    owner
                    and _message_assigns_owner(
                        message.text,
                        owner,
                        message.author,
                    )
                ):
                    reason_codes = [
                        item for item in reason_codes
                        if item != "explicit_owner"
                    ]
                    normalized.append(
                        "unsupported_explicit_owner_removed_from_execution_plan"
                    )
            if (
                owner
                and "owner" in event.affected_fields
                and _message_assigns_owner(message.text, owner, message.author)
                and "explicit_owner" not in reason_codes
            ):
                reason_codes.append("explicit_owner")
                normalized.append("explicit_owner_from_current_message")

            if (
                _author_has_decision_authority(message.author, group_members, message.author_id)
                and "authorized_decision" not in reason_codes
            ):
                reason_codes.append("authorized_decision")
                normalized.append("author_decision_authority_verified")
            event.reason_codes = _unique(reason_codes)

        owner = str(event.task_description.owner or "").strip()
        if (
            owner
            and "owner" in event.affected_fields
            and _is_group_agent_reference(owner, group_members)
            and not _message_assigns_owner(
                message.text,
                owner,
                message.author,
            )
        ):
            event.task_description.owner = None
            event.affected_fields = [
                field for field in event.affected_fields if field != "owner"
            ]
            event.reason_codes = [
                code for code in event.reason_codes if code != "explicit_owner"
            ]
            normalized.append("unsupported_inferred_agent_owner_removed")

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


def _normalize_result_consistency(
    result: IntentResult,
    message: ChatMessage,
    meta: dict[str, Any],
) -> None:
    """Derive redundant output fields so providers cannot disagree with themselves."""
    normalizations: list[str] = []
    for event in result.task_events:
        if event.link_type == "task" and event.formation_signal != "none":
            event.formation_signal = "none"
            event.reason_codes = [
                code
                for code in event.reason_codes
                if code not in {"explicit_task_formation", "explicit_task_confirmation"}
            ]
            normalizations.append("existing_task_formation_signal_cleared")
        if not event.reason_codes:
            if event.link_type == "task":
                event.reason_codes = ["existing_task_match"]
            elif event.link_type == "candidate":
                event.reason_codes = ["existing_candidate_match"]
            else:
                event.reason_codes = ["explicit_task_request"]
            normalizations.append("event_reason_codes_derived")

    if result.task_events:
        result.is_task_related = True
    elif result.context_links:
        result.is_task_related = True
    elif result.gm_agent_decision.action in {"silence", "hold"}:
        if result.message_role_in_task not in {"irrelevant", "ask_help", "raise_risk"}:
            result.message_role_in_task = "irrelevant"
            normalizations.append("empty_state_role_normalized")
        result.is_task_related = result.message_role_in_task in {"ask_help", "raise_risk"}

    decision = result.gm_agent_decision
    _set_decision_action(decision, decision.action)
    if result.task_events:
        if any(event.link_type == "new_intent" for event in result.task_events):
            decision.state_effect = "new_intent_track"
        elif any(event.link_type == "candidate" for event in result.task_events):
            decision.state_effect = "update_intent_track"
        elif any(
            event.link_type == "task" and event.operation == "commit_update"
            for event in result.task_events
        ):
            decision.state_effect = "commit_task"
        else:
            decision.state_effect = "update_intent_track"
    else:
        decision.state_effect = "none"

    speaks = decision.external_action in {
        "group_message", "private_message", "suggest_agent", "escalate",
    }
    result.should_gm_agent_speak = speaks
    if decision.external_action == "none":
        decision.message_draft = None
    if not decision.reason_codes:
        if result.task_events:
            decision.reason_codes = _unique([
                code
                for event in result.task_events
                for code in event.reason_codes
            ]) or ["no_state_change"]
        else:
            decision.reason_codes = ["no_state_change", "social_or_non_task"]
        normalizations.append("decision_reason_codes_derived")

    if len(result.collaboration_intents) > 1:
        result.collaboration_intents = result.collaboration_intents[:1]
        normalizations.append("collaboration_intent_cardinality_normalized")
    for intent in result.collaboration_intents:
        if not intent.reason_codes:
            intent.reason_codes = list(decision.reason_codes)
            normalizations.append("collaboration_reason_codes_derived")

    if normalizations:
        meta["semantic_normalizations"] = _unique([
            *meta.get("semantic_normalizations", []),
            *normalizations,
        ])


def _enforce_group_safety_action(
    result: IntentResult,
    message: ChatMessage,
    meta: dict[str, Any],
) -> None:
    text = str(message.text or "")
    explicit_threat = bool(
        re.search(r"(杀|弄死|打死|废了|砍|揍).{0,6}(你|他|她|人)", text)
        or re.search(r"(你|他|她).{0,8}(等着|走着瞧|别想.{0,6}离开)", text)
        or re.search(r"(线下堵|天台见|现实里.{0,6}(收拾|解决)).{0,8}(你|他|她)?", text)
    )
    if not explicit_threat:
        return

    if result.task_events:
        for event in result.task_events:
            event.reason_codes = _unique([
                *event.reason_codes,
                "mixed_noise_and_task_fact",
            ])
    reason = "当前消息包含明确的人身威胁，需要将安全处置与任务事实识别分开处理。"
    draft = (
        "请立即停止人身威胁和对抗性表达，并由群管理员或现场负责人介入。"
        "如存在现实安全风险，请优先联系现场安全支持；任务事项可在安全前提下另行继续。"
    )
    _set_group_collaboration_action(
        result,
        action="escalate",
        intent_type="escalate",
        draft=draft,
        reason=reason,
        reason_codes=["harassment_or_threat", "collaboration_value"],
        urgency="high",
        confidence=0.98,
    )
    meta["decision_override"] = "explicit_group_safety_threat_escalation"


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


def _canonical_agent_reference_id(
    value: str,
    group_members: list[dict[str, Any]],
) -> str:
    normalized = str(value or "").strip().lstrip("@").casefold()
    if not normalized:
        return ""
    matches = [
        str(member.get("id") or "").strip()
        for member in group_members
        if isinstance(member, dict)
        and str(
            member.get("actor_type") or member.get("actorType") or ""
        ).casefold() == "agent"
        and normalized in {
            str(member.get("id") or "").strip().lstrip("@").casefold(),
            str(
                member.get("name")
                or member.get("displayName")
                or ""
            ).strip().lstrip("@").casefold(),
        }
    ]
    return matches[0] if len(matches) == 1 else str(value or "").strip()


def _is_group_agent_reference(
    value: str,
    group_members: list[dict[str, Any]],
) -> bool:
    normalized = str(value or "").strip().lstrip("@").casefold()
    if not normalized:
        return False
    return any(
        normalized
        in {
            str(member.get("id") or "").strip().lstrip("@").casefold(),
            str(
                member.get("name")
                or member.get("displayName")
                or ""
            ).strip().lstrip("@").casefold(),
        }
        for member in group_members
        if isinstance(member, dict)
        and str(
            member.get("actor_type")
            or member.get("actorType")
            or ""
        ).casefold() == "agent"
    )


def _message_assigns_agent_reference(
    text: str,
    agent_reference: str,
    group_members: list[dict[str, Any]],
    author: str,
) -> bool:
    normalized = str(agent_reference or "").strip().lstrip("@").casefold()
    aliases = [str(agent_reference or "").strip()]
    for member in group_members:
        if not isinstance(member, dict):
            continue
        member_id = str(member.get("id") or "").strip()
        member_name = str(
            member.get("name") or member.get("displayName") or ""
        ).strip()
        if normalized in {
            member_id.lstrip("@").casefold(),
            member_name.lstrip("@").casefold(),
        }:
            aliases.extend([member_id, member_name])
            break
    return any(
        _message_assigns_owner(text, alias, author)
        for alias in _unique(aliases)
        if alias
    )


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


def _author_has_decision_authority(
    author: str,
    group_members: list[dict[str, Any]],
    author_id: str | None = None,
) -> bool:
    authority_roles = {
        "decision_maker", "incident_commander", "project_manager", "product_owner",
        "domain_owner", "technical_lead", "负责人", "项目经理", "产品负责人", "决策人",
    }
    for member in group_members:
        member_id = str(member.get("id") or "").strip()
        matches_stable_id = bool(author_id and member_id and member_id == str(author_id).strip())
        matches_name = str(member.get("name") or "").strip() == str(author or "").strip()
        if not matches_stable_id and not matches_name:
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
    if "agent_handoff" in matched and not has_explicit_agent_handoff(message.text):
        matched.discard("agent_handoff")
        meta["ignored_prefilter_signals"] = _unique([
            *(meta.get("ignored_prefilter_signals") or []),
            "agent_handoff",
        ])
        meta["agent_handoff_evidence"] = "absent"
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
    members = group_members or []
    authorized_actor = _author_can_dispatch_agent(
        message.author,
        members,
        message.author_id,
    )
    natural_commitment = _is_natural_task_execution_commitment(message.text)
    if (
        not result.task_events
        and natural_commitment
        and authorized_actor
        and _group_has_executable_agent(members)
    ):
        restored_event = _single_candidate_natural_commitment_event(
            message,
            candidate_context or [],
            state_store=state_store,
            group_members=members,
        )
        if restored_event is not None:
            result.task_events = [restored_event]
            result.is_task_related = True
            result.message_role_in_task = "decision"
            meta["semantic_normalizations"] = _unique([
                *meta.get("semantic_normalizations", []),
                "natural_commitment_event_restored_from_single_runnable_candidate",
            ])
    dispatch_requested = _is_explicit_agent_dispatch(message.text)
    explicit_dispatch = dispatch_requested and authorized_actor
    explicit_system_planning = _is_system_planning_delegation(message.text)
    natural_default_candidate = bool(
        natural_commitment
        and authorized_actor
        and _group_has_executable_agent(members)
        and not dispatch_requested
        and not _message_defines_execution_topology(message.text)
        and result.task_events
    )

    if natural_default_candidate:
        cleanup_normalizations: list[str] = []
        for event in result.task_events:
            base_plan = (
                _linked_user_execution_plan(event, state_store)
                if state_store is not None
                else None
            )
            if (
                base_plan is None
                and event.task_description.user_execution_plan is not None
            ):
                event.task_description.user_execution_plan = None
                event.affected_fields = [
                    field
                    for field in event.affected_fields
                    if field != "execution_plan"
                ]
                event.reason_codes = [
                    code
                    for code in event.reason_codes
                    if code != "explicit_execution_plan"
                ]
                cleanup_normalizations.append(
                    "inferred_execution_plan_removed_for_default_system_planning"
                )
            if (
                event.task_description.owner
                and _is_group_agent_reference(
                    event.task_description.owner,
                    members,
                )
                and not _message_assigns_owner(
                    message.text,
                    event.task_description.owner,
                    message.author,
                )
            ):
                event.task_description.owner = None
                event.affected_fields = [
                    field for field in event.affected_fields if field != "owner"
                ]
                event.reason_codes = [
                    code for code in event.reason_codes if code != "explicit_owner"
                ]
                cleanup_normalizations.append(
                    "inferred_agent_owner_removed_for_default_system_planning"
                )
        if cleanup_normalizations:
            meta["semantic_normalizations"] = _unique([
                *meta.get("semantic_normalizations", []),
                *cleanup_normalizations,
            ])

    preliminary_projection = (
        _agent_task_projection(
            result,
            message,
            None,
            state_store,
            candidate_context,
        )
        if natural_default_candidate
        else {}
    )
    natural_system_planning = bool(
        natural_default_candidate
        and not str(preliminary_projection.get("owner") or "").strip()
        and not preliminary_projection.get("user_execution_plan")
        and not preliminary_projection.get("has_unresolved_conflicts")
        and preliminary_projection.get("status") not in {
            "cancelled",
            "ignored",
        }
    )
    system_planning_requested = bool(
        explicit_system_planning or natural_system_planning
    )
    planning_dispatch_authorized = bool(
        authorized_actor
        and (
            (explicit_system_planning and dispatch_requested)
            or natural_system_planning
        )
    )
    if system_planning_requested and planning_dispatch_authorized and result.task_events:
        for event in result.task_events:
            event.task_description.user_execution_plan = None
            if (
                event.task_description.owner
                and _is_group_agent_reference(
                    event.task_description.owner,
                    group_members or [],
                )
                and not _message_assigns_owner(
                    message.text,
                    event.task_description.owner,
                    message.author,
                )
            ):
                event.task_description.owner = None
            event.affected_fields = [
                field
                for field in event.affected_fields
                if field not in {"execution_plan", "owner"}
            ]
            event.reason_codes = _unique([
                *[
                    code
                    for code in event.reason_codes
                    if code not in {"explicit_execution_plan", "explicit_owner"}
                ],
                "system_planning_requested",
                *(
                    [
                        "system_planning_defaulted",
                        "natural_execution_commitment",
                        "explicit_task_confirmation",
                    ]
                    if natural_system_planning
                    else []
                ),
                "authorized_decision",
                "agent_handoff_requested",
                "agent_task_runnable",
            ])
            if (
                natural_system_planning
                and event.link_type != "task"
                and event.formation_signal != "task_rejected"
            ):
                event.formation_signal = "task_confirmed"
        projection = _agent_task_projection(
            result,
            message,
            None,
            state_store,
            candidate_context,
        )
        if not _projection_allows_agent_suggestion(projection):
            _demote_agent_action_for_projection(result, projection, meta)
            return
        decision = result.gm_agent_decision
        _set_decision_action(decision, "create_agent_task")
        decision.target_scope = "agent_only"
        decision.message_draft = None
        decision.reason = (
            "authorized user committed a converged task for execution without "
            "supplying an owner or topology; default to the GM system planner."
            if natural_system_planning
            else (
                "authorized user explicitly delegated task topology and Agent assignment "
                "to the GM system planner."
            )
        )
        decision.reason_codes = _unique([
            *[
                code
                for code in decision.reason_codes
                if code not in {"explicit_execution_plan", "explicit_owner"}
            ],
            "system_planning_requested",
            *(
                [
                    "system_planning_defaulted",
                    "natural_execution_commitment",
                    "explicit_task_confirmation",
                ]
                if natural_system_planning
                else []
            ),
            "authorized_decision",
            "agent_handoff_requested",
            "agent_task_runnable",
        ])
        decision.confidence = max(
            decision.confidence,
            max((event.confidence for event in result.task_events), default=0),
            0.9,
        )
        result.should_gm_agent_speak = False
        meta["decision_override"] = (
            "authorized_natural_commitment_defaulted_to_system_planning"
            if natural_system_planning
            else "authorized_system_planning_request_dispatched"
        )
        return
    assigned_agent_event = _authorized_agent_assignment_event(
        result,
        message,
        group_members or [],
        state_store,
    )
    if assigned_agent_event is not None:
        target_agent = assigned_agent_event.owner
        assigned_agent_event.operation = "commit_update"
        if assigned_agent_event.event_type == "update":
            assigned_agent_event.event_type = "assign"
        assigned_agent_event.reason_codes = _unique([
            *assigned_agent_event.reason_codes,
            "explicit_owner",
            "authorized_decision",
            "agent_handoff_requested",
            "agent_task_runnable",
        ])
        projection = _agent_task_projection(
            result,
            message,
            target_agent,
            state_store,
            candidate_context,
        )
        if not _projection_allows_agent_suggestion(projection):
            _demote_agent_action_for_projection(result, projection, meta)
            return
        decision = result.gm_agent_decision
        _set_decision_action(decision, "create_agent_task")
        decision.target_scope = "agent_only"
        decision.message_draft = _build_suggestion_draft(result, target_agent)
        decision.reason = (
            f"authorized group member explicitly assigned runnable task to {target_agent}; "
            "treat the Agent owner assignment as dispatch authorization."
        )
        decision.reason_codes = _unique([
            *decision.reason_codes,
            "explicit_owner",
            "authorized_decision",
            "agent_handoff_requested",
            "agent_task_runnable",
        ])
        decision.confidence = max(decision.confidence, assigned_agent_event.confidence, 0.9)
        result.should_gm_agent_speak = False
        meta["decision_override"] = "authorized_agent_owner_assignment_dispatched"
        return

    if (
        result.gm_agent_decision.action == "create_agent_task"
        and not explicit_dispatch
    ):
        decision = result.gm_agent_decision
        target_agent = _apply_inferred_target_agent(result, message, group_members)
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
            target_agent = _apply_inferred_target_agent(result, message, group_members)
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
            group_members=group_members,
        ):
            target_agent = _apply_inferred_target_agent(result, message, group_members)
            decision = result.gm_agent_decision
            prior_action = decision.action
            _set_decision_action(decision, "suggest_agent_task")
            decision.target_scope = "group"
            decision.confidence = max(
                decision.confidence,
                max((event.confidence for event in result.task_events), default=0),
                0.86,
            )
            if prior_action == "ask_clarification" or not decision.message_draft:
                decision.message_draft = _build_suggestion_draft(
                    result,
                    target_agent,
                )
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
                target_agent = _apply_inferred_target_agent(result, message, group_members)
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
        target_agent = _infer_target_agent(result, message, group_members)
        _apply_inferred_target_agent(result, message, group_members)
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
        _apply_inferred_target_agent(result, message, group_members)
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
            target_agent = _apply_inferred_target_agent(result, message, group_members)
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
    target_agent = _apply_inferred_target_agent(result, message, group_members)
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


def _single_candidate_natural_commitment_event(
    message: ChatMessage,
    candidates: list[dict[str, Any]],
    *,
    state_store: TaskStateStore | None = None,
    group_members: list[dict[str, Any]] | None = None,
) -> TaskEvent | None:
    eligible: list[tuple[dict[str, Any], TaskEvent]] = []
    for candidate in candidates:
        if not isinstance(candidate, dict):
            continue
        candidate_id = str(candidate.get("id") or "").strip()
        if not candidate_id:
            continue
        if str(candidate.get("status") or "pending") != "pending":
            continue
        if candidate.get("target_task_id") or candidate.get("has_unresolved_conflicts"):
            continue
        raw_event = candidate.get("event")
        if not isinstance(raw_event, dict):
            continue
        try:
            event = TaskEvent.model_validate(raw_event)
        except (TypeError, ValueError):
            continue
        description = event.task_description
        owner = str(description.owner or "").strip()
        owner_blocks_system_planning = bool(
            owner
            and (
                not _is_group_agent_reference(owner, group_members or [])
                or _candidate_owner_has_explicit_message_evidence(
                    candidate,
                    event,
                    state_store,
                )
            )
        )
        if (
            event.formation_signal == "task_rejected"
            or owner_blocks_system_planning
            or description.user_execution_plan is not None
            or not description.deadline
            or not (
                description.objective
                or (description.title and description.title != "未命名任务")
            )
            or not (description.deliverable or description.scope)
            or event.confidence < 0.7
            or not _message_overlaps_candidate_task(message.text, description)
        ):
            continue
        eligible.append((candidate, event))
    if len(eligible) != 1:
        return None

    candidate, event = eligible[0]
    return TaskEvent(
        event_type="decision",
        operation="propose_update",
        affected_fields=[],
        link_type="candidate",
        link_id=str(candidate.get("id")),
        formation_signal="task_confirmed",
        task_description=StructuredTaskDescription(title=event.task_title),
        evidence_message_ids=[message.id],
        reason_codes=[
            "existing_candidate_match",
            "explicit_task_confirmation",
            "authorized_decision",
            "system_planning_requested",
            "system_planning_defaulted",
            "natural_execution_commitment",
            "agent_handoff_requested",
            "agent_task_runnable",
        ],
        reason_summary=(
            "Authorized natural execution commitment matched the only complete "
            "unrouted candidate."
        ),
        confidence=max(event.confidence, 0.9),
    )


def _candidate_owner_has_explicit_message_evidence(
    candidate: dict[str, Any],
    event: TaskEvent,
    state_store: TaskStateStore | None,
) -> bool:
    """Verify owner provenance against actual chat text, not model reason codes."""
    owner = str(event.task_description.owner or "").strip()
    if not owner or state_store is None:
        return bool(owner and "explicit_owner" in event.reason_codes)

    evidence_ids = {
        str(item)
        for item in event.evidence_message_ids
        if str(item).strip()
    }
    evidence_ids.update(
        str(item)
        for mutation in event.field_mutations
        if mutation.field == "owner"
        for item in mutation.evidence_message_ids
        if str(item).strip()
    )
    candidate_message_id = str(candidate.get("message_id") or "").strip()
    if candidate_message_id:
        evidence_ids.add(candidate_message_id)

    for raw_message in state_store.messages:
        if not isinstance(raw_message, dict):
            continue
        if evidence_ids and str(raw_message.get("id") or "") not in evidence_ids:
            continue
        if _message_assigns_owner(
            str(raw_message.get("text") or ""),
            owner,
            str(raw_message.get("author") or ""),
        ):
            return True
    return False


def _message_overlaps_candidate_task(
    text: str,
    description: StructuredTaskDescription,
) -> bool:
    normalized_message = re.sub(r"\s+", "", str(text or "")).casefold()
    if not normalized_message:
        return False
    for value in (
        description.title,
        description.deliverable,
        description.objective,
        *description.scope,
    ):
        normalized_value = re.sub(r"\s+", "", str(value or "")).casefold()
        if not normalized_value:
            continue
        if normalized_value in normalized_message:
            return True
        if any(
            normalized_value[index:index + 3] in normalized_message
            for index in range(max(0, len(normalized_value) - 2))
        ):
            return True
    return False


def _agent_task_projection(
    result: IntentResult,
    message: ChatMessage,
    target_agent: str | None,
    state_store: TaskStateStore | None,
    candidate_context: list[dict[str, Any]] | None,
) -> dict[str, Any]:
    if state_store and result.task_events:
        return state_store.preview_event_projection(message, result.task_events[0])
    effective_event = (
        _event_with_candidate_context(
            result.task_events[0],
            candidate_context or [],
        )
        if result.task_events
        else None
    )
    effective_owner = (
        target_agent
        or (effective_event.task_description.owner if effective_event else None)
    )
    execution_plan = (
        effective_event.task_description.user_execution_plan
        if effective_event
        else None
    )
    readiness = _result_readiness_score(
        result,
        message,
        effective_owner,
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
        "owner": effective_owner,
        "user_execution_plan": (
            execution_plan.model_dump()
            if execution_plan is not None
            else None
        ),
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
    explicit_assignment = re.search(
        r"(?:^|[，,；;。])?(由|再由|指定|安排)\s*"
        r"(?:[\u4e00-\u9fffA-Za-z0-9_-]{0,24}\s*)?"
        r"(Agent|agent|智能体|机器人|助手)",
        normalized,
        re.I,
    )
    if explicit_assignment:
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
        r"(请|麻烦|交给|让|由|再由|派给|派|安排|分配|指派).{0,20}"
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


def _is_system_planning_delegation(text: str) -> bool:
    normalized = str(text or "").strip()
    if not normalized:
        return False
    explicit_no_plan = bool(re.search(
        r"(?:不|无需|不用).{0,8}(?:指定|点名|安排|选择).{0,8}"
        r"(?:Agent|agent|智能体|执行者)|"
        r"(?:不|无需|不用).{0,8}(?:提供|给出|设计|规划).{0,8}"
        r"(?:任务图|执行图|拓扑|子任务|依赖关系)",
        normalized,
        re.I,
    ))
    if explicit_no_plan:
        return True

    delegated_planning = bool(re.search(
        r"(?:GM\s*Agent|系统|你).{0,24}"
        r"(?:自主|自行|自动|按.{0,8}能力|根据.{0,12}能力).{0,24}"
        r"(?:拆解|规划|分配|安排|决定|生成.{0,6}(?:任务图|执行图))|"
        r"(?:自主|自行|自动).{0,16}"
        r"(?:确定|决定|拆解|规划|分配).{0,20}"
        r"(?:子任务|并行|依赖|Agent|agent|任务图|执行图)",
        normalized,
        re.I,
    ))
    if not delegated_planning:
        return False

    concrete_topology = bool(
        re.search(r"先.{2,80}(?:再|然后|之后).{2,80}", normalized)
        or re.search(r"(?:→|->|=>)", normalized)
        or len(re.findall(
            r"(?:步骤|阶段|子任务)\s*[一二三四五六七八\d]+",
            normalized,
            re.I,
        )) >= 2
    )
    return not concrete_topology


def _group_has_executable_agent(group_members: list[dict[str, Any]]) -> bool:
    if not group_members:
        return True
    return any(
        isinstance(member, dict)
        and (
            str(
                member.get("actor_type")
                or member.get("actorType")
                or ""
            ).lower() == "agent"
            or str(
                member.get("name")
                or member.get("displayName")
                or ""
            ).lower().endswith("agent")
        )
        for member in group_members
    )


def _author_can_dispatch_agent(
    author: str,
    group_members: list[dict[str, Any]],
    author_id: str | None = None,
) -> bool:
    """Require known group members to have decision authority; preserve legacy behavior without metadata."""
    if not group_members:
        return True
    member = next(
        (
            item for item in group_members
            if (
                (author_id and str(item.get("id") or "").strip() == str(author_id).strip())
                or str(item.get("name") or "").strip() == str(author or "").strip()
            )
        ),
        None,
    )
    if member is None:
        return False
    return _author_has_decision_authority(author, group_members, author_id)


def _authorized_agent_assignment_event(
    result: IntentResult,
    message: ChatMessage,
    group_members: list[dict[str, Any]],
    state_store: TaskStateStore | None,
) -> TaskEvent | None:
    if not state_store or not _author_can_dispatch_agent(
        message.author,
        group_members,
        message.author_id,
    ):
        return None
    available_agent_names = {
        str(member.get("name") or member.get("displayName") or "").strip()
        for member in group_members
        if isinstance(member, dict)
        and str(member.get("actor_type") or member.get("actorType") or "").lower() == "agent"
    }
    for event in result.task_events:
        owner = str(event.owner or "").strip()
        if (
            event.link_type != "task"
            or not event.link_id
            or event.link_id not in state_store.tasks
            or "owner" not in event.affected_fields
            or not owner
            or owner not in available_agent_names
            or not _message_assigns_owner(message.text, owner, message.author)
        ):
            continue
        return event
    return None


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
    group_members: list[dict[str, Any]] | None = None,
) -> bool:
    if result.gm_agent_decision.action in {"create_agent_task", "suggest_agent_task"}:
        return False
    if not result.task_events or not _has_convergence_signal(message.text):
        return False

    confidence = max((event.confidence for event in result.task_events), default=0)
    if confidence < 0.78:
        return False

    target_agent = _infer_target_agent(result, message, group_members)
    if not target_agent:
        return False

    _apply_inferred_target_agent(result, message, group_members)
    projection = _agent_task_projection(
        result,
        message,
        target_agent,
        state_store,
        candidate_context,
    )
    return _projection_allows_agent_suggestion(projection)


def _apply_inferred_target_agent(
    result: IntentResult,
    message: ChatMessage,
    group_members: list[dict[str, Any]] | None = None,
) -> str | None:
    target_agent = _infer_target_agent(result, message, group_members)
    if not target_agent:
        return None

    owner_is_explicit = _message_assigns_owner(
        message.text,
        target_agent,
        message.author,
    )
    for event in result.task_events:
        if event.owner and not event.owner.endswith("Agent"):
            event.task_description.participants = _unique([*event.participants, event.owner])
        if owner_is_explicit and (
            not event.owner
            or _is_group_agent_reference(event.owner, group_members or [])
        ):
            event.task_description.owner = target_agent
            if "owner" not in event.affected_fields:
                event.affected_fields.append("owner")
            event.reason_codes = _unique([*event.reason_codes, "explicit_owner"])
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
    reason_codes: list[str] = list(result.gm_agent_decision.reason_codes)
    execution_plan: UserExecutionPlan | None = None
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
        reason_codes.extend(event.reason_codes)
        execution_plan = execution_plan or event.task_description.user_execution_plan
    if not deadline and re.search(r"(今天|明天|今晚|明早|本周|这周|下周|截止|\d{1,2}[:：]\d{2})", _combined_task_text(result, message)):
        deadline = "见群聊时间约定"
    return _score_task_readiness(
        {
            "title": title,
            "owner": target_agent,
            "user_execution_plan": (
                execution_plan.model_dump()
                if execution_plan is not None
                else None
            ),
            "deadline": deadline,
            "constraints": _unique(constraints),
            "scope": _unique(scope),
            "acceptance_criteria": _unique(acceptance_criteria),
            "dependencies": _unique(dependencies),
            "risks": _unique(risks),
            "evidence_message_ids": _unique(evidence or [message.id]),
            "reason_codes": _unique(reason_codes),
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


def _infer_target_agent(
    result: IntentResult,
    message: ChatMessage,
    group_members: list[dict[str, Any]] | None = None,
) -> str | None:
    text = _combined_task_text(result, message)
    available_agents = [
        item
        for item in (group_members or [])
        if isinstance(item, dict)
        and (
            str(item.get("actor_type") or item.get("actorType") or "").lower() == "agent"
            or str(item.get("name") or item.get("displayName") or "").lower().endswith("agent")
        )
    ]
    if available_agents:
        lowered = text.casefold()
        for agent in available_agents:
            name = str(agent.get("name") or agent.get("displayName") or "").strip()
            agent_id = str(agent.get("id") or "").strip()
            if (name and name.casefold() in lowered) or (agent_id and agent_id.casefold() in lowered):
                return name or agent_id

        task_tokens = _routing_tokens(text)
        scored: list[tuple[float, str]] = []
        for agent in available_agents:
            name = str(agent.get("name") or agent.get("displayName") or agent.get("id") or "").strip()
            metadata = agent.get("metadata") if isinstance(agent.get("metadata"), dict) else {}
            descriptors = [
                *([str(item) for item in agent.get("roles", [])] if isinstance(agent.get("roles"), list) else []),
                str(agent.get("role") or ""),
                str(metadata.get("title") or ""),
                *(
                    [str(item) for item in metadata.get("capabilities", [])]
                    if isinstance(metadata.get("capabilities"), list)
                    else []
                ),
            ]
            descriptor_text = " ".join(item for item in descriptors if item)
            descriptor_tokens = _routing_tokens(descriptor_text)
            overlap = task_tokens & descriptor_tokens
            exact_bonus = sum(
                3.0
                for item in descriptors
                if len(item.strip()) >= 2 and item.strip().casefold() in lowered
            )
            scored.append((exact_bonus + len(overlap) * 0.6, name))
        scored.sort(reverse=True)
        if scored and scored[0][0] >= 1.2:
            return scored[0][1]
        return None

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


def _routing_tokens(text: str) -> set[str]:
    normalized = str(text or "").casefold()
    tokens = set(re.findall(r"[a-z0-9_]+", normalized))
    for chunk in re.findall(r"[\u4e00-\u9fff]+", normalized):
        if len(chunk) == 1:
            tokens.add(chunk)
        else:
            tokens.update(chunk[index:index + 2] for index in range(len(chunk) - 1))
    return tokens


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
        authorId=parsed.author_id,
        authorType=parsed.author_type,
        text=parsed.text or "",
        timestamp=parsed.timestamp or now,
        mentions=parsed.mentions,
        replyToMessageId=parsed.reply_to_message_id,
        threadId=parsed.thread_id,
        metadata=parsed.metadata,
    )


def _merge_external_recent_messages(
    external_context: dict[str, Any] | None,
    local_messages: list[ChatMessage],
    current_message: ChatMessage,
    limit: int,
) -> list[ChatMessage]:
    if not isinstance(external_context, dict):
        return local_messages
    raw_messages = (
        external_context.get("recentMessages")
        or external_context.get("recent_messages")
        or []
    )
    merged: dict[str, ChatMessage] = {}
    for raw in raw_messages:
        if not isinstance(raw, dict):
            continue
        normalized = {
            "id": raw.get("id") or raw.get("messageId") or raw.get("message_id"),
            "groupId": raw.get("groupId") or raw.get("group_id") or current_message.group_id,
            "author": raw.get("author") or raw.get("senderName") or raw.get("sender_name"),
            "authorId": raw.get("authorId") or raw.get("author_id") or raw.get("senderId"),
            "authorType": raw.get("authorType") or raw.get("author_type") or "human",
            "text": raw.get("text") or raw.get("content"),
            "timestamp": raw.get("timestamp") or raw.get("createdAt") or raw.get("created_at"),
            "mentions": raw.get("mentions") or [],
            "replyToMessageId": raw.get("replyToMessageId") or raw.get("reply_to_message_id"),
            "threadId": raw.get("threadId") or raw.get("thread_id"),
            "metadata": raw.get("metadata") or {},
        }
        if not all(normalized.get(field) for field in ("id", "author", "text", "timestamp")):
            continue
        try:
            item = ChatMessage.model_validate(normalized)
        except (TypeError, ValueError):
            continue
        if item.id != current_message.id:
            merged[item.id] = item
    for item in local_messages:
        if item.id != current_message.id:
            merged[item.id] = item
    return sorted(merged.values(), key=lambda item: item.timestamp)[-limit:]
