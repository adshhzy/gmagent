"""Authenticated card callback transport; never accepts authority from IM text.

The host must authenticate the clicking end user before calling these APIs.
An in-process command is passed separately from the public IM event schema.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import hashlib
import json

from fastapi import Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .participant_creation_policy import CARD_CONFIRMATION_NOTICE


class CardConfirmationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    draft_id: str = Field(alias="draftId", min_length=1, max_length=200)
    expected_revision: int = Field(alias="expectedRevision", ge=1, strict=True)
    operation_id: str = Field(alias="operationId", min_length=1, max_length=128, pattern=r".*\S.*")


class LegacyCardConfirmationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    group_key: str = Field(alias="groupKey", min_length=1, max_length=200)
    actor_id: str = Field(alias="actorId", min_length=1, max_length=200)
    expected_revision: int = Field(alias="expectedRevision", ge=1, strict=True)
    operation_id: str = Field(alias="operationId", min_length=1, max_length=128, pattern=r".*\S.*")
    plan_id: str | None = Field(default=None, alias="planId", min_length=1, max_length=200)
    expected_plan_revision: int | None = Field(default=None, alias="expectedPlanRevision", ge=1, strict=True)

    @model_validator(mode="after")
    def plan_binding_pair(self):
        if (self.plan_id is None) != (self.expected_plan_revision is None):
            raise ValueError("card_plan_binding_pair_required")
        return self


@dataclass(frozen=True)
class _TrustedCardConfirmation:
    kind: str
    target_id: str
    expected_revision: int
    operation_id: str
    group_key: str
    actor_id: str
    plan_id: str | None = None
    expected_plan_revision: int | None = None

    def fingerprint(self, context):
        if (context.origin_group_key != self.group_key or context.requester_id != self.actor_id
                or context.requester_type != "human"):
            raise ValueError("card_confirmation_scope_mismatch")
        material = [context.tenant_id, context.platform, self.group_key, self.actor_id,
                    self.kind, self.target_id, self.expected_revision, self.operation_id,
                    self.plan_id, self.expected_plan_revision]
        return hashlib.sha256(json.dumps(material, ensure_ascii=False).encode()).hexdigest()

    def validate_replay(self, response, context):
        receipt = (response.get("analysis") or {}).get("cardConfirmation") or {}
        if receipt.get("requestFingerprint") != self.fingerprint(context):
            raise ValueError("card_confirmation_idempotency_conflict")

    def claim(self, store, context):
        # This namespace is not an IM event receipt. INSERT-if-absent followed
        # by a read fences conflicting concurrent callbacks *before* effects,
        # including the legacy branch which has no participant draft receipt.
        fingerprint = self.fingerprint(context)
        identity = json.dumps([context.tenant_id, context.platform, self.group_key,
            self.actor_id, self.kind, self.operation_id], ensure_ascii=False)
        key = "card-confirm-binding:" + hashlib.sha256(identity.encode()).hexdigest()
        store.save_idempotent_response(key, self.group_key, self.operation_id,
            {"policy": "card_only/1", "requestFingerprint": fingerprint})
        if (store.get_idempotent_response(key) or {}).get("requestFingerprint") != fingerprint:
            raise ValueError("card_confirmation_idempotency_conflict")


def _legacy_session(module, context, command):
    session = module.formation_service.get_session(command.target_id)
    if (session.tenant_id != context.tenant_id or session.platform != context.platform
            or session.origin_group_key != context.origin_group_key
            or session.requester_id != context.requester_id):
        raise ValueError("card_confirmation_scope_mismatch")
    if session.revision != command.expected_revision:
        raise ValueError("draft_revision_conflict")
    if session.is_expired_at():
        raise ValueError("card_confirmation_expired")
    if session.status != "selected":
        raise ValueError("card_confirmation_selection_required")
    return session


def _confirm_legacy_plan(module, context, session, command):
    from .schema import (GroupProvisioningApprovalRequest,
        GroupProvisioningExecutionRequest, GroupProvisioningPlanCreateRequest)
    service = module.provisioning_service
    plan = service.get_plan(command.plan_id) if command.plan_id else service.get_plan_for_session(session.id)
    if command.plan_id and plan.revision != command.expected_plan_revision:
        raise ValueError("card_confirmation_plan_revision_conflict")
    if plan is not None and not command.plan_id and plan.display_name != session.brief.group_name_suggestion:
        raise ValueError("card_confirmation_plan_review_required")
    if plan is None:
        plan = service.create_plan(session.id, GroupProvisioningPlanCreateRequest(
            expected_session_revision=session.revision, actor_id=context.requester_id,
            source_message_id=context.message_id,
            idempotency_key=f"im:{session.id}:{session.revision}:{session.selected_recommendation_id}"))
    approved_session = (plan.adapter_payload.get("approvedInput") or {}).get("session") or {}
    if (plan.session_id != session.id or plan.tenant_id != context.tenant_id
            or plan.platform != context.platform or plan.requester_id != context.requester_id
            or approved_session.get("revision") != session.revision
            or plan.selected_recommendation_id != session.selected_recommendation_id
            or plan.selected_agent_ids != session.selected_agent_ids):
        raise ValueError("card_confirmation_plan_stale")
    # One transition per click. A newly failed execution is returned as failed,
    # never retried automatically by another branch in the same request.
    if plan.status == "pending_approval":
        if plan.required_approval_permission and plan.required_approval_permission not in context.requester_permissions:
            return plan
        return service.approve_plan(plan.id, GroupProvisioningApprovalRequest(
            expected_revision=plan.revision, actor_id=context.requester_id,
            actor_permissions=list(context.requester_permissions),
            source_message_id=context.message_id + ":approve",
            execute_immediately=True, execute_async=module.background_provisioning))
    if plan.status in {"approved", "failed", "needs_reconciliation"}:
        request = GroupProvisioningExecutionRequest(expected_revision=plan.revision,
            actor_id=context.requester_id, actor_permissions=list(context.requester_permissions),
            source_message_id=context.message_id + ":execute")
        if plan.status == "needs_reconciliation":
            return service.reconcile_plan(plan.id, request)
        if module.background_provisioning:
            return service.enqueue_plan(plan.id, request)
        return service.execute_plan(plan.id, request)
    return plan


def dispatch_card_confirmation(module, context, command):
    if type(command) is not _TrustedCardConfirmation:
        raise ValueError("trusted_card_confirmation_required")
    fingerprint = command.fingerprint(context)
    if command.kind == "participant":
        if module.participant_service is None:
            raise ValueError("participant_module_disabled")
        draft = module.participant_service.confirm_from_card(context,
            draft_id=command.target_id, expected_revision=command.expected_revision,
            operation_id=command.operation_id)
        result = module._participant_result(draft)
        gate = draft.routing_trace.get("creationGate") or {}
        created = gate.get("status") == "created" and bool(draft.group_key)
        applied = created or gate.get("status") == "registration_pending"
        code = "created" if created else gate.get("reason") or gate.get("status") or "draft_not_ready"
    elif command.kind == "legacy":
        session = _legacy_session(module, context, command)
        plan = _confirm_legacy_plan(module, context, session, command)
        result = module._provisioning_result(context, plan=plan, session=session,
            content=module.provisioning_service.render_plan_message(plan),
            reason_codes=(f"group_provisioning_{plan.status}", "card_confirmation_authorized"))
        created = plan.status == "active"
        applied = plan.status in {"active", "queued", "provisioning", "approved", "pending_approval"}
        code = plan.status
    else:
        raise ValueError("card_confirmation_kind_invalid")
    receipt = {"policy": "card_only/1", "applied": applied, "created": created,
        "code": code, "message": result.content, "operationId": command.operation_id,
        "requestFingerprint": fingerprint, "targetId": command.target_id,
        "expectedRevision": command.expected_revision, "authorizationSource": "card_callback"}
    return replace(result, compatibility_payload={**result.compatibility_payload, "cardConfirmation": receipt})


def reject_direct_creation():
    raise HTTPException(409, detail={"code": "card_confirmation_required", "message": CARD_CONFIRMATION_NOTICE})


def install_card_confirmation_routes(router, core, authentication, context_factory):
    async def confirm(command):
        from ..integration_store import FormationRevisionConflictError, ProvisioningRevisionConflictError
        from .provisioning import ProvisioningApprovalRequiredError, ProvisioningAuthorizationError, ProvisioningStateError
        try:
            await core.refresh_runtime_if_shared(command.group_key)
            _, event, context = context_factory(command.group_key, command.actor_id, require_participants=False)
            command.fingerprint(context)
            # Actor is read from the current source group; callers cannot inject
            # sender permissions, member lists or a different source tenant.
            event = event.model_copy(deep=True)
            event.event_id = f"card-confirm:{command.kind}:{command.actor_id}:{command.operation_id}"
            event.message_id = f"{command.kind}-card-confirm:{command.operation_id}"
            event.content.text = "已在卡片上点击确认建群"
            event.content.metadata = {}
            response = await core.ingest_group_formation_event(event, _card_confirmation=command)
            receipt = (response.get("analysis") or {}).get("cardConfirmation") or {}
            if not receipt.get("applied"):
                raise HTTPException(409, detail={"code": receipt.get("code") or "card_confirmation_not_applied",
                    "message": receipt.get("message") or CARD_CONFIRMATION_NOTICE,
                    "groupDraft": (response.get("analysis") or {}).get("groupDraft")})
            return response
        except KeyError:
            raise HTTPException(404, detail="card_confirmation_target_not_found") from None
        except (ValueError, FormationRevisionConflictError, ProvisioningRevisionConflictError,
                ProvisioningApprovalRequiredError, ProvisioningAuthorizationError, ProvisioningStateError) as exc:
            raise HTTPException(409, detail={"code": str(exc), "message": "卡片已变化或暂时不可执行，请查看最新卡片后重试。"}) from None

    @router.post("/special-scenarios/group-formation/drafts/{draft_id}/confirm-card", dependencies=[Depends(authentication)])
    async def confirm_participant_card(draft_id: str, request: CardConfirmationRequest,
            group_key: str = Query(alias="groupKey"), requester_id: str = Query(alias="requesterId")):
        if draft_id != request.draft_id:
            raise HTTPException(409, detail="draft_id_mismatch")
        return await confirm(_TrustedCardConfirmation("participant", draft_id, request.expected_revision,
            request.operation_id, group_key, requester_id))

    @router.post("/group-formations/{session_id}/confirm-card", dependencies=[Depends(authentication)])
    async def confirm_legacy_card(session_id: str, request: LegacyCardConfirmationRequest):
        return await confirm(_TrustedCardConfirmation("legacy", session_id, request.expected_revision,
            request.operation_id, request.group_key, request.actor_id, request.plan_id, request.expected_plan_revision))
