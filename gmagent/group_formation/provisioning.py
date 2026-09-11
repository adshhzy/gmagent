from __future__ import annotations

import copy
import hashlib
import os
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from threading import RLock
from typing import Any, Callable, Protocol

from ..integration_store import ProvisioningRevisionConflictError
from ..storage import IntegrationStorage
from .schema import (
    DirectoryAgent,
    GroupFormationSession,
    GroupProvisioningApprovalRequest,
    GroupProvisioningExecutionRequest,
    GroupProvisioningMutationRequest,
    GroupProvisioningPlan,
    GroupProvisioningPlanCreateRequest,
    GroupProvisioningPlanEnvelope,
    ProvisioningStep,
)
from .recommender import agent_hard_filter_reason, _capability_match_score
from .service import FormationAuthorizationError, GroupFormationService


HIGH_RISK_APPROVAL_PERMISSION = "group_formation.approve_high_risk"
PROVISIONING_ADMIN_PERMISSION = "group_formation.provisioning_admin"


def _now() -> str:
    return datetime.now(UTC).isoformat()


@dataclass(frozen=True)
class ExternalGroup:
    external_group_id: str
    metadata: dict[str, Any]


@dataclass(frozen=True)
class ProvisioningOperationLookup:
    """Authoritative adapter reconciliation; unknown never permits a blind retry.

    ``not_applied`` must also guarantee the old operation is no longer in flight.
    Adapters may declare ``idempotent_steps`` only if concurrent retries with the
    same key produce one effect, including retries across process restarts.
    """

    status: str  # applied | not_applied | unknown
    result: ExternalGroup | dict[str, Any] | None = None


class GroupProvisioningAdapter(Protocol):
    name: str
    mode: str

    def create_group(
        self,
        plan: GroupProvisioningPlan,
        *,
        idempotency_key: str,
    ) -> ExternalGroup: ...

    def add_agents(
        self,
        external_group_id: str,
        agents: list[DirectoryAgent],
        *,
        idempotency_key: str,
    ) -> dict[str, Any]: ...

    def send_welcome(
        self,
        external_group_id: str,
        content: str,
        *,
        idempotency_key: str,
    ) -> dict[str, Any]: ...

    def delete_group(
        self,
        external_group_id: str,
        *,
        idempotency_key: str,
    ) -> dict[str, Any]: ...


class MockGroupProvisioningAdapter:
    """Deterministic, idempotent adapter used until a real IM adapter is injected."""

    name = "local-mock"
    mode = "mock"
    idempotent_steps = frozenset({
        "create_external_group", "add_agents", "send_welcome", "compensate_external_group",
    })

    def __init__(
        self, *, fail_step: str | None = None, store: IntegrationStorage | None = None,
    ) -> None:
        self.fail_step = fail_step
        self.store = store
        self._lock = RLock()
        self._groups: dict[str, dict[str, Any]] = {}

    def create_group(
        self,
        plan: GroupProvisioningPlan,
        *,
        idempotency_key: str,
    ) -> ExternalGroup:
        self._maybe_fail("create_external_group")
        external_id = "mockgrp_" + hashlib.sha256(
            (plan.id + str(plan.adapter_payload.get("execution", {}).get("generation", 0))).encode("utf-8")
        ).hexdigest()[:16]
        if self.store is not None:
            result = self.store.apply_provisioning_mock_operation(
                "create_external_group", external_id, idempotency_key=idempotency_key,
                payload={"displayName": plan.display_name},
            )
            return ExternalGroup(result["externalGroupId"], result)
        with self._lock:
            existing = self._groups.get(external_id)
            if existing is None or existing.get("deleted"):
                self._groups[external_id] = {
                    "id": external_id,
                    "displayName": plan.display_name,
                    "agents": [],
                    "messages": [],
                    "idempotencyKey": idempotency_key,
                    "deleted": False,
                }
        return ExternalGroup(
            external_group_id=external_id,
            metadata={"mock": True, "displayName": plan.display_name},
        )

    def add_agents(
        self,
        external_group_id: str,
        agents: list[DirectoryAgent],
        *,
        idempotency_key: str,
    ) -> dict[str, Any]:
        self._maybe_fail("add_agents")
        if self.store is not None:
            return self.store.apply_provisioning_mock_operation(
                "add_agents", external_group_id, idempotency_key=idempotency_key,
                payload={"agentIds": [item.id for item in agents]},
            )
        with self._lock:
            group = self._require_group(external_group_id)
            group["agents"] = [item.id for item in agents]
            group["agentIdempotencyKey"] = idempotency_key
        return {"addedAgentIds": [item.id for item in agents]}

    def send_welcome(
        self,
        external_group_id: str,
        content: str,
        *,
        idempotency_key: str,
    ) -> dict[str, Any]:
        self._maybe_fail("send_welcome")
        if self.store is not None:
            return self.store.apply_provisioning_mock_operation(
                "send_welcome", external_group_id, idempotency_key=idempotency_key,
                payload={"content": content},
            )
        with self._lock:
            group = self._require_group(external_group_id)
            if not any(
                item.get("idempotencyKey") == idempotency_key
                for item in group["messages"]
            ):
                group["messages"].append({
                    "content": content,
                    "idempotencyKey": idempotency_key,
                })
        return {"sent": True}

    def delete_group(
        self,
        external_group_id: str,
        *,
        idempotency_key: str,
    ) -> dict[str, Any]:
        self._maybe_fail("compensate_external_group")
        if self.store is not None:
            return self.store.apply_provisioning_mock_operation(
                "compensate_external_group", external_group_id,
                idempotency_key=idempotency_key, payload={},
            )
        with self._lock:
            group = self._groups.get(external_group_id)
            if group is not None:
                group["deleted"] = True
                group["deleteIdempotencyKey"] = idempotency_key
        return {"deleted": group is not None}

    def inspect_group(self, external_group_id: str) -> dict[str, Any] | None:
        if self.store is not None:
            return self.store.load_provisioning_mock_group(external_group_id)
        with self._lock:
            item = self._groups.get(external_group_id)
            return copy.deepcopy(item) if item is not None else None

    def lookup_operation(
        self, plan: GroupProvisioningPlan, step: str, *, idempotency_key: str,
    ) -> ProvisioningOperationLookup:
        if self.store is None:
            return ProvisioningOperationLookup("unknown")
        result = self.store.load_provisioning_mock_receipt(idempotency_key)
        if result is None:
            # A concurrent old worker may still be applying it; idempotent_steps
            # explicitly permits a safe same-key retry of this mock operation.
            return ProvisioningOperationLookup("unknown")
        if step == "create_external_group":
            return ProvisioningOperationLookup("applied", ExternalGroup(
                result["externalGroupId"], result,
            ))
        return ProvisioningOperationLookup("applied", result)

    def _require_group(self, external_group_id: str) -> dict[str, Any]:
        group = self._groups.get(external_group_id)
        if group is None or group.get("deleted"):
            raise ProvisioningAdapterError("external_group_not_available")
        return group

    def _maybe_fail(self, step: str) -> None:
        if self.fail_step == step:
            raise ProvisioningAdapterError(f"mock_failure:{step}")


GroupRegistrar = Callable[
    [GroupProvisioningPlan, list[DirectoryAgent], str],
    dict[str, Any],
]


class GroupProvisioningService:
    def __init__(
        self,
        formation_service: GroupFormationService,
        store: IntegrationStorage,
        adapter: GroupProvisioningAdapter,
        *,
        group_registrar: GroupRegistrar | None = None,
        registrar_idempotent: bool = False,
    ) -> None:
        self.formation_service = formation_service
        self.store = store
        self.adapter = adapter
        self.group_registrar = group_registrar
        self.registrar_idempotent = registrar_idempotent

    def create_plan(
        self,
        session_id: str,
        request: GroupProvisioningPlanCreateRequest | dict[str, Any],
    ) -> GroupProvisioningPlan:
        normalized = (
            request
            if isinstance(request, GroupProvisioningPlanCreateRequest)
            else GroupProvisioningPlanCreateRequest.model_validate(request)
        )
        session = self._selected_session(
            session_id,
            expected_revision=normalized.expected_session_revision,
            actor_id=normalized.actor_id,
        )
        key = normalized.idempotency_key or (
            f"{session.id}:{session.revision}:"
            f"{session.selected_recommendation_id}"
        )
        existing = self.store.find_group_provisioning_plan(
            session_id=session.id,
            idempotency_key=key,
        )
        if existing is not None:
            plan = GroupProvisioningPlan.model_validate(existing)
            self._authorize_plan(plan, normalized.actor_id, [])
            return plan
        agents = self._selected_agents(session)
        risk_reasons = self._risk_reasons(session, agents)
        now = _now()
        plan = GroupProvisioningPlan(
            id=f"gfp_{uuid.uuid4().hex}",
            session_id=session.id,
            tenant_id=session.tenant_id,
            platform=session.platform,
            requester_id=session.requester_id,
            status="pending_approval",
            revision=1,
            selected_recommendation_id=str(session.selected_recommendation_id),
            selected_agent_ids=list(session.selected_agent_ids),
            display_name=(
                normalized.display_name or session.brief.group_name_suggestion
            ),
            idempotency_key=key,
            source_message_id=normalized.source_message_id,
            high_risk=bool(risk_reasons),
            risk_reasons=risk_reasons,
            required_approval_permission=(
                HIGH_RISK_APPROVAL_PERMISSION if risk_reasons else None
            ),
            adapter_name=self.adapter.name,
            adapter_mode=self.adapter.mode,
            adapter_payload={
                "approvedInput": {
                    "schemaVersion": "1.0",
                    "session": session.model_dump(mode="json"),
                    "agentPolicies": {
                        agent.id: {
                            "riskReasons": self._risk_reasons(session, [agent]),
                            "requiredPermissions": list(agent.required_permissions),
                        }
                        for agent in agents
                    },
                },
            },
            steps=self._initial_steps(),
            created_at=now,
            updated_at=now,
        )
        persisted = self.store.create_group_provisioning_plan(
            self._plan_record(plan),
            self._event_record(
                plan,
                event_type="plan_created",
                actor_id=normalized.actor_id,
                source_message_id=normalized.source_message_id,
                payload={
                    "sessionRevision": session.revision,
                    "riskReasons": risk_reasons,
                },
            ),
        )
        result = GroupProvisioningPlan.model_validate(persisted)
        self._authorize_plan(result, normalized.actor_id, [])
        return result

    def get_plan(
        self,
        plan_id: str,
        *,
        include_history: bool = False,
    ) -> GroupProvisioningPlan | GroupProvisioningPlanEnvelope:
        plan = self._load_plan(plan_id)
        if not include_history:
            return plan
        return GroupProvisioningPlanEnvelope(
            plan=plan,
            events=self.store.list_group_provisioning_events(plan_id),
        )

    def get_plan_for_session(
        self,
        session_id: str,
    ) -> GroupProvisioningPlan | None:
        record = self.store.find_group_provisioning_plan(session_id=session_id)
        return GroupProvisioningPlan.model_validate(record) if record else None

    def approve_plan(
        self,
        plan_id: str,
        request: GroupProvisioningApprovalRequest | dict[str, Any],
    ) -> GroupProvisioningPlan:
        normalized = (
            request
            if isinstance(request, GroupProvisioningApprovalRequest)
            else GroupProvisioningApprovalRequest.model_validate(request)
        )
        existing = self._find_event_result(
            plan_id,
            normalized.source_message_id,
            actor_id=normalized.actor_id,
            actor_permissions=normalized.actor_permissions,
        )
        if existing is not None:
            if existing.status == "approved" and normalized.execute_immediately:
                execute = self.enqueue_plan if normalized.execute_async else self.execute_plan
                return execute(plan_id, GroupProvisioningExecutionRequest(
                    expected_revision=existing.revision, actor_id=normalized.actor_id,
                    actor_permissions=normalized.actor_permissions,
                ))
            return existing
        plan = self._load_for_mutation(
            plan_id,
            expected_revision=normalized.expected_revision,
            actor_id=normalized.actor_id,
            actor_permissions=normalized.actor_permissions,
        )
        if plan.status != "pending_approval":
            raise ProvisioningStateError(plan.status, "approve")
        self._selected_agents_for_plan(plan)
        if (
            plan.required_approval_permission
            and plan.required_approval_permission not in normalized.actor_permissions
        ):
            raise ProvisioningApprovalRequiredError(
                plan.required_approval_permission
            )
        updated = plan.model_copy(deep=True)
        updated.revision += 1
        updated.status = "approved"
        updated.approved_by = normalized.actor_id
        updated.approved_at = _now()
        updated.updated_at = updated.approved_at
        approved = self._write(
            plan,
            updated,
            event_type="plan_approved",
            actor_id=normalized.actor_id,
            source_message_id=normalized.source_message_id,
            payload={"highRisk": plan.high_risk},
        )
        if not normalized.execute_immediately:
            return approved
        execute = self.enqueue_plan if normalized.execute_async else self.execute_plan
        return execute(
            plan_id,
            GroupProvisioningExecutionRequest(
                expected_revision=approved.revision,
                actor_id=normalized.actor_id,
                actor_permissions=normalized.actor_permissions,
            ),
        )

    def enqueue_plan(
        self, plan_id: str, request: GroupProvisioningExecutionRequest | dict[str, Any],
    ) -> GroupProvisioningPlan:
        normalized = (request if isinstance(request, GroupProvisioningExecutionRequest)
                      else GroupProvisioningExecutionRequest.model_validate(request))
        existing = self._find_event_result(
            plan_id, normalized.source_message_id, actor_id=normalized.actor_id,
            actor_permissions=normalized.actor_permissions,
        )
        if existing is not None:
            return existing
        plan = self._load_plan(plan_id)
        self._authorize_plan(plan, normalized.actor_id, normalized.actor_permissions)
        if plan.status in {"queued", "provisioning", "active"}:
            return plan
        if plan.revision != normalized.expected_revision:
            raise ProvisioningRevisionConflictError(plan.id, normalized.expected_revision, plan.revision)
        if plan.status not in {"approved", "failed"} or not plan.approved_by:
            raise ProvisioningStateError(plan.status, "enqueue")
        job = self.store.load_group_provisioning_job(plan.id)
        if job and job["status"] != "completed":
            return plan  # Terminal notification is still being delivered.
        execution = plan.adapter_payload.get("execution", {})
        if execution.get("failureKind") in {"unknown_outcome", "compensation_failed"}:
            raise ProvisioningStateError(plan.status, "reconciliation_required")
        self._selected_agents_for_plan(plan)
        updated = plan.model_copy(deep=True)
        compensation = self._step(updated, "compensate_external_group")
        if compensation.status == "succeeded":
            self._reset_execution_steps(updated)
            updated.external_group_id = None
            updated.group_key = None
            updated.adapter_payload["execution"] = {
                "generation": int(execution.get("generation", 0)) + 1,
            }
        elif compensation.status == "failed":
            raise ProvisioningStateError(plan.status, "reconciliation_required")
        updated.revision += 1
        updated.status = "queued"
        updated.last_error = None
        updated.completed_at = None
        updated.updated_at = _now()
        persisted = self.store.update_group_provisioning_plan(
            plan=self._plan_record(updated), expected_revision=plan.revision, enqueue_job=True,
            event=self._event_record(updated, event_type="provisioning_queued",
                actor_id=normalized.actor_id, source_message_id=normalized.source_message_id,
                payload={}),
        )
        return GroupProvisioningPlan.model_validate(persisted)

    def _selected_agents_for_plan(self, plan: GroupProvisioningPlan) -> list[DirectoryAgent]:
        agents = self._agents_by_ids(plan.selected_agent_ids)
        session = self.get_plan_session_snapshot(plan)
        self._validate_selected_agents(session, agents)
        policies = plan.adapter_payload["approvedInput"]["agentPolicies"]
        for agent in agents:
            policy = policies.get(agent.id)
            if not isinstance(policy, dict):
                raise ProvisioningStateError(plan.status, "approved_agent_policy_missing_requires_new_plan")
            if not set(self._risk_reasons(session, [agent])).issubset(set(policy.get("riskReasons", []))):
                raise ProvisioningStateError(plan.status, f"agent_risk_increased_requires_new_plan:{agent.id}")
            if not set(agent.required_permissions).issubset(set(policy.get("requiredPermissions", []))):
                raise ProvisioningStateError(plan.status, f"agent_permissions_increased_requires_new_plan:{agent.id}")
        return agents

    @staticmethod
    def get_plan_session_snapshot(plan: GroupProvisioningPlan) -> GroupFormationSession:
        """The exact selected input authorized by this plan, never latest session.

        Legacy plans have no proof of their original requirements. They must be
        recreated; guessing from a mutable session could widen authorization.
        """
        approved = plan.adapter_payload.get("approvedInput")
        if not isinstance(approved, dict) or approved.get("schemaVersion") != "1.0":
            raise ProvisioningStateError(plan.status, "approved_input_snapshot_missing_requires_new_plan")
        try:
            session = GroupFormationSession.model_validate(approved.get("session"))
        except (ValueError, TypeError) as exc:
            raise ProvisioningStateError(plan.status, "approved_input_snapshot_invalid_requires_new_plan") from exc
        if (session.id != plan.session_id or session.tenant_id != plan.tenant_id
                or session.platform != plan.platform or session.requester_id != plan.requester_id
                or session.selected_recommendation_id != plan.selected_recommendation_id
                or session.selected_agent_ids != plan.selected_agent_ids
                or not isinstance(approved.get("agentPolicies"), dict)):
            raise ProvisioningStateError(plan.status, "approved_input_snapshot_mismatch_requires_new_plan")
        return session

    def reconcile_plan(
        self, plan_id: str, request: GroupProvisioningExecutionRequest | dict[str, Any],
    ) -> GroupProvisioningPlan:
        """Queue adapter-led verification, never trust a caller-supplied outcome."""
        normalized = (request if isinstance(request, GroupProvisioningExecutionRequest)
                      else GroupProvisioningExecutionRequest.model_validate(request))
        existing = self._find_event_result(
            plan_id, normalized.source_message_id, actor_id=normalized.actor_id,
            actor_permissions=normalized.actor_permissions,
        )
        if existing is not None:
            return existing
        plan = self._load_for_mutation(plan_id, expected_revision=normalized.expected_revision,
            actor_id=normalized.actor_id, actor_permissions=normalized.actor_permissions)
        if plan.status != "needs_reconciliation":
            raise ProvisioningStateError(plan.status, "reconcile")
        job = self.store.load_group_provisioning_job(plan.id)
        if job and job["status"] != "completed":
            raise ProvisioningStateError(plan.status, "durable_notification_pending")
        updated = plan.model_copy(deep=True)
        execution = updated.adapter_payload.setdefault("execution", {})
        execution["phase"] = execution.get("resumePhase", "executing")
        execution["reconcileOnly"] = True
        updated.status = "queued"
        updated.completed_at = None
        updated.revision += 1
        updated.updated_at = _now()
        record = self.store.update_group_provisioning_plan(
            plan=self._plan_record(updated), expected_revision=plan.revision, enqueue_job=True,
            event=self._event_record(updated, event_type="provisioning_reconciliation_queued",
                actor_id=normalized.actor_id, source_message_id=normalized.source_message_id, payload={}),
        )
        return GroupProvisioningPlan.model_validate(record)

    def execute_plan(
        self,
        plan_id: str,
        request: GroupProvisioningExecutionRequest | dict[str, Any],
    ) -> GroupProvisioningPlan:
        normalized = (
            request
            if isinstance(request, GroupProvisioningExecutionRequest)
            else GroupProvisioningExecutionRequest.model_validate(request)
        )
        existing = self._find_event_result(
            plan_id,
            normalized.source_message_id,
            actor_id=normalized.actor_id,
            actor_permissions=normalized.actor_permissions,
        )
        if existing is not None:
            return existing
        plan = self._load_for_mutation(
            plan_id,
            expected_revision=normalized.expected_revision,
            actor_id=normalized.actor_id,
            actor_permissions=normalized.actor_permissions,
        )
        if plan.status not in {"approved", "failed"}:
            raise ProvisioningStateError(plan.status, "execute")
        if (plan.adapter_payload.get("execution", {}).get("failureKind")
                in {"unknown_outcome", "compensation_failed"}
                or self._step(plan, "compensate_external_group").status == "failed"):
            raise ProvisioningStateError(plan.status, "reconciliation_required")
        job = self.store.load_group_provisioning_job(plan.id)
        if job and job["status"] != "completed":
            raise ProvisioningStateError(plan.status, "durable_execution_pending")
        if plan.approved_by is None:
            raise ProvisioningStateError(plan.status, "approval_missing")
        agents = self._selected_agents_for_plan(plan)
        current = plan.model_copy(deep=True)
        current.revision += 1
        current.status = "provisioning"
        current.attempts += 1
        current.last_error = None
        current.updated_at = _now()
        if self._step(current, "compensate_external_group").status == "succeeded":
            execution = current.adapter_payload.setdefault("execution", {})
            execution["generation"] = int(execution.get("generation", 0)) + 1
            current.external_group_id = None
            current.group_key = None
        self._reset_execution_steps(current)
        self._start_step(current, "create_external_group")
        current = self._write(
            plan,
            current,
            event_type="provisioning_started",
            actor_id=normalized.actor_id,
            source_message_id=normalized.source_message_id,
            payload={"attempt": current.attempts},
        )
        try:
            external = self.adapter.create_group(
                current,
                idempotency_key=self._step_key(current, "create_external_group"),
            )
            current.external_group_id = external.external_group_id
            current.adapter_payload["external"] = external.metadata
            current = self._complete_and_start_next(
                current,
                completed="create_external_group",
                next_step="add_agents",
                detail={"externalGroupId": external.external_group_id},
            )

            agents = self._selected_agents_for_plan(current)
            add_result = self.adapter.add_agents(
                external.external_group_id,
                agents,
                idempotency_key=self._step_key(current, "add_agents"),
            )
            current = self._complete_and_start_next(
                current,
                completed="add_agents",
                next_step="send_welcome",
                detail=add_result,
            )

            agents = self._selected_agents_for_plan(current)
            welcome_result = self.adapter.send_welcome(
                external.external_group_id,
                self._welcome_message(current, agents),
                idempotency_key=self._step_key(current, "send_welcome"),
            )
            current = self._complete_and_start_next(
                current,
                completed="send_welcome",
                next_step="register_runtime_group",
                detail=welcome_result,
            )

            agents = self._selected_agents_for_plan(current)
            registration = (
                self.group_registrar(current, agents, external.external_group_id)
                if self.group_registrar is not None
                else {}
            )
            current.group_key = (
                str(registration.get("groupKey"))
                if registration.get("groupKey")
                else None
            )
            current.adapter_payload["registration"] = registration
            self._finish_step(
                current,
                "register_runtime_group",
                detail=registration,
            )
            current.status = "active"
            current.completed_at = _now()
            current.updated_at = current.completed_at
            current.revision += 1
            return self._write(
                self._load_plan(current.id),
                current,
                event_type="provisioning_completed",
                actor_id=normalized.actor_id,
                source_message_id=None,
                payload={
                    "externalGroupId": current.external_group_id,
                    "groupKey": current.group_key,
                },
            )
        except Exception as exc:
            if not isinstance(exc, ProvisioningAdapterError) or exc.outcome_unknown:
                # The compatibility synchronous API must not destroy a group
                # merely because a response was lost. The durable reconciliation
                # endpoint can resume this persisted running step later.
                prior = self._load_plan(current.id)
                current.revision = prior.revision + 1
                current.status = "needs_reconciliation"
                current.last_error = f"{type(exc).__name__}: {exc}"[:2000]
                current.updated_at = _now()
                current.adapter_payload.setdefault("execution", {}).update({
                    "phase": "paused", "resumePhase": "executing",
                    "failureKind": "unknown_outcome",
                })
                return self._write(prior, current,
                    event_type="provisioning_reconciliation_required",
                    actor_id=normalized.actor_id, source_message_id=None,
                    payload={"error": current.last_error})
            return self._fail_and_compensate(
                current,
                exc,
                actor_id=normalized.actor_id,
            )

    def cancel_plan(
        self,
        plan_id: str,
        request: GroupProvisioningMutationRequest | dict[str, Any],
    ) -> GroupProvisioningPlan:
        normalized = (
            request
            if isinstance(request, GroupProvisioningMutationRequest)
            else GroupProvisioningMutationRequest.model_validate(request)
        )
        existing = self._find_event_result(
            plan_id,
            normalized.source_message_id,
            actor_id=normalized.actor_id,
            actor_permissions=normalized.actor_permissions,
        )
        if existing is not None:
            return existing
        plan = self._load_for_mutation(
            plan_id,
            expected_revision=normalized.expected_revision,
            actor_id=normalized.actor_id,
            actor_permissions=normalized.actor_permissions,
        )
        if plan.status not in {"pending_approval", "approved", "failed"}:
            raise ProvisioningStateError(plan.status, "cancel")
        updated = plan.model_copy(deep=True)
        updated.revision += 1
        updated.status = "cancelled"
        updated.updated_at = _now()
        return self._write(
            plan,
            updated,
            event_type="plan_cancelled",
            actor_id=normalized.actor_id,
            source_message_id=normalized.source_message_id,
            payload={"reason": normalized.reason},
        )

    def confirm_session(
        self,
        session: GroupFormationSession,
        *,
        actor_id: str,
        actor_permissions: list[str],
        source_message_id: str | None,
        enqueue: bool = False,
    ) -> GroupProvisioningPlan:
        plan = self.create_plan(
            session.id,
            GroupProvisioningPlanCreateRequest(
                expected_session_revision=session.revision,
                actor_id=actor_id,
                source_message_id=source_message_id,
                idempotency_key=(
                    f"im:{session.id}:{session.revision}:"
                    f"{session.selected_recommendation_id}"
                ),
            ),
        )
        if plan.status == "approved" and enqueue:
            return self.enqueue_plan(plan.id, GroupProvisioningExecutionRequest(
                expected_revision=plan.revision, actor_id=actor_id,
                actor_permissions=actor_permissions,
            ))
        if plan.status != "pending_approval":
            return plan
        if (
            plan.required_approval_permission
            and plan.required_approval_permission not in actor_permissions
        ):
            return plan
        approve_source = (
            f"{source_message_id}:approve"[:300]
            if source_message_id
            else None
        )
        return self.approve_plan(
            plan.id,
            GroupProvisioningApprovalRequest(
                expected_revision=plan.revision,
                actor_id=actor_id,
                actor_permissions=actor_permissions,
                source_message_id=approve_source,
                execute_immediately=True,
                execute_async=enqueue,
            ),
        )

    @staticmethod
    def render_plan_message(plan: GroupProvisioningPlan) -> str:
        if plan.status == "pending_approval":
            permission = (
                f"，需要具备 {plan.required_approval_permission} 的审批人确认"
                if plan.required_approval_permission
                else "，等待发起人确认"
            )
            risks = "、".join(plan.risk_reasons) or "无额外高风险项"
            return f"建群计划已生成{permission}。风险检查：{risks}。计划号：{plan.id}。"
        if plan.status == "active":
            return (
                f"Agent 群已创建：{plan.display_name}。"
                f"外部群 ID：{plan.external_group_id}，内部群标识：{plan.group_key}。"
            )
        if plan.status == "failed":
            compensation = GroupProvisioningService._step(plan, "compensate_external_group")
            detail = {
                "succeeded": "已成功撤销创建的外部群",
                "failed": "外部群撤销失败，需要人工核对后处理",
                "skipped": "尚未创建外部群，无需撤销",
            }.get(compensation.status, "保留已完成步骤")
            return (
                f"建群失败，{detail}。计划号：{plan.id}；"
                f"错误：{plan.last_error or 'unknown'}。"
            )
        if plan.status == "needs_reconciliation":
            return (f"建群执行结果尚未确认，已暂停后续操作，需要核对外部平台。"
                    f"计划号：{plan.id}；错误：{plan.last_error or 'unknown'}。")
        if plan.status in {"queued", "provisioning"}:
            return f"建群请求已受理，正在后台创建群组，完成后会更新结果。计划号：{plan.id}。"
        if plan.status == "cancelled":
            return f"建群计划 {plan.id} 已取消。"
        return f"建群计划 {plan.id} 当前状态：{plan.status}。"

    def _complete_and_start_next(
        self,
        plan: GroupProvisioningPlan,
        *,
        completed: str,
        next_step: str,
        detail: dict[str, Any],
    ) -> GroupProvisioningPlan:
        prior = self._load_plan(plan.id)
        updated = plan.model_copy(deep=True)
        self._finish_step(updated, completed, detail=detail)
        self._start_step(updated, next_step)
        updated.revision = prior.revision + 1
        updated.updated_at = _now()
        return self._write(
            prior,
            updated,
            event_type="provisioning_step_completed",
            actor_id="system",
            source_message_id=None,
            payload={"completedStep": completed, "nextStep": next_step},
        )

    def _fail_and_compensate(
        self,
        plan: GroupProvisioningPlan,
        exc: Exception,
        *,
        actor_id: str,
    ) -> GroupProvisioningPlan:
        error = f"{type(exc).__name__}: {exc}"[:2000]
        prior = self._load_plan(plan.id)
        updated = plan.model_copy(deep=True)
        running = next(
            (item for item in updated.steps if item.status == "running"),
            None,
        )
        if running is not None:
            running.status = "failed"
            running.completed_at = _now()
            running.error = error[:1000]
        compensation = self._step(updated, "compensate_external_group")
        if updated.external_group_id:
            compensation.status = "running"
            compensation.attempt += 1
            compensation.started_at = _now()
        else:
            compensation.status = "skipped"
            compensation.completed_at = _now()
        updated.revision = prior.revision + 1
        updated.updated_at = _now()
        updated.last_error = error
        current = self._write(
            prior,
            updated,
            event_type="provisioning_failed",
            actor_id=actor_id,
            source_message_id=None,
            payload={"error": error},
        )
        compensation_error: str | None = None
        compensation_unknown = False
        if current.external_group_id:
            try:
                detail = self.adapter.delete_group(
                    current.external_group_id,
                    idempotency_key=self._step_key(
                        current,
                        "compensate_external_group",
                    ),
                )
                self._finish_step(
                    current,
                    "compensate_external_group",
                    detail=detail,
                )
            except Exception as compensation_exc:
                compensation_unknown = (
                    not isinstance(compensation_exc, ProvisioningAdapterError)
                    or compensation_exc.outcome_unknown
                )
                compensation_error = (
                    f"{type(compensation_exc).__name__}: {compensation_exc}"
                )[:1000]
                step = self._step(current, "compensate_external_group")
                step.status = "running" if compensation_unknown else "failed"
                step.completed_at = _now()
                step.error = compensation_error
        prior = self._load_plan(current.id)
        current.revision = prior.revision + 1
        current.status = "needs_reconciliation" if compensation_unknown else "failed"
        current.updated_at = _now()
        if compensation_error:
            current.last_error = f"{error}; compensation={compensation_error}"[:2000]
            current.adapter_payload.setdefault("execution", {}).update({
                "phase": "paused" if compensation_unknown else "completed",
                "resumePhase": "compensating",
                "failureKind": "unknown_outcome" if compensation_unknown else "compensation_failed",
            })
        return self._write(
            prior,
            current,
            event_type="compensation_completed",
            actor_id="system",
            source_message_id=None,
            payload={"compensationError": compensation_error},
        )

    def _selected_session(
        self,
        session_id: str,
        *,
        expected_revision: int,
        actor_id: str,
    ) -> GroupFormationSession:
        result = self.formation_service.get_session(session_id)
        if not isinstance(result, GroupFormationSession):
            result = result.session
        if result.requester_id != actor_id:
            raise FormationAuthorizationError(actor_id)
        if result.revision != expected_revision:
            raise ProvisioningRevisionConflictError(
                result.id,
                expected_revision,
                result.revision,
            )
        if result.status != "selected" or not result.selected_agent_ids:
            raise ProvisioningStateError(result.status, "create_plan")
        return result

    def _selected_agents(
        self,
        session: GroupFormationSession,
    ) -> list[DirectoryAgent]:
        agents = self._agents_by_ids(session.selected_agent_ids)
        self._validate_selected_agents(session, agents)
        return agents

    @staticmethod
    def _validate_selected_agents(
        session: GroupFormationSession,
        agents: list[DirectoryAgent],
    ) -> None:
        """Re-evaluate recommendation hard constraints before side effects."""
        for agent in agents:
            reason = agent_hard_filter_reason(
                agent,
                session.brief,
                tenant_id=session.tenant_id,
                platform=session.platform,
                requester_id=session.requester_id,
                requester_permissions=session.requester_permissions,
            )
            if reason is not None:
                raise ProvisioningStateError(
                    "selected",
                    f"selected_agent_ineligible:{agent.id}:{reason}",
                )
        brief = session.brief
        constraints = brief.constraints
        selected_ids = {agent.id for agent in agents}
        if not constraints.min_agents <= len(agents) <= constraints.max_agents:
            raise ProvisioningStateError("selected", "selected_team_size_outside_constraints")
        if not set(brief.required_agent_ids).issubset(selected_ids):
            raise ProvisioningStateError("selected", "required_agent_missing_from_selected_team")
        missing_capabilities = [item.id for item in brief.required_capabilities
            if not any(_capability_match_score(agent, item.id) > 0 for agent in agents)]
        if missing_capabilities:
            raise ProvisioningStateError("selected",
                "selected_team_missing_required_capabilities:" + ",".join(missing_capabilities))
        # Monetary values cannot be summed across currencies; no implicit FX
        # conversion or rounding may widen the user's authorized budget.
        if any(agent.pricing.currency != constraints.currency for agent in agents):
            raise ProvisioningStateError("selected", "selected_team_pricing_currency_mismatch")
        total = sum((Decimal(str(agent.pricing.estimated_cost_per_run)) for agent in agents), Decimal(0))
        if constraints.max_estimated_cost is not None and total > Decimal(str(constraints.max_estimated_cost)):
            raise ProvisioningStateError("selected", "selected_team_exceeds_total_budget")
        if (constraints.network_access == "required"
                and not any(agent.security.requires_network_access for agent in agents)):
            raise ProvisioningStateError("selected", "selected_team_required_network_access_missing")

    def _agents_by_ids(self, agent_ids: list[str]) -> list[DirectoryAgent]:
        by_id = {
            item.id: item
            for item in self.formation_service.directory.snapshot().agents
        }
        missing = [item for item in agent_ids if item not in by_id]
        if missing:
            raise ProvisioningStateError(
                "selected",
                "selected_agent_missing:" + ",".join(missing),
            )
        agents = [by_id[item] for item in agent_ids]
        unavailable = [item.id for item in agents if item.status != "available"]
        if unavailable:
            raise ProvisioningStateError(
                "selected",
                "selected_agent_unavailable:" + ",".join(unavailable),
            )
        return agents

    @staticmethod
    def _risk_reasons(
        session: GroupFormationSession,
        agents: list[DirectoryAgent],
    ) -> list[str]:
        reasons: list[str] = []
        classification = session.brief.constraints.data_classification
        if classification in {"confidential", "restricted"}:
            reasons.append(f"sensitive_data:{classification}")
        if any(item.security.requires_network_access for item in agents):
            reasons.append("agent_network_access")
        dangerous = {
            effect
            for item in agents
            for effect in item.security.tool_effects
            if effect in {"privileged", "destructive"}
        }
        reasons.extend(f"tool_effect:{item}" for item in sorted(dangerous))
        return reasons

    @staticmethod
    def _initial_steps() -> list[ProvisioningStep]:
        return [
            ProvisioningStep(name="create_external_group"),
            ProvisioningStep(name="add_agents"),
            ProvisioningStep(name="send_welcome"),
            ProvisioningStep(name="register_runtime_group"),
            ProvisioningStep(name="compensate_external_group"),
        ]

    @staticmethod
    def _step(plan: GroupProvisioningPlan, name: str) -> ProvisioningStep:
        return next(item for item in plan.steps if item.name == name)

    @classmethod
    def _start_step(cls, plan: GroupProvisioningPlan, name: str) -> None:
        step = cls._step(plan, name)
        step.status = "running"
        step.attempt += 1
        step.started_at = _now()
        step.completed_at = None
        step.error = None

    @classmethod
    def _finish_step(
        cls,
        plan: GroupProvisioningPlan,
        name: str,
        *,
        detail: dict[str, Any],
    ) -> None:
        step = cls._step(plan, name)
        step.status = "succeeded"
        step.completed_at = _now()
        step.detail = copy.deepcopy(detail)
        step.error = None

    @classmethod
    def _reset_execution_steps(cls, plan: GroupProvisioningPlan) -> None:
        for step in plan.steps:
            if step.name == "compensate_external_group":
                step.status = "pending"
                step.started_at = None
                step.completed_at = None
                step.detail = {}
                step.error = None
                continue
            step.status = "pending"
            step.started_at = None
            step.completed_at = None
            step.detail = {}
            step.error = None

    @staticmethod
    def _step_key(plan: GroupProvisioningPlan, step: str) -> str:
        generation = int(plan.adapter_payload.get("execution", {}).get("generation", 0))
        return f"{plan.id}:{generation}:{step}"

    @staticmethod
    def _welcome_message(
        plan: GroupProvisioningPlan,
        agents: list[DirectoryAgent],
    ) -> str:
        members = "、".join(item.display_name for item in agents)
        session = GroupProvisioningService.get_plan_session_snapshot(plan)
        return (
            f"群组已由 GM Agent 创建。协作 Agent：{members}。"
            f"协作目标：{session.brief.goal}。"
            f"来源组队会话：{plan.session_id}。"
        )

    def _load_plan(self, plan_id: str) -> GroupProvisioningPlan:
        record = self.store.load_group_provisioning_plan(plan_id)
        if record is None:
            raise KeyError(plan_id)
        return GroupProvisioningPlan.model_validate(record)

    def _load_for_mutation(
        self,
        plan_id: str,
        *,
        expected_revision: int,
        actor_id: str,
        actor_permissions: list[str],
    ) -> GroupProvisioningPlan:
        plan = self._load_plan(plan_id)
        self._authorize_plan(plan, actor_id, actor_permissions)
        if plan.revision != expected_revision:
            raise ProvisioningRevisionConflictError(
                plan.id,
                expected_revision,
                plan.revision,
            )
        return plan

    @staticmethod
    def _authorize_plan(
        plan: GroupProvisioningPlan,
        actor_id: str,
        actor_permissions: list[str],
    ) -> None:
        if (
            actor_id != plan.requester_id
            and PROVISIONING_ADMIN_PERMISSION not in actor_permissions
            and HIGH_RISK_APPROVAL_PERMISSION not in actor_permissions
        ):
            raise ProvisioningAuthorizationError(actor_id)

    def _find_event_result(
        self,
        plan_id: str,
        source_message_id: str | None,
        *,
        actor_id: str,
        actor_permissions: list[str],
    ) -> GroupProvisioningPlan | None:
        if not source_message_id:
            return None
        plan = self._load_plan(plan_id)
        self._authorize_plan(plan, actor_id, actor_permissions)
        if self.store.group_provisioning_event_exists(
            plan_id,
            source_message_id,
        ):
            return plan
        return None

    def _write(
        self,
        prior: GroupProvisioningPlan,
        updated: GroupProvisioningPlan,
        *,
        event_type: str,
        actor_id: str,
        source_message_id: str | None,
        payload: dict[str, Any],
    ) -> GroupProvisioningPlan:
        persisted = self.store.update_group_provisioning_plan(
            plan=self._plan_record(updated),
            expected_revision=prior.revision,
            event=self._event_record(
                updated,
                event_type=event_type,
                actor_id=actor_id,
                source_message_id=source_message_id,
                payload=payload,
            ),
        )
        return GroupProvisioningPlan.model_validate(persisted)

    @staticmethod
    def _plan_record(plan: GroupProvisioningPlan) -> dict[str, Any]:
        return plan.model_dump(
            exclude={"schema_version", "create_group_supported"}
        )

    @staticmethod
    def _event_record(
        plan: GroupProvisioningPlan,
        *,
        event_type: str,
        actor_id: str,
        source_message_id: str | None,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        return {
            "id": f"gfpe_{uuid.uuid4().hex}",
            "plan_id": plan.id,
            "session_id": plan.session_id,
            "event_type": event_type,
            "actor_id": actor_id,
            "source_message_id": source_message_id,
            "plan_revision": plan.revision,
            "payload": payload,
            "created_at": plan.updated_at,
        }


class ProvisioningAuthorizationError(PermissionError):
    pass


class ProvisioningApprovalRequiredError(PermissionError):
    def __init__(self, permission: str) -> None:
        super().__init__(f"group_provisioning_approval_required:{permission}")
        self.permission = permission


class ProvisioningStateError(ValueError):
    def __init__(self, status: str, operation: str) -> None:
        super().__init__(f"group_provisioning_invalid_state:{status}:{operation}")
        self.status = status
        self.operation = operation


class ProvisioningAdapterError(RuntimeError):
    def __init__(
        self, message: str, *, retryable: bool = False, outcome_unknown: bool = False,
    ) -> None:
        super().__init__(message)
        self.retryable = retryable
        self.outcome_unknown = outcome_unknown


def create_default_group_provisioning_service(
    formation_service: GroupFormationService,
    store: IntegrationStorage,
    *,
    group_registrar: GroupRegistrar | None = None,
) -> GroupProvisioningService:
    mode = os.getenv("GM_GROUP_PROVISIONING_MODE", "mock").strip().lower()
    if mode != "mock":
        raise RuntimeError(
            "Only mock group provisioning is bundled; inject a platform adapter "
            "for GM_GROUP_PROVISIONING_MODE=external"
        )
    return GroupProvisioningService(
        formation_service,
        store,
        MockGroupProvisioningAdapter(store=store),
        group_registrar=group_registrar,
        registrar_idempotent=True,
    )
