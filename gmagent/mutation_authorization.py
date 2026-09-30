from __future__ import annotations

"""Compile model observations into deterministic state-mutation commands.

The LLM owns semantic observation, not write authority.  This module consumes
only TaskDelta, exact work identity, persisted typed state and the group member
directory.  It never reads or interprets the source message text.
"""

import hashlib
import json
from copy import deepcopy
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from .business_state import BusinessStateObservation

from .group_member_policy import (
    is_human_member,
    member_name,
    member_references,
    resolve_agent_reference,
    resolve_human_reference,
)
from .schema import ChatMessage, ExecutionCommitment
from .task_delta_contract import TaskDelta, TaskFieldOperation


OperationVerdict = Literal["accepted", "competing", "rejected"]
LifecycleVerdict = Literal["none", "accepted", "competing", "rejected"]
ExecutionCommitmentVerdict = Literal[
    "none",
    "request_only",
    "accepted",
    "rejected",
]
IdentityVerdict = Literal[
    "new_identity",
    "resolved_exact",
    "missing_exact_reference",
    "unresolved_identity",
]

_SCALAR_FIELDS = {
    "title", "objective", "deliverable", "owner", "deadline", "priority",
}
_AUTHORITY_ROLES = {
    "decision_maker",
    "incident_commander",
    "project_manager",
    "product_owner",
    "domain_owner",
    "technical_lead",
    "group_moderator",
    "负责人",
    "项目经理",
    "产品负责人",
    "决策人",
}
_TERMINAL_CONTROL_ROLES = {
    "security_lead",
    "security_owner",
    "legal",
    "legal_lead",
    "privacy_officer",
    "data_protection",
    "compliance",
    "compliance_lead",
}
_ROLE_TASK_FIELD_AUTHORITY: dict[str, dict[str, set[str]]] = {
    # A product manager may refine product/research deliverables, but does not
    # gain incident, security, legal or lifecycle authority from the role.
    "product_manager": {
        "task_kinds": {
            "general",
            "research",
            "document_generation",
            "coordination_project",
        },
        "fields": {
            "title",
            "objective",
            "deliverable",
            "deadline",
            "priority",
            "scope",
            "acceptance_criteria",
            "constraints",
            "dependency",
        },
    },
    # Security reviewers are authoritative sources for the scoped access facts
    # they approve or revoke. This grants no owner, deadline, formation or
    # lifecycle authority, and is deliberately limited to access-operation
    # work so the role cannot mutate unrelated project state.
    "security_reviewer": {
        "task_kinds": {"access_operation"},
        "fields": {
            "dependency",
            "risk",
            "constraints",
            "inputs",
            "acceptance_criteria",
        },
    },
}
_INVALID_IDENTITY_OUTCOMES = {
    "rejected_unlisted_exact_reference",
    "invalid_child_parent_unresolved",
    "invalid_independent_work_reference",
    "invalid_reference_unresolved",
    "new_or_ambiguous",
}


class AuthorizedOperation(BaseModel):
    """One observed operation plus its deterministic authorization verdict."""

    model_config = ConfigDict(extra="forbid")

    operation: TaskFieldOperation
    verdict: OperationVerdict
    reason_codes: list[str] = Field(default_factory=list)


class AuthorizedTaskCommand(BaseModel):
    """The only mutation envelope a native reducer is allowed to consume."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.0"] = "1.0"
    command_id: str
    source_message_id: str
    source_delta_index: int = Field(ge=0)
    source_delta_id: str
    resolved_work_ref_type: Literal["new_intent", "goal", "candidate", "task"]
    resolved_work_ref_id: str | None = None
    work_key: str
    identity_verdict: IdentityVerdict
    expected_revision: int = Field(ge=0)
    event_type: str
    formation_signal: str
    execution_commitment: ExecutionCommitment = "none"
    execution_commitment_verdict: ExecutionCommitmentVerdict = "none"
    execution_commitment_reason_codes: list[str] = Field(default_factory=list)
    lifecycle_value: Literal["open", "blocked", "cancelled"] | None = None
    lifecycle_verdict: LifecycleVerdict = "none"
    lifecycle_reason_codes: list[str] = Field(default_factory=list)
    accepted_ops: list[TaskFieldOperation] = Field(default_factory=list)
    competing_ops: list[TaskFieldOperation] = Field(default_factory=list)
    rejected_ops: list[TaskFieldOperation] = Field(default_factory=list)
    operation_verdicts: list[AuthorizedOperation] = Field(default_factory=list)
    user_execution_plan: dict[str, Any] | None = None
    user_execution_plan_verdict: LifecycleVerdict = "none"
    business_state: BusinessStateObservation | None = None
    business_state_verdict: LifecycleVerdict = "none"
    business_state_reason_codes: list[str] = Field(default_factory=list)
    source_observed_at: str | None = None
    source_actor: dict[str, str | None] = Field(default_factory=dict)
    authority_verified: bool = False
    authority_evidence: dict[str, Any] = Field(default_factory=dict)
    eligible_for_reducer: bool = True
    evidence_message_ids: list[str] = Field(default_factory=list)
    reason_codes: list[str] = Field(default_factory=list)

    @property
    def has_state_effect(self) -> bool:
        return bool(
            self.accepted_ops
            or self.competing_ops
            or self.lifecycle_verdict in {"accepted", "competing"}
            or self.user_execution_plan_verdict in {"accepted", "competing"}
            or self.business_state_verdict == "accepted"
        )


class MutationAuthorizationBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.0"] = "1.0"
    policy_version: Literal["typed-directory-v1"] = "typed-directory-v1"
    commands: list[AuthorizedTaskCommand] = Field(default_factory=list)

    @property
    def accepted_operation_count(self) -> int:
        return sum(len(item.accepted_ops) for item in self.commands)

    @property
    def competing_operation_count(self) -> int:
        return sum(len(item.competing_ops) for item in self.commands)

    @property
    def rejected_operation_count(self) -> int:
        return sum(len(item.rejected_ops) for item in self.commands)


def compile_mutation_authorization(
    *,
    message: ChatMessage,
    deltas: list[TaskDelta | dict[str, Any]],
    runtime_records: dict[str, dict[str, Any]] | None,
    group_members: list[dict[str, Any]],
    identity_resolutions: list[dict[str, Any]] | None = None,
    verified_confirmation_delta_indexes: set[int] | None = None,
    available_evidence_message_ids: set[str] | None = None,
) -> MutationAuthorizationBatch:
    """Compile ordered observations into revisioned reducer commands.

    New work is always a proposal and may collect facts without decision
    authority.  Existing-work destructive/exclusive changes require directory
    authority or exact persisted ownership.  Unauthorised exclusive values are
    retained as competing proposals rather than silently overwriting canonical
    state.  Invalid identities are rejected without losing their command audit.
    """

    records = runtime_records or {}
    resolution_by_index = _last_identity_resolution(identity_resolutions or [])
    verified_confirmation_indexes = set(
        verified_confirmation_delta_indexes or set()
    )
    member, directory_evidence = _directory_actor(message, group_members)
    next_revision: dict[str, int] = {
        key: int(record.get("revision") or 0)
        for key, record in records.items()
        if isinstance(record, dict)
    }
    commands: list[AuthorizedTaskCommand] = []

    for delta_index, raw_delta in enumerate(deltas):
        delta = (
            raw_delta
            if isinstance(raw_delta, TaskDelta)
            else TaskDelta.model_validate(raw_delta)
        )
        resolution = resolution_by_index.get(delta_index)
        ref_type, ref_id, identity_verdict = _resolved_identity(
            delta,
            resolution,
            records,
        )
        work_key = _work_key(
            ref_type,
            ref_id,
            message.id,
            delta_index,
        )
        record = records.get(work_key)
        formal_work_record = bool(
            ref_type == "task"
            or (
                ref_type == "candidate"
                and isinstance(record, dict)
                and (
                    str(record.get("status") or "") == "merged"
                    or bool(record.get("target_task_id"))
                    or bool(record.get("merged_task_id"))
                )
            )
        )
        expected_revision = next_revision.get(work_key, 0)
        observed_commitment = delta.execution_commitment
        typed_confirmation_observed = bool(
            delta.formation_signal == "task_confirmed"
            and observed_commitment in {
                "proposer_commitment",
                "approver_confirmation",
                "agent_handoff",
            }
        )
        authority_verified, authority_evidence = _mutation_authority(
            message=message,
            member=member,
            directory_evidence=directory_evidence,
            record=record,
            delta=delta,
            resolved_ref_type=ref_type,
            candidate_origin_confirmation_verified=(
                typed_confirmation_observed
                or delta_index in verified_confirmation_indexes
            ),
        )
        candidate_originator_field_authority = bool(
            ref_type == "candidate"
            and _candidate_originator_matches(message, member, record)
        )
        identity_eligible = identity_verdict in {
            "new_identity",
            "resolved_exact",
        }
        accepted: list[TaskFieldOperation] = []
        competing: list[TaskFieldOperation] = []
        rejected: list[TaskFieldOperation] = []
        operation_audit: list[AuthorizedOperation] = []
        for raw_operation in delta.field_ops:
            operation, owner_identity_reason = _normalize_owner_identity_operation(
                raw_operation,
                group_members,
            )
            if owner_identity_reason == "owner_identity_not_in_directory":
                rejected.append(raw_operation.model_copy(deep=True))
                operation_audit.append(AuthorizedOperation(
                    operation=raw_operation.model_copy(deep=True),
                    verdict="rejected",
                    reason_codes=[owner_identity_reason],
                ))
                continue
            scoped_authority, scoped_reason = _scoped_field_authority(
                member=member,
                delta=delta,
                field=str(operation.field),
            )
            provenance_authority = _fact_provenance_authority(
                message=message,
                member=member,
                record=record,
                operation=operation,
            )
            verdict, reasons = _authorize_operation(
                operation,
                delta=delta,
                record=record,
                identity_eligible=identity_eligible,
                new_identity=identity_verdict == "new_identity",
                formal_task=formal_work_record,
                authority_verified=bool(
                    authority_verified
                    or scoped_authority
                    or provenance_authority
                    or candidate_originator_field_authority
                ),
                authority_reason=(
                    "directory_authority_verified"
                    if authority_verified
                    else "fact_provenance_authority"
                    if provenance_authority
                    else "candidate_originator_field_authority"
                    if candidate_originator_field_authority
                    else scoped_reason
                ),
            )
            if owner_identity_reason:
                reasons = list(dict.fromkeys([
                    *reasons,
                    owner_identity_reason,
                ]))
            target = {
                "accepted": accepted,
                "competing": competing,
                "rejected": rejected,
            }[verdict]
            target.append(operation.model_copy(deep=True))
            operation_audit.append(AuthorizedOperation(
                operation=operation.model_copy(deep=True),
                verdict=verdict,
                reason_codes=reasons,
            ))

        lifecycle_value = _requested_lifecycle(delta)
        lifecycle_verdict, lifecycle_reasons = _authorize_lifecycle(
            lifecycle_value=lifecycle_value,
            delta=delta,
            identity_eligible=identity_eligible,
            new_identity=identity_verdict == "new_identity",
            authority_verified=authority_verified,
        )
        commitment_verdict, commitment_reasons = _authorize_execution_commitment(
            commitment=observed_commitment,
            formation_signal=str(delta.formation_signal),
            member=member,
            identity_eligible=identity_eligible,
            new_identity=identity_verdict == "new_identity",
            resolved_ref_type=ref_type,
            authority_verified=authority_verified,
            candidate_originator=bool(
                ref_type == "candidate"
                and _candidate_originator_matches(message, member, record)
            ),
            lifecycle_verdict=lifecycle_verdict,
        )
        plan_verdict = _authorize_execution_plan(
            delta=delta,
            identity_eligible=identity_eligible,
            new_identity=identity_verdict == "new_identity",
            authority_verified=authority_verified,
        )
        accepted_plan = (
            deepcopy(delta.user_execution_plan.model_dump())
            if delta.user_execution_plan is not None
            else None
        )
        business_verdict: LifecycleVerdict = "none"
        business_reasons: list[str] = []
        if delta.business_state is not None:
            available = set({message.id} if available_evidence_message_ids is None else available_evidence_message_ids)
            if not identity_eligible:
                business_reasons.append("work_identity_not_proven")
            if not is_human_member(member) or not (
                authority_verified
                or candidate_originator_field_authority
                or identity_verdict == "new_identity"
            ):
                business_reasons.append("business_observation_requires_work_authority")
            if not delta.business_state.evidence_ids().issubset(available):
                business_reasons.append("business_evidence_unavailable")
            # Every changed scalar and gate status needs current-message
            # evidence. Supporting reason/condition may cite accepted history.
            changed_items = [
                item for item in (
                    delta.business_state.summary, delta.business_state.progress,
                    delta.business_state.next_step, *delta.business_state.gates, *delta.business_state.changes,
                ) if item is not None
            ]
            if any(message.id not in item.evidence_message_ids for item in changed_items):
                business_reasons.append("business_update_requires_current_message_evidence")
            business_verdict = "rejected" if business_reasons else "accepted"
        command_payload = {
            "source_message_id": message.id,
            "source_delta_index": delta_index,
            "resolved_work_ref_type": ref_type,
            "resolved_work_ref_id": ref_id,
            "work_key": work_key,
            "expected_revision": expected_revision,
            "delta": delta.model_dump(mode="json"),
            "operation_verdicts": [item.model_dump(mode="json") for item in operation_audit],
            "lifecycle_verdict": lifecycle_verdict,
            "plan_verdict": plan_verdict,
            "business_state_verdict": business_verdict,
        }
        command_id = _stable_id("command", command_payload)
        command = AuthorizedTaskCommand(
            command_id=command_id,
            source_message_id=message.id,
            source_delta_index=delta_index,
            source_delta_id=f"{message.id}:{delta_index}",
            resolved_work_ref_type=ref_type,
            resolved_work_ref_id=ref_id,
            work_key=work_key,
            identity_verdict=identity_verdict,
            expected_revision=expected_revision,
            event_type=str(delta.event_type),
            formation_signal=str(delta.formation_signal),
            execution_commitment=observed_commitment,
            execution_commitment_verdict=commitment_verdict,
            execution_commitment_reason_codes=commitment_reasons,
            lifecycle_value=lifecycle_value,
            lifecycle_verdict=lifecycle_verdict,
            lifecycle_reason_codes=lifecycle_reasons,
            accepted_ops=accepted,
            competing_ops=competing,
            rejected_ops=rejected,
            operation_verdicts=operation_audit,
            user_execution_plan=accepted_plan,
            user_execution_plan_verdict=plan_verdict,
            business_state=deepcopy(delta.business_state),
            business_state_verdict=business_verdict,
            business_state_reason_codes=business_reasons,
            source_observed_at=message.timestamp,
            source_actor={"id": str((member or {}).get("id") or message.author_id or "") or None,
                          "name": str((member or {}).get("name") or message.author or "") or None},
            authority_verified=authority_verified,
            authority_evidence={
                **authority_evidence,
                "scoped_operation_fields": sorted({
                    str(item.operation.field)
                    for item in operation_audit
                    if "scoped_role_field_authority" in item.reason_codes
                    or "configured_field_authority" in item.reason_codes
                }),
                "fact_provenance_operation_fields": sorted({
                    str(item.operation.field)
                    for item in operation_audit
                    if "fact_provenance_authority" in item.reason_codes
                }),
                "candidate_originator_field_authority": (
                    candidate_originator_field_authority
                ),
                # A promoted Candidate remains an identity alias for a formal
                # Task during the DTO migration. Preserve that contract
                # boundary in the audit so downstream policy never has to
                # rediscover it from natural-language content.
                "formal_work_record": formal_work_record,
                "execution_commitment_verdict": commitment_verdict,
            },
            eligible_for_reducer=identity_eligible,
            evidence_message_ids=list(delta.evidence_message_ids),
            reason_codes=list(dict.fromkeys([
                *delta.reason_codes,
                *(
                    ["work_identity_not_proven"]
                    if not identity_eligible
                    else []
                ),
            ])),
        )
        commands.append(command)
        if command.has_state_effect and command.eligible_for_reducer:
            next_revision[work_key] = expected_revision + 1

    return MutationAuthorizationBatch(commands=commands)


def _authorize_execution_commitment(
    *,
    commitment: ExecutionCommitment,
    formation_signal: str,
    member: dict[str, Any] | None,
    identity_eligible: bool,
    new_identity: bool,
    resolved_ref_type: str,
    authority_verified: bool,
    candidate_originator: bool,
    lifecycle_verdict: LifecycleVerdict,
) -> tuple[ExecutionCommitmentVerdict, list[str]]:
    """Compile an observed commitment without reading chat text.

    A complete request is deliberately non-executable. New, low-risk work may
    be undertaken by its human proposer or explicitly handed to an Agent;
    changing an existing shared work item additionally requires persisted
    ownership/origin or directory authority.
    """

    if commitment == "none":
        return "none", ["no_execution_commitment_observed"]
    if commitment == "request_only":
        return "request_only", ["request_is_not_execution_authorization"]
    if not identity_eligible:
        return "rejected", ["work_identity_not_proven"]
    if commitment == "cancellation":
        return (
            ("accepted", ["authorized_cancellation_commitment"])
            if lifecycle_verdict == "accepted"
            else ("rejected", ["cancellation_requires_lifecycle_authority"])
        )
    if (
        formation_signal != "task_confirmed"
        and commitment != "agent_handoff"
    ):
        return "rejected", ["execution_commitment_requires_confirmed_work"]
    if not isinstance(member, dict) or not is_human_member(member):
        return "rejected", ["human_actor_not_verified"]
    if new_identity:
        if commitment in {"proposer_commitment", "agent_handoff"}:
            return "accepted", [
                "new_work_proposer_commitment"
                if commitment == "proposer_commitment"
                else "new_work_explicit_agent_handoff"
            ]
        if commitment == "approver_confirmation" and authority_verified:
            return "accepted", ["directory_authorized_approval"]
        return "rejected", ["new_work_approval_authority_not_verified"]
    if resolved_ref_type in {"candidate", "task"} and (
        authority_verified or candidate_originator
    ):
        return "accepted", [
            "existing_work_authority_verified"
            if authority_verified
            else "candidate_originator_confirmation"
        ]
    return "rejected", ["existing_work_execution_authority_not_verified"]


def _normalize_owner_identity_operation(
    operation: TaskFieldOperation,
    group_members: list[dict[str, Any]],
) -> tuple[TaskFieldOperation, str | None]:
    """Apply the closed group directory to an owner write.

    ``owner`` is an executable identity, not a free-form semantic slot.  A
    provider phrase such as “需要一起评估、寻找承接者” remains useful in the
    raw observation, but it must not enter canonical state as a principal.
    Removal is always allowed through the normal authority path so an older
    invalid claim can still be cleared.  Empty directories retain the legacy
    open-world behavior for deployments that have not supplied membership.
    """

    if (
        operation.field != "owner"
        or operation.operation == "remove"
        or not any(isinstance(item, dict) for item in group_members)
    ):
        return operation, None
    canonical = (
        resolve_agent_reference(group_members, operation.value)
        or resolve_human_reference(group_members, operation.value)
    )
    if canonical is None:
        return operation, "owner_identity_not_in_directory"
    if canonical == str(operation.value or "").strip():
        return operation, None
    return (
        operation.model_copy(update={"value": canonical}, deep=True),
        "owner_identity_canonicalized",
    )


def _last_identity_resolution(
    resolutions: list[dict[str, Any]],
) -> dict[int, dict[str, Any]]:
    values: dict[int, dict[str, Any]] = {}
    for item in resolutions:
        if not isinstance(item, dict) or item.get("event_index") is None:
            continue
        try:
            values[int(item["event_index"])] = item
        except (TypeError, ValueError):
            continue
    return values


def _resolved_identity(
    delta: TaskDelta,
    resolution: dict[str, Any] | None,
    records: dict[str, dict[str, Any]],
) -> tuple[str, str | None, IdentityVerdict]:
    outcome = str((resolution or {}).get("outcome") or "")
    if outcome in _INVALID_IDENTITY_OUTCOMES:
        return (
            str((resolution or {}).get("resolved_link_type") or delta.link_type),
            (resolution or {}).get("resolved_link_id") or delta.link_id,
            "unresolved_identity",
        )
    ref_type = str(
        (resolution or {}).get("resolved_link_type") or delta.link_type
    )
    ref_id = (resolution or {}).get("resolved_link_id") or delta.link_id
    if ref_type == "new_intent":
        return "new_intent", None, "new_identity"
    key = f"{ref_type}:{ref_id}"
    return (
        ref_type,
        str(ref_id) if ref_id is not None else None,
        "resolved_exact" if ref_id and key in records else "missing_exact_reference",
    )


def _work_key(
    ref_type: str,
    ref_id: str | None,
    message_id: str,
    delta_index: int,
) -> str:
    if ref_type == "new_intent":
        return f"new_intent:{message_id}:{delta_index}"
    return f"{ref_type}:{ref_id}"


def _directory_actor(
    message: ChatMessage,
    group_members: list[dict[str, Any]],
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    author_id = str(message.author_id or "").strip()
    author_name = str(message.author or "").strip().casefold()
    matches = []
    for member in group_members:
        if not isinstance(member, dict):
            continue
        stable_id_match = bool(
            author_id
            and str(member.get("id") or "").strip() == author_id
        )
        name_match = bool(
            author_name
            and author_name
            in {value.casefold() for value in member_references(member)}
        )
        if stable_id_match or name_match:
            matches.append(member)
    unique = []
    seen: set[str] = set()
    for member in matches:
        key = str(member.get("id") or member_name(member)).strip()
        if key and key not in seen:
            seen.add(key)
            unique.append(member)
    if len(unique) != 1:
        return None, {
            "source": "group_member_directory",
            "actor_resolved": False,
            "match_count": len(unique),
        }
    member = unique[0]
    return member, {
        "source": "group_member_directory",
        "actor_resolved": True,
        "member_id": member.get("id"),
        "member_name": member_name(member),
    }


def _member_roles(member: dict[str, Any] | None) -> set[str]:
    if not isinstance(member, dict):
        return set()
    metadata = member.get("metadata") if isinstance(member.get("metadata"), dict) else {}
    values = [
        member.get("role"),
        metadata.get("role"),
        *(member.get("roles") if isinstance(member.get("roles"), list) else []),
    ]
    return {
        str(value or "").strip().casefold()
        for value in values
        if str(value or "").strip()
    }


def _mutation_authority(
    *,
    message: ChatMessage,
    member: dict[str, Any] | None,
    directory_evidence: dict[str, Any],
    record: dict[str, Any] | None,
    delta: TaskDelta,
    resolved_ref_type: str | None = None,
    candidate_origin_confirmation_verified: bool = False,
) -> tuple[bool, dict[str, Any]]:
    evidence = deepcopy(directory_evidence)
    roles = _member_roles(member)
    explicit_directory_authority = bool(
        isinstance(member, dict)
        and (
            member.get("decision_authority") is True
            or member.get("decisionAuthority") is True
            or (
                isinstance(member.get("metadata"), dict)
                and member["metadata"].get("decision_authority") is True
            )
            or bool(roles.intersection(_AUTHORITY_ROLES))
        )
    )
    terminal_control = bool(
        delta.event_type in {"cancel", "block", "approval_required"}
        or delta.formation_signal == "task_rejected"
    )
    scoped_terminal_authority = bool(
        terminal_control
        and roles.intersection(_TERMINAL_CONTROL_ROLES)
        and set(delta.reason_codes).intersection({
            "risk_or_blocker",
            "explicit_constraint",
            "explicit_cancellation",
        })
    )
    owner = _runtime_owner(record)
    owner_authority = bool(
        owner
        and _actor_matches_value(message, member, owner)
        and is_human_member(member)
    )
    candidate_origin_authority = bool(
        candidate_origin_confirmation_verified
        # Authorization consumes the identity layer's exact resolution.  A
        # model may legitimately reference a Goal whose persisted lineage is
        # one Candidate; checking the raw model link here would re-introduce a
        # second, conflicting identity authority after resolution.
        and str(resolved_ref_type or delta.link_type) == "candidate"
        and delta.formation_signal == "task_confirmed"
        and _candidate_originator_matches(message, member, record)
    )
    verified = bool(
        explicit_directory_authority
        or scoped_terminal_authority
        or owner_authority
        or candidate_origin_authority
    )
    evidence.update({
        "verified": verified,
        "basis": (
            "directory_decision_authority"
            if explicit_directory_authority
            else "scoped_control_authority"
            if scoped_terminal_authority
            else "persisted_owner"
            if owner_authority
            else "candidate_originator_typed_confirmation"
            if candidate_origin_authority
            else "none"
        ),
        "roles": sorted(roles),
    })
    return verified, evidence


def _candidate_originator_matches(
    message: ChatMessage,
    member: dict[str, Any] | None,
    record: dict[str, Any] | None,
) -> bool:
    """Verify that the current actor originated this exact pending Candidate.

    Formation authority is intentionally narrower than task-owner authority:
    it applies only before formalization and only when the server has already
    verified an independent TaskDelta/MessageAct confirmation.  Origin is
    proven from persisted typed provenance, never from the current chat text.
    """

    if (
        not isinstance(member, dict)
        or not is_human_member(member)
        or not isinstance(record, dict)
        or str(record.get("status") or "pending") != "pending"
    ):
        return False
    origin_message_id = str(record.get("origin_message_id") or "").strip()
    if not origin_message_id:
        return False

    for history_item in record.get("history") or []:
        if (
            not isinstance(history_item, dict)
            or str(history_item.get("message_id") or "").strip()
            != origin_message_id
        ):
            continue
        event = (
            history_item.get("event")
            if isinstance(history_item.get("event"), dict)
            else {}
        )
        field_items = [
            *(
                event.get("field_mutations")
                if isinstance(event.get("field_mutations"), list)
                else []
            ),
            *(
                event.get("field_items")
                if isinstance(event.get("field_items"), list)
                else []
            ),
        ]
        provenance_actors = [
            str(item.get("proposed_by") or item.get("author") or "").strip()
            for item in field_items
            if isinstance(item, dict)
            and str(item.get("proposed_by") or item.get("author") or "").strip()
        ]
        if any(
            isinstance(item, dict)
            and _actor_matches_value(
                message,
                member,
                str(item.get("proposed_by") or item.get("author") or ""),
            )
            for item in field_items
        ):
            return True
        if provenance_actors:
            # Typed per-field provenance is stronger than the broad participant
            # list. Once it exists, a non-matching actor must not acquire origin
            # authority merely because the LLM also listed them as a participant.
            return False

        description = (
            event.get("task_description")
            if isinstance(event.get("task_description"), dict)
            else {}
        )
        if any(
            _actor_matches_value(message, member, str(participant))
            for participant in description.get("participants") or []
        ):
            return True
    return False


def _authorize_operation(
    operation: TaskFieldOperation,
    *,
    delta: TaskDelta,
    record: dict[str, Any] | None,
    identity_eligible: bool,
    new_identity: bool,
    formal_task: bool,
    authority_verified: bool,
    authority_reason: str = "directory_authority_verified",
) -> tuple[OperationVerdict, list[str]]:
    if not identity_eligible:
        return "rejected", ["work_identity_not_proven"]
    if new_identity:
        return "accepted", ["new_work_proposal"]
    if record is None:
        return "rejected", ["work_identity_not_proven"]

    current_value = _runtime_field_value(record, operation.field)
    if operation.operation != "remove" and operation.value is not None:
        if operation.field in _SCALAR_FIELDS and str(current_value or "") == operation.value:
            return "accepted", ["idempotent_same_value"]
        if operation.field not in _SCALAR_FIELDS and operation.value in set(current_value or []):
            return "accepted", ["idempotent_same_value"]

    destructive = operation.operation in {"remove", "supersede", "set"}
    exclusive = operation.field in _SCALAR_FIELDS or bool(operation.conflict_key)
    if authority_verified:
        return "accepted", [authority_reason]
    if (
        formal_task
        and operation.field in {"scope", "acceptance_criteria"}
        and operation.operation != "remove"
    ):
        # These fields define the accepted work contract.  On a formal Task an
        # additive-looking value still expands the committed scope or changes
        # its acceptance boundary; a non-authoritative contributor may propose
        # it, but cannot silently mutate canonical execution state.
        return "competing", ["formal_task_contract_change_requires_authority"]
    if operation.operation == "add" and not exclusive:
        return "accepted", ["additive_observation"]
    if destructive or exclusive:
        return "competing", ["exclusive_change_requires_authority"]
    return "accepted", ["non_destructive_observation"]


def _scoped_field_authority(
    *,
    member: dict[str, Any] | None,
    delta: TaskDelta,
    field: str,
) -> tuple[bool, str]:
    """Resolve exact field-level authority from typed directory policy.

    This never grants lifecycle authority.  Deployments can declare a member's
    allowed task kinds and fields in ``metadata.mutation_authority``; a small
    built-in role profile covers stable organizational semantics.
    """

    if not isinstance(member, dict):
        return False, "none"
    task_kind = str(delta.task_kind or "general").strip()
    normalized_field = str(field or "").strip()
    metadata = member.get("metadata") if isinstance(member.get("metadata"), dict) else {}
    configured = metadata.get("mutation_authority")
    if not isinstance(configured, dict):
        configured = metadata.get("mutationAuthority")
    if isinstance(configured, dict):
        task_kinds = {
            str(value or "").strip()
            for value in configured.get("task_kinds")
            or configured.get("taskKinds")
            or []
            if str(value or "").strip()
        }
        fields = {
            str(value or "").strip()
            for value in configured.get("fields") or []
            if str(value or "").strip()
        }
        if (
            normalized_field in fields
            and ("*" in task_kinds or task_kind in task_kinds)
        ):
            return True, "configured_field_authority"

    roles = _member_roles(member)
    for role in roles:
        profile = _ROLE_TASK_FIELD_AUTHORITY.get(role)
        if not profile:
            continue
        if (
            task_kind in profile["task_kinds"]
            and normalized_field in profile["fields"]
        ):
            return True, "scoped_role_field_authority"
    return False, "none"


def _fact_provenance_authority(
    *,
    message: ChatMessage,
    member: dict[str, Any] | None,
    record: dict[str, Any] | None,
    operation: TaskFieldOperation,
) -> bool:
    """Allow an exact actor to retract only facts that actor introduced.

    Additive observations may be reported without global task authority.  The
    same resolved actor must therefore be able to withdraw or correct those
    observations when the underlying condition changes.  This check consumes
    only persisted fact IDs/semantic keys and typed provenance; it never reads
    or interprets the source chat text.
    """

    if (
        operation.operation != "remove"
        or not isinstance(member, dict)
        or not isinstance(record, dict)
    ):
        return False

    event = record.get("event") if isinstance(record.get("event"), dict) else {}
    sources = [
        record.get("field_items"),
        record.get("field_mutations"),
        event.get("field_items"),
        event.get("field_mutations"),
    ]
    facts: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for source in sources:
        for fact in source if isinstance(source, list) else []:
            if not isinstance(fact, dict):
                continue
            fact_id = str(fact.get("id") or fact.get("fact_id") or "").strip()
            if fact_id and fact_id in seen_ids:
                continue
            if fact_id:
                seen_ids.add(fact_id)
            facts.append(fact)

    targets = {str(item) for item in operation.target_fact_ids if str(item)}
    if targets:
        selected = [
            fact
            for fact in facts
            if str(fact.get("id") or fact.get("fact_id") or "") in targets
        ]
        if len({
            str(fact.get("id") or fact.get("fact_id") or "")
            for fact in selected
        }) != len(targets):
            return False
    else:
        semantic_key = str(operation.semantic_key or "").strip()
        if not semantic_key:
            return False
        expected_field = {
            "dependency": "dependencies",
            "risk": "risks",
        }.get(str(operation.field), str(operation.field))
        selected = [
            fact
            for fact in facts
            if str(fact.get("semantic_key") or "") == semantic_key
            and str(fact.get("field") or "") in {
                str(operation.field), expected_field,
            }
            and str(fact.get("status") or "active") not in {
                "withdrawn", "superseded", "removed",
            }
        ]
        if not selected:
            return False

    return bool(selected) and all(
        _actor_matches_value(
            message,
            member,
            str(fact.get("proposed_by") or fact.get("author") or ""),
        )
        for fact in selected
    )


def _requested_lifecycle(
    delta: TaskDelta,
) -> Literal["open", "blocked", "cancelled"] | None:
    if delta.event_type == "cancel" or delta.formation_signal == "task_rejected":
        return "cancelled"
    if delta.event_type in {"block", "approval_required"}:
        return "blocked"
    if delta.event_type == "unblock":
        return "open"
    return None


def _authorize_lifecycle(
    *,
    lifecycle_value: str | None,
    delta: TaskDelta,
    identity_eligible: bool,
    new_identity: bool,
    authority_verified: bool,
) -> tuple[LifecycleVerdict, list[str]]:
    if lifecycle_value is None:
        return "none", []
    if not identity_eligible:
        return "rejected", ["work_identity_not_proven"]
    if new_identity:
        return "accepted", ["new_work_lifecycle"]
    if authority_verified:
        return "accepted", ["directory_authority_verified"]
    return "competing", ["lifecycle_change_requires_authority"]


def _authorize_execution_plan(
    *,
    delta: TaskDelta,
    identity_eligible: bool,
    new_identity: bool,
    authority_verified: bool,
) -> LifecycleVerdict:
    if delta.user_execution_plan is None:
        return "none"
    if not identity_eligible:
        return "rejected"
    if new_identity or authority_verified:
        return "accepted"
    return "competing"


def _runtime_owner(record: dict[str, Any] | None) -> str:
    return str(_runtime_field_value(record, "owner") or "").strip()


def _runtime_field_value(record: dict[str, Any] | None, field: str) -> Any:
    if not isinstance(record, dict):
        return None
    if field in record:
        return record.get(field)
    event = record.get("event") if isinstance(record.get("event"), dict) else {}
    description = (
        event.get("task_description")
        if isinstance(event.get("task_description"), dict)
        else event
    )
    runtime_field = {"dependency": "dependencies", "risk": "risks"}.get(field, field)
    return description.get(runtime_field)


def _actor_matches_value(
    message: ChatMessage,
    member: dict[str, Any] | None,
    value: str,
) -> bool:
    normalized = str(value or "").strip().lstrip("@").casefold()
    if not normalized:
        return False
    references = {
        str(message.author or "").strip().lstrip("@").casefold(),
        str(message.author_id or "").strip().lstrip("@").casefold(),
    }
    if isinstance(member, dict):
        references.update(
            item.lstrip("@").casefold() for item in member_references(member)
        )
    return normalized in references


def _stable_id(prefix: str, payload: dict[str, Any]) -> str:
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return f"{prefix}_{hashlib.sha256(encoded.encode('utf-8')).hexdigest()[:24]}"


__all__ = [
    "AuthorizedOperation",
    "AuthorizedTaskCommand",
    "MutationAuthorizationBatch",
    "compile_mutation_authorization",
]
