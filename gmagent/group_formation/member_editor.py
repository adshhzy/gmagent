"""Deterministic, actor-scoped draft member commands. No model or IM invitations."""
from __future__ import annotations

import hashlib
import json
import time
from typing import Literal

from pydantic import Field, model_serializer

from .schema import FormationModel, GroupBrief, GroupRecommendationRequest
from .brief import build_group_brief
from .recommender import agent_hard_filter_reason


class MemberIdentity(FormationModel):
    kind: Literal["human", "agent"]
    id: str = Field(min_length=1, max_length=200)


class MemberEditorCommand(FormationModel):
    action: Literal["update_members", "align_agent_target", "withdraw_requirements"] = "update_members"
    draft_id: str = Field(min_length=1, max_length=100)
    operation_id: str = Field(min_length=8, max_length=150)
    expected_revision: int = Field(ge=1)
    add: list[MemberIdentity] = Field(default_factory=list, max_length=100)
    remove: list[MemberIdentity] = Field(default_factory=list, max_length=100)
    remove_references: list[str] = Field(default_factory=list, max_length=30)
    requirement_ids: list[str] = Field(default_factory=list, max_length=30)

    @model_serializer(mode="wrap")
    def compatible_wire_payload(self, handler):
        payload = handler(self)
        if not self.requirement_ids and self.action != "withdraw_requirements":
            payload.pop("requirement_ids", None)
            payload.pop("requirementIds", None)
        return payload


def editor_brief(draft):
    if draft.agent_recommendation:
        return draft.agent_recommendation.brief.model_copy(deep=True)
    if draft.manual_agent_brief and draft.manual_agent_brief.goal == draft.purpose:
        return draft.manual_agent_brief.model_copy(deep=True)
    if len(draft.purpose.strip()) < 2:
        # Catalog browsing is allowed before a purpose is supplied. This is a
        # neutral internal retrieval brief, not a guessed user goal or model
        # recommendation. Keep default visibility/permission/security filters;
        # no semantic capability requirement or draft-purpose write is created.
        return GroupBrief(goal=draft.purpose.strip() or "手动目录浏览（群用途尚未设置）",
            constraint_sources={"goal": "literal_user_purpose" if draft.purpose.strip()
                                else "system_manual_directory_without_purpose"})
    # Explicit directory selection is not an LLM recommendation. Reuse the
    # established deterministic constraints, and label coverage as such in UI.
    return build_group_brief(GroupRecommendationRequest(purpose=draft.purpose,
        tenant_id=draft.tenant_id, platform=draft.platform, requester_id=draft.requester_id))


def load_editable(service, context, draft_id):
    draft = service.repository.load(context, draft_id)
    if not draft or context.requester_type != "human":
        raise ValueError("draft_not_found")
    if draft.status in {"created", "cancelled", "blocked"}:
        raise ValueError("draft_read_only")
    return draft


def candidates(service, context, draft_id, *, query="", kind="human", offset=0, limit=50):
    draft = load_editable(service, context, draft_id)
    selected = {(p.kind, p.directory_id) for p in draft.participants}
    if kind == "human":
        rows = [{"kind": "human", "id": p["id"], "displayName": p["displayName"],
                 "description": " / ".join(filter(None, p["roleLabels"])),
                 "search": " ".join(p["aliases"])} for p in service.resolver.candidates(context)]
    else:
        rows = []
        if service.agent_resolver:
            brief = editor_brief(draft)
            for agent in service.agent_resolver.service.directory.snapshot().agents:
                if agent_hard_filter_reason(agent, brief, tenant_id=context.tenant_id,
                        platform=context.platform, requester_id=context.requester_id,
                        requester_permissions=list(context.requester_permissions)) is None:
                    rows.append({"kind": "agent", "id": agent.id, "displayName": agent.display_name,
                                 "description": agent.description, "search": " ".join(c.id for c in agent.capabilities)})
    query = query.strip().casefold()
    rows = [r for r in rows if query in (r["id"] + r["displayName"] + r["description"] + r["search"]).casefold()]
    for row in rows:
        row.pop("search")
        row["selected"] = (row["kind"], row["id"]) in selected
        row["locked"] = row["kind"] == "human" and row["id"] == draft.requester_id
    return {"draft": draft.model_dump(by_alias=True), "items": rows[offset:offset + limit],
            "nextCursor": offset + limit if offset + limit < len(rows) else None, "total": len(rows)}


def command_fingerprint(command):
    payload = command.model_dump(mode="json")
    # Adding an optional command field must not invalidate old replay receipts.
    if not command.requirement_ids and command.action != "withdraw_requirements":
        payload.pop("requirement_ids", None)
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def editor_error_message(code):
    return {
        "draft_revision_conflict": "名单已被另一条消息更新，本次修改未保存。请核对最新名单后重新选择。",
        "operation_id_reused": "该操作编号已用于另一项修改，请重新打开编辑器。",
        "pending_requirement_not_found": "待处理要求已变化，请核对最新卡片后再撤回；其他要求未修改。",
        "pending_directory_changed": "人员身份解析已变化，请先核对当前名单；本次未撤回要求或改变成员。",
        "requester_cannot_be_removed": "发起人不能从建群草稿中移除。",
        "human_not_available": "所选人员不在当前可邀请名录中，请重新选择。",
        "member_not_in_draft": "待移除成员或要求已发生变化，请核对最新名单。",
        "draft_read_only": "这份草稿已结束或不可编辑，请发起新的建群请求。",
        "member_edit_empty": "尚未选择需要添加或移除的成员。",
        "member_edit_invalid_batch": "同一成员不能同时添加和移除，请检查选择。",
        "participant_identity_collision": "人类与 Agent 身份编号发生冲突，请联系管理员核对。",
        "agent_product_limit_exceeded": "Agent 数量超过产品上限 8，请减少选择。",
    }.get(code, code if any('\u4e00' <= char <= '\u9fff' for char in code) else "成员修改暂不可用，请重新打开编辑器后重试。")


def update_members(service, context, raw):
    command = MemberEditorCommand.model_validate(raw)
    fingerprint = command_fingerprint(command)
    if context.message_id != command.operation_id:
        raise ValueError("operation_message_id_mismatch")
    receipt = service.repository.load_receipt(context, command.operation_id)
    if receipt:
        if (receipt.member_edit_receipt or {}).get("fingerprint") != fingerprint:
            raise ValueError("operation_id_reused")
        return receipt
    load_editable(service, context, command.draft_id)
    add = {(p.kind, p.id) for p in command.add}
    remove = {(p.kind, p.id) for p in command.remove}
    if add & remove or len(add) != len(command.add) or len(remove) != len(command.remove):
        raise ValueError("member_edit_invalid_batch")
    if ("human", context.requester_id) in remove:
        raise ValueError("requester_cannot_be_removed")
    if command.action == "align_agent_target" and (add or remove or command.remove_references):
        raise ValueError("member_edit_invalid_batch")
    if command.action == "update_members" and not add and not remove and not command.remove_references:
        raise ValueError("member_edit_empty")
    if command.action == "withdraw_requirements":
        if add or remove or command.remove_references or not command.requirement_ids:
            raise ValueError("member_edit_invalid_batch")
    elif command.requirement_ids:
        raise ValueError("member_edit_invalid_batch")

    def change(prior):
        if not prior or prior.status in {"created", "cancelled", "blocked"}:
            raise ValueError("draft_read_only")
        draft = prior.model_copy(deep=True)
        if command.action == "withdraw_requirements":
            from .participant_recovery import withdraw_items
            draft.pending_requirements = withdraw_items(prior, command.requirement_ids)
            service._resolve(draft, context)
            # A withdrawal is not permission to re-resolve a changed directory.
            identities = lambda items: {(p.kind, p.directory_id, p.invitation_status) for p in items}
            if identities(draft.participants) != identities(prior.participants) or draft.references != prior.references:
                raise ValueError("pending_directory_changed")
            draft.participants = prior.model_copy(deep=True).participants
            draft.revision += 1
            draft.status = "needs_input" if draft.issues else "ready"
            draft.last_related_at = time.time()
            draft.dialogue_state = "active"
            draft.parser_mode = "member_editor"
            draft.routing_trace = {"mode": "member_editor", "semanticCalls": 0}
            draft.source_message_ids = list(dict.fromkeys([*draft.source_message_ids, context.message_id]))[-100:]
            draft.operation_notice = "已撤回指定的待处理要求；名单和其他要求保持不变，尚未建群。"
            draft.member_edit_receipt = {"operationId": command.operation_id, "fingerprint": fingerprint, "applied": True}
            service._questions(draft)
            return draft
        known = {(p.kind, p.directory_id) for p in prior.participants}
        known.update(("agent", identifier) for identifier in prior.selected_agent_ids)
        if not remove.issubset(known) or any(r not in prior.references for r in command.remove_references):
            raise ValueError("member_not_in_draft")
        people = {p["id"] for p in service.resolver.candidates(context)}
        if any(kind == "human" and identifier not in people for kind, identifier in add):
            raise ValueError("human_not_available")
        # Bind resolved references to exact current identities; preserve all
        # unresolved requirements, unless that precise reference was removed.
        references = []
        removed_sources = {reference for person in prior.participants
                           if (person.kind, person.directory_id) in remove
                           for reference in person.source_references}
        for reference in prior.references:
            if reference in command.remove_references or reference in removed_sources:
                continue
            resolved = service.resolver.resolve(reference, context)
            if len(resolved) > 1 and any(("human", p["id"]) in add for p in resolved):
                continue
            if len(resolved) == 1:
                identifier = resolved[0]["id"]
                if ("human", identifier) not in remove:
                    references.append(identifier)
            else:
                references.append(reference)
        references.extend(p.id for p in command.add if p.kind == "human")
        draft.references = list(dict.fromkeys(references))
        if any(kind == "agent" for kind, _ in add | remove) or command.action == "align_agent_target":
            if command.action == "align_agent_target" and draft.agent_selection_mode != "custom":
                raise ValueError("member_edit_invalid_batch")
            ids = [identifier for identifier in prior.selected_agent_ids if ("agent", identifier) not in remove]
            ids = list(dict.fromkeys([*ids, *(p.id for p in command.add if p.kind == "agent")]))
            if len(ids) > 8:
                raise ValueError("agent_product_limit_exceeded")
            brief = editor_brief(draft)
            if ids:
                if not service.agent_resolver:
                    raise ValueError("agent_directory_unavailable")
                _, issue = service.agent_resolver.validate_custom(context, brief, ids)
                if issue:
                    raise ValueError(issue)
            draft.selected_agent_ids = ids
            draft.agent_selection_mode = "custom"
            draft.selected_agent_recommendation_id = None
            draft.manual_agent_brief = brief
            draft.agent_recommendation_error = None
            draft.custom_agent_summary = None
            if command.action == "align_agent_target":
                from .agent_target_policy import remember_target
                remember_target(draft, len(ids), "ordinary", context.message_id)
            draft.agent_policy = "requested" if ids or draft.target_agents else "not_requested"
            from .agent_target_policy import align_ordinary_custom_target
            align_ordinary_custom_target(service, context, draft, manual_edit=True)
        human_ids = {context.requester_id}
        for reference in draft.references:
            people_for_reference = service.resolver.resolve(reference, context)
            if len(people_for_reference) == 1:
                human_ids.add(people_for_reference[0]["id"])
        if human_ids.intersection(draft.selected_agent_ids):
            raise ValueError("participant_identity_collision")
        service._resolve(draft, context)
        draft.revision += 1
        draft.status = "needs_input" if draft.issues else "ready"
        draft.last_related_at = time.time()
        draft.dialogue_state = "active"
        draft.parser_mode = "member_editor"
        draft.routing_trace = {"mode": "member_editor", "semanticCalls": 0}
        draft.source_message_ids = list(dict.fromkeys([*draft.source_message_ids, context.message_id]))[-100:]
        target_changed = draft.target_agents != prior.target_agents
        draft.operation_notice = ("成员修改已保存。仅更新建群草稿，未发送邀请；"
            + (f"普通 Agent 数量需求已按当前名单更新为 {len(draft.selected_agent_ids)}，硬上限保持不变。" if target_changed
               else "硬上限和明确的严格数量要求保持不变。"))
        draft.member_edit_receipt = {"operationId": command.operation_id, "fingerprint": fingerprint, "applied": True}
        service._questions(draft)
        return draft
    result = service.repository.mutate(context, change, draft_id=command.draft_id,
                                       expected_revision=command.expected_revision)
    # Repository replay can win a concurrent race after the first receipt read.
    if (result.member_edit_receipt or {}).get("fingerprint") != fingerprint:
        raise ValueError("operation_id_reused")
    return result
