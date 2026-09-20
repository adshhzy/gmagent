"""GF38 execution authorization, deliberately independent of language parsing.

The model proposal is evidence, never a card-click capability.  Public
ParticipantFormationService.apply cannot obtain the capability carried only by
the dedicated, host-authenticated confirm_from_card entry point.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import hashlib
import json


CARD_CONFIRMATION_NOTICE = "请在卡片上点击确认建群"


@dataclass(frozen=True)
class _CardConfirmation:
    draft_id: str
    expected_revision: int
    operation_id: str
    fingerprint: str


def card_confirmation(repository, context, *, draft_id, expected_revision, operation_id):
    """Bind a trusted callback to the actor/source and exact displayed revision."""
    if context.requester_type != "human":
        raise ValueError("card_confirmation_human_required")
    if not isinstance(draft_id, str) or not draft_id.strip():
        raise ValueError("draft_id_required")
    if type(expected_revision) is not int or expected_revision < 1:
        raise ValueError("draft_revision_required")
    if not isinstance(operation_id, str) or not 1 <= len(operation_id.strip()) <= 128:
        raise ValueError("card_operation_id_required")
    material = [repository.scope(context), draft_id, expected_revision, operation_id]
    fingerprint = hashlib.sha256(json.dumps(material, ensure_ascii=False).encode()).hexdigest()
    return _CardConfirmation(draft_id, expected_revision, operation_id, fingerprint)


def is_create_operation(operation):
    return operation.get("op") == "control" and operation.get("mode") == "create"


def isolate_untrusted_creation_metadata(trace):
    """A DTO's diagnostic dictionary cannot impersonate execution evidence."""
    untrusted = {key: trace.pop(key) for key in ("creationGate", "executionAudit") if key in trace}
    if untrusted:
        trace["untrustedCreationMetadata"] = untrusted


def await_card_confirmation(draft, edit, *, read_only=False):
    """Project execution disposition without altering raw/compiled semantics."""
    operations = deepcopy(edit.semantic_operations)
    preparation = [operation for operation in operations if not is_create_operation(operation)]
    deferred = [operation for operation in operations if is_create_operation(operation)]
    # decisionAudit remains the compiler's assessment, not an execution log.
    # Even an empty legacy semantic_operations has an explicit deferred action.
    draft.routing_trace["creationGate"] = {
        "policy": "card_only/1", "status": "awaiting_card_confirmation",
        "reason": "card_confirmation_required", "requiredAction": "card_confirm",
        "requestedAction": "create", "authorized": False,
        "draftId": draft.id, "revision": draft.revision,
    }
    draft.routing_trace["executionAudit"] = {
        "contract": "participant-execution/2", "source": "non_card_request",
        "compiledOperations": operations,
        "approvedOperations": [] if read_only else preparation,
        "executedOperations": [] if read_only else preparation,
        "deferredOperations": deferred,
        "deferredActions": ["create"], "approvedActions": [], "executedActions": [],
        "outcome": "awaiting_card_confirmation", "readOnly": read_only,
    }
    prior_notice = draft.operation_notice or ""
    draft.operation_notice = ((prior_notice.rstrip() + "\n") if prior_notice else "") + CARD_CONFIRMATION_NOTICE


def record_card_confirmation(draft, capability):
    created = draft.status == "created"
    draft.routing_trace["creationGate"] = {
        "policy": "card_only/1", "status": "registration_pending" if created else "validation_blocked",
        "reason": None if created else "draft_not_ready", "requiredAction": "card_confirm",
        "requestedAction": "create", "authorized": True, "authorizationSource": "card_callback",
        "draftId": capability.draft_id, "expectedRevision": capability.expected_revision,
        "revision": draft.revision, "operationId": capability.operation_id,
        "cardRequestFingerprint": capability.fingerprint,
    }
    draft.routing_trace["executionAudit"] = {
        "contract": "participant-execution/2", "source": "card_callback",
        "compiledOperations": [], "approvedOperations": [], "executedOperations": [],
        "deferredOperations": [], "deferredActions": [],
        "approvedActions": ["create"] if created else [], "executedActions": [],
        "outcome": "registration_pending" if created else "validation_blocked", "readOnly": False,
    }


def validate_card_receipt(draft, capability):
    gate = draft.routing_trace.get("creationGate") or {}
    if (draft.id != capability.draft_id or gate.get("authorizationSource") != "card_callback"
            or gate.get("cardRequestFingerprint") != capability.fingerprint):
        raise ValueError("card_confirmation_idempotency_conflict")


def finish_card_registration(repository, context, capability, group_key):
    """Commit the actual registrar result without a new edit or lost pointer.

    The external registrar runs outside this transaction and must use the
    existing deterministic external_group_id idempotency key.  A crash between
    registration and this commit is recoverable from the same card receipt;
    a committed success never invokes the registrar again on a retry.
    """
    from .participant_repository import _digest
    if not isinstance(group_key, str) or not group_key.strip():
        raise ValueError("participant_registration_receipt_invalid")
    scope = repository.scope(context)
    event = _digest(scope, context.message_id)
    with repository.store._connection() as conn:
        if repository.store.shared_across_replicas:
            repository.store._participant_lock_origin(conn, context.origin_group_key)
            conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (scope,))
        else:
            conn.execute("BEGIN IMMEDIATE")
        if repository.context_generation(context) != repository.store._participant_generation_in_connection(
                conn, context.origin_group_key):
            raise ValueError("participant_group_reset")
        row = conn.execute(repository.sql(
            "SELECT payload_json FROM participant_draft_receipt WHERE event_key=?"), (event,)).fetchone()
        receipt = repository._decode(row)
        if receipt is None:
            raise ValueError("card_confirmation_receipt_missing")
        validate_card_receipt(receipt, capability)
        if receipt.routing_trace["creationGate"]["status"] == "created":
            if receipt.group_key != group_key:
                raise ValueError("participant_registration_identity_conflict")
            return receipt
        current = repository._by_id(conn, scope, capability.draft_id)
        if (current is None or current.revision != receipt.revision
                or current.external_group_id != receipt.external_group_id
                or current.status != "created" or receipt.status != "created"):
            raise ValueError("draft_revision_conflict")
        receipt.group_key = group_key
        receipt.routing_trace["creationGate"]["status"] = "created"
        receipt.routing_trace["executionAudit"].update(
            outcome="created", executedActions=["create"], registrationGroupKey=group_key)
        payload = receipt.model_dump_json(by_alias=True)
        conn.execute(repository.sql(
            "UPDATE participant_draft_receipt SET payload_json=? WHERE event_key=?"), (payload, event))
        conn.execute(repository.sql(
            "UPDATE participant_draft_sessions SET payload_json=? WHERE scope_key=? AND draft_id=?"),
            (payload, scope, receipt.id))
        # A concurrent, legitimate new draft may now own the latest pointer;
        # completing this older card cannot switch the actor back to it.
        latest = repository._latest(conn, scope)
        if latest is not None and latest.id == receipt.id:
            if latest.revision != receipt.revision:
                raise ValueError("draft_revision_conflict")
            conn.execute(repository.sql(
                "UPDATE participant_draft_scope SET payload_json=? WHERE scope_key=?"), (payload, scope))
        return receipt
