"""Durable, non-executable records of rejected or unavailable decisions.

GF-31: failure text is opaque data, not permission for a second parser to infer
people, quantities, negation, or unfinished actions. Structured scope may only
come from a fully validated proposal. Unknown and legacy text is retained until
an explicitly addressed withdrawal; it is never replayed on confirmation.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json


class PendingResolutionConflict(ValueError):
    """Objective completion/effect mismatch; reject the complete proposed batch."""


def _stored_agent_target(draft):
    """Read the existing zero-Agent storage representation without mutating it.

    A missing target alone is unknown, not zero. The forbidden/empty tuple is
    the host's established result of an explicit exact/delta-to-zero operation.
    This is not permission to replace a maximum or clear-target operation.
    """
    if (draft.target_agents is None and draft.agent_policy == "forbidden"
            and not draft.selected_agent_ids and draft.selected_agent_recommendation_id is None
            and draft.agent_recommendation is None and not draft.agent_request):
        return 0
    return draft.target_agents


def pending_source_digest(requirement):
    """Bind the exact displayed pending record, not a semantic summary."""
    return hashlib.sha256(json.dumps(requirement, ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":")).encode("utf-8")).hexdigest()


def pending_source_complete(requirement, limit=400):
    source = requirement.get("originalText", requirement.get("text"))
    return (isinstance(source, str) and bool(source.strip()) and len(source) <= limit
            and not requirement.get("sourceTruncated"))


def readonly_failure(context, edit):
    """Only a complete, schema-valid pure-query declaration proves no write.

    Missing/malformed/mixed proposals remain unknown. This inspects protocol
    types, not whether any natural-language sentence sounds like a question.
    """
    audit = edit.semantic_metrics.get("decisionAudit")
    if not (isinstance(audit, dict) and audit.get("outcome") == "rejected"
            and audit.get("effectiveOperations") == [] and audit.get("proposedRoute") == "related"
            and audit.get("proposedAsk") is None):
        return False
    from .participant_operations import OperationResult
    try:
        proposal = OperationResult.model_validate({"route": "related", "draft": None, "ask": None,
                                                   "ops": audit.get("proposedOperations")})
    except (ValueError, TypeError):
        return False
    return bool(proposal.ops) and all(
        operation.op == "query" and not operation.protocol_errors()
        and operation.evidence in context.text
        # The existing query protocol accepts one integer or a nonempty list.
        # A valid index missing from the current proposals is a failed read,
        # not unfinished business. Malformed values still prove nothing.
        and (operation.value is None or (type(operation.value) is int and operation.value >= 1)
             or (isinstance(operation.value, list) and bool(operation.value)
                 and all(type(index) is int and index >= 1 for index in operation.value)))
        for operation in proposal.ops)


def validate_pending_resolutions(context, draft, edit, resolver):
    """Verify exact IDs, revision, source digest and the same complete proposal.

    Recompilation is pure protocol/identity binding, not another model call or
    linguistic decision. It prevents a caller from attaching a plausible
    resolution to an unrelated edit or dropping one of its linked operations.
    """
    if not edit.pending_resolutions:
        return []
    if (draft is None or draft.status in {"created", "cancelled", "blocked"}
            or edit.target_draft_id != draft.id
            or any(getattr(context, key) != getattr(draft, key) for key in
                   ("tenant_id", "platform", "origin_group_key", "requester_id"))):
        raise ValueError("pending_resolution_scope_conflict")
    from .participant_recovery import pending_items
    registry = {item["id"]: item for item in pending_items(draft)}
    audit = edit.semantic_metrics.get("decisionAudit")
    if (not isinstance(audit, dict) or audit.get("outcome") not in {"validated", "no_effect"}
            or audit.get("proposedRoute") != "related" or audit.get("proposedAsk") is not None
            or not isinstance(audit.get("proposedOperations"), list)):
        raise ValueError("pending_resolution_proposal_missing")
    ids = [resolution.requirement_id for resolution in edit.pending_resolutions]
    if len(ids) != len(set(ids)):
        raise ValueError("pending_resolution_duplicate")
    for resolution in edit.pending_resolutions:
        item = registry.get(resolution.requirement_id)
        if item is None:
            raise ValueError("pending_requirement_not_found")
        if resolution.revision != draft.revision:
            raise ValueError("draft_revision_conflict")
        if pending_source_digest(item) != resolution.source_digest:
            raise ValueError("pending_resolution_source_changed")
        if resolution.mode == "complete" and not pending_source_complete(item):
            raise ValueError("pending_resolution_incomplete_source")
    from .participant_operations import OperationResult, compile_operations
    proposal = OperationResult.model_validate({"route": "related", "draft": 1, "ask": None,
                                              "ops": deepcopy(audit["proposedOperations"])})
    bindings = edit.semantic_metrics.get("personBindings")
    if not isinstance(bindings, dict):
        raise ValueError("pending_resolution_person_binding_missing")
    proposal._bound_person_refs = deepcopy(bindings)
    expected, _ = compile_operations(proposal, context, [draft], resolver)
    if expected.action != "edit" or not expected.pending_resolutions:
        raise ValueError("pending_resolution_protocol_conflict")
    # Recommendation preparation has one declared derived effect: a purpose
    # change refreshes an already requested Agent recommendation.
    if expected.purpose is not None and expected.purpose != draft.purpose and draft.agent_policy == "requested":
        expected.refresh_agents = True
    excluded = {"semantic_metrics"}
    if expected.model_dump(exclude=excluded) != edit.model_dump(exclude=excluded):
        raise ValueError("pending_resolution_effect_mismatch")
    return [deepcopy(registry[identifier]) for identifier in ids]


def _validate_completed_quantity_scope(original, linked, draft, edit):
    """Verify stored typed quantities, never derive completion from source prose.

    An explicit complete assertion must satisfy every known quantity slot.
    Unknown opaque text has no slots to validate. Partial resolution deliberately
    does not call this: prerequisites may progress without fulfilling a slot.
    """
    if "quantityRequirements" not in original:
        return
    from .participant_quantity_requirements import FIELD_SUBJECT, valid_slot
    slots = original["quantityRequirements"]
    if (not isinstance(slots, list) or not slots or not all(valid_slot(slot) for slot in slots)
            or len({slot["field"] for slot in slots}) != len(slots)
            or original.get("quantityTargets") != sorted({FIELD_SUBJECT[slot["field"]] for slot in slots})):
        raise PendingResolutionConflict("pending_resolution_quantity_scope_invalid")

    def covers(slot, operation):
        subject = FIELD_SUBJECT[slot["field"]]
        if operation.get("op") != "count" or operation.get("target") != subject:
            return False
        relation, value = slot["relation"], slot["value"]
        mode, proposed = operation.get("mode"), operation.get("value")
        actual = (draft.agent_limit if slot["field"] == "max_agents" else
                  _stored_agent_target(draft) if slot["field"] == "target_agents" else getattr(draft, slot["field"]))
        if relation == "max":
            return mode == "max" and proposed == value and actual == value
        if relation == "exact":
            # A declared delta can achieve an existing absolute target. The
            # compiler already bound its current base and fulfilled() checked
            # the final effect; this does not rewrite either relation.
            return mode in {"exact", "delta"} and actual == value
        if relation == "delta":
            # Stored delta slots contain no historical absolute base. Only an
            # explicit same-delta restatement can complete them; do not infer
            # equivalence from an unrelated exact value or a historical number.
            return mode == "delta" and proposed == value and actual == getattr(edit, slot["field"])
        if relation in {"clear_max", "clear_target"}:
            cleared = 8 if slot["field"] == "max_agents" else None
            # Clearing a target still means stored None, not setting a zero
            # target. Never let the zero read-view alter a clear operation.
            stored = draft.agent_limit if slot["field"] == "max_agents" else getattr(draft, slot["field"])
            return mode in {relation, "clear"} and proposed is None and stored == cleared
        return False

    if not all(any(covers(slot, operation) for operation in linked) for slot in slots):
        raise PendingResolutionConflict("pending_resolution_quantity_scope_unfulfilled")


def finish_quantity_bookkeeping(context, draft, edit):
    """Retire fully restated typed slots only after their exact effects persist.

    GF-26 compatibility: this is execution-derived bookkeeping, not an invented
    resolve_pending proposal. Opaque sources, partial progress and deltas need
    explicit completion/withdrawal. No source language participates here.
    """
    audit = edit.semantic_metrics.get("decisionAudit")
    if (edit.action != "edit" or edit.pending_resolutions or not isinstance(audit, dict)
            or audit.get("outcome") not in {"validated", "no_effect"}
            or not isinstance(audit.get("proposedOperations"), list)):
        return draft.pending_requirements, []
    from .participant_quantity_requirements import FIELD_SUBJECT, valid_slot
    retained, completed = [], []
    for original in draft.pending_requirements:
        slots = original.get("quantityRequirements")
        if (original.get("reason") not in {"count", "count_base"} or original.get("opaque")
                or original.get("resolutionProgress") or not isinstance(slots, list) or not slots
                or not all(valid_slot(slot) for slot in slots)
                or set(original) - {"id", "text", "originalText", "reason", "messageId",
                                    "sourceTruncated", "quantityTargets", "quantityRequirements"}):
            retained.append(original)
            continue
        linked = []
        indices = []
        for index, operation in enumerate(audit["proposedOperations"], 1):
            if not isinstance(operation, dict) or operation.get("op") != "count":
                continue
            if any(isinstance(slot, dict) and slot.get("relation") != "delta"
                   and operation.get("target") == FIELD_SUBJECT.get(slot.get("field"))
                   and operation.get("mode") == slot.get("relation")
                   and operation.get("value") == slot.get("value") for slot in slots):
                linked.append(operation)
                indices.append(index)
        try:
            _validate_completed_quantity_scope(original, linked, draft, edit)
        except PendingResolutionConflict:
            retained.append(original)
            continue
        if (any(slot["field"] in {"target_agents", "max_agents"} for slot in slots)
                and edit.refresh_agents and (edit._recommendation_failure or draft.agent_recommendation_error)):
            retained.append(original)
            continue
        completed.append({"kind": "typed_quantity_restatement", "executionDerived": True,
            "requirementId": original.get("id"), "messageId": context.message_id,
            "sourceDigest": pending_source_digest(original), "originalRequirement": deepcopy(original),
            "operationIndices": indices, "matchedOperations": deepcopy(linked)})
    return retained, completed


def finish_pending_resolutions(context, prior, draft, edit, resolver, originals):
    """Finish explicit restatements only after their actual effects are valid.

    Partial progress keeps the full original opaque source. Completeness is an
    explicit model assertion, not a backend inference from text similarity.
    This does not re-execute old operations or implicitly create any group.
    """
    if not edit.pending_resolutions:
        return draft.pending_requirements, []
    # The compiler/transaction revalidation already verified this exact map
    # against the current scoped directory. Do not regenerate p numbers from a
    # smaller draft projection and accidentally bind another valid person.
    refs = edit.semantic_metrics["personBindings"]
    operations = edit.semantic_metrics["decisionAudit"]["proposedOperations"]
    human_ids = {person.directory_id for person in draft.participants if person.kind == "human"}

    def person(raw):
        if raw in refs:
            return refs[raw]
        matches = resolver.resolve(raw, context)
        return str(matches[0]["id"]) if len(matches) == 1 else None

    def present(raw):
        identifier = person(raw)
        return identifier is not None and identifier in human_ids

    def absent(raw):
        identifier = person(raw)
        return identifier not in human_ids if identifier is not None else raw not in draft.references

    def fulfilled(operation):
        kind, target, mode, value = (operation.get(key) for key in ("op", "target", "mode", "value"))
        if kind == "set":
            field = {"name": "display_name", "purpose": "purpose", "agentPolicy": "agent_policy"}.get(target)
            if not field or mode == "keep" or getattr(draft, field) != value:
                return False
            return not (target == "agentPolicy" and value == "requested" and draft.agent_recommendation_error)
        if kind == "members":
            if not isinstance(value, list):
                return False
            if mode == "add":
                return all(present(raw) for raw in value)
            if mode == "remove":
                return all(absent(raw) for raw in value)
            if mode == "replace":
                return len(value) == 2 and absent(value[0]) and present(value[1])
            if mode == "keep":
                expected = {person(raw) for raw in value}
                return None not in expected and human_ids == expected | {context.requester_id}
            return False
        if kind == "answer_identity":
            return (isinstance(value, list) and len(value) == 2 and present(value[1])
                    and any(binding.get("questionId") == value[0]
                            and binding.get("candidateId") in human_ids
                            for binding in edit.semantic_metrics.get("identityQuestionBindings", [])))
        if kind == "count":
            fields = {"agent": ("target_agents", "max_agents"), "human": ("target_humans", "max_humans"),
                      "total": ("target_total_members", "max_total_members")}.get(target)
            if fields is None or mode.startswith("keep"):
                return False
            exact, maximum = fields
            if target == "agent" and edit.refresh_agents and (edit._recommendation_failure or draft.agent_recommendation_error):
                return False
            cap = draft.agent_limit if target == "agent" else getattr(draft, maximum)
            if mode in {"exact", "delta"}:
                expected = value if mode == "exact" else getattr(edit, exact)
                actual = _stored_agent_target(draft) if target == "agent" else getattr(draft, exact)
                return expected is not None and actual == expected
            if mode == "max":
                return cap == value
            if mode == "clear_target":
                return getattr(draft, exact) is None
            if mode == "clear_max":
                return cap == (8 if target == "agent" else None)
            return mode == "clear" and getattr(draft, exact) is None and cap == (8 if target == "agent" else None)
        if kind == "select":
            proposals = prior.agent_recommendation.recommendations if prior.agent_recommendation else []
            if type(value) is not int or not 1 <= value <= len(proposals) or draft.agent_recommendation_error:
                return False
            return (draft.selected_agent_recommendation_id == proposals[value - 1].id
                    and set(draft.selected_agent_ids) == {agent.agent_id for agent in proposals[value - 1].agents})
        return False

    completed, progress, resolution_audit = set(), {}, []
    for resolution, original in zip(edit.pending_resolutions, originals):
        linked = [operations[index - 1] for index in resolution.operation_indices]
        if not all(fulfilled(operation) for operation in linked):
            raise PendingResolutionConflict("pending_resolution_effect_unfulfilled")
        if resolution.mode == "complete":
            _validate_completed_quantity_scope(original, linked, draft, edit)
        event = {"requirementId": resolution.requirement_id, "mode": resolution.mode,
                 "operationIndices": resolution.operation_indices, "messageId": context.message_id,
                 "revision": draft.revision, "sourceDigest": resolution.source_digest}
        resolution_audit.append({**event, "originalRequirement": original, "linkedOperations": deepcopy(linked)})
        if resolution.mode == "complete":
            completed.add(resolution.requirement_id)
        else:
            progress[resolution.requirement_id] = event
    from .participant_recovery import pending_items
    retained = []
    # IDs are taken from the original scope, not regenerated after progress.
    for item in draft.pending_requirements:
        copy = deepcopy(item)
        if not copy.get("id"):
            projected = prior.model_copy(update={"pending_requirements": [copy]})
            copy["id"] = pending_items(projected)[0]["id"]
        if copy["id"] in completed:
            continue
        if copy["id"] in progress:
            copy["resolutionProgress"] = [*copy.get("resolutionProgress", []), progress[copy["id"]]][-8:]
        retained.append(copy)
    return retained, resolution_audit


def _literal_member_objects(clause):
    """Inert compatibility hook: source prose no longer creates pending people."""
    return None


def _quantity_targets(text):
    """Inert compatibility hook: quantity subjects must be model-declared."""
    return set()


def _agent_quantity_only(clause):
    """Legacy pending prose cannot establish an Agent quantity or count base."""
    return False


def pending_requirement(context, edit):
    """Record failure without turning an error code into a semantic decision.

    Once parsing/validation fails, retain the complete source under one opaque
    record regardless of its wording. This uniform failure policy does not
    classify the source as an add/remove/count request.
    """
    if edit.action != "clarify":
        return None
    if readonly_failure(context, edit):
        return None
    metrics = edit.semantic_metrics
    if metrics.get("constraintField"):
        from .participant_field_constraints import pending_constraint
        return pending_constraint(context, metrics["constraintField"], metrics.get("decisionAudit"))
    from .participant_quantity_requirements import from_state_rejection
    structured = from_state_rejection(context, edit)
    if structured is not None:
        return structured
    code = metrics.get("rejectionCode")
    audit = metrics.get("decisionAudit")
    rejected = isinstance(audit, dict) and audit.get("outcome") == "rejected"
    if not (rejected or metrics.get("failureCategory") or code in {
            "name", "identity", "count", "count_base", "proposal", "evidence", "protocol"}):
        return None
    source = context.text.strip()
    if not source:
        return None
    text = source[:1600]
    return {"text": text, "originalText": text, "reason": "unresolved",
            "messageId": context.message_id, "opaque": True,
            "sourceFailureCode": code or metrics.get("failureCategory") or "rejected",
            "sourceTruncated": len(source) > 1600}


def resolve_requirements(requirements, context, edit, resolver):
    """Resolve explicit stored scope from accepted edits, never from new prose.

    The caller runs this inside its revision-checked transaction. An eventual
    execution failure rolls pending changes back with the entire edit.
    Opaque/legacy untyped records require explicit ID withdrawal by the host.
    """
    if getattr(edit, "pending_resolutions", []):
        # This batch names its completion scope explicitly. Ordinary field
        # bookkeeping must not erase a partial or unmentioned requirement first.
        return deepcopy(requirements)
    if getattr(edit, "discard_pending_requirement", False) and len(requirements) == 1:
        return []
    retained = []
    for original in requirements:
        requirement = deepcopy(original)
        if requirement.get("opaque") is True:
            retained.append(requirement)
            continue
        reason = requirement.get("reason")
        resolved = False
        if reason == "field_constraint":
            from .participant_field_constraints import resolve_constraint
            requirement, resolved = resolve_constraint(requirement, context, edit)
        elif reason in {"count", "count_base"} and "quantityRequirements" in requirement:
            metrics = getattr(edit, "semantic_metrics", {})
            if (isinstance(metrics.get("decisionAudit"), dict)
                    or isinstance(metrics.get("proposedLegacyEdit"), dict)):
                # Defer model bookkeeping until actual final effects are known;
                # a same-field write alone cannot prove completion. The finish
                # step permits exact full typed restatements, not arbitrary new
                # values. Direct APIs retain explicit replacement compatibility.
                retained.append(requirement)
                continue
            from .participant_quantity_requirements import resolve_scoped
            requirement, resolved = resolve_scoped(requirement, edit)
        elif reason == "name" and "namePending" in requirement:
            # Legacy explicit name scope may resolve, but directionless member
            # references or unknown siblings cannot be guessed from prose.
            from .participant_names import MAX_NAME_LENGTH
            if (getattr(edit, "display_name", None) is not None
                    and 1 <= len(edit.display_name.strip()) <= MAX_NAME_LENGTH):
                requirement["namePending"] = False
            resolved = (not requirement["namePending"] and not requirement.get("references")
                        and requirement.get("opaque") is False)
        elif reason == "identity" and requirement.get("references"):
            # A current structured identity answer binds an unresolved reference
            # to a candidate. Generic add/remove cannot infer an old direction.
            answered = {binding.get("reference") for binding in
                        getattr(edit, "semantic_metrics", {}).get("identityQuestionBindings", [])
                        if binding.get("candidateId") in getattr(edit, "add_references", [])}
            remaining = [ref for ref in requirement["references"] if ref not in answered]
            if len(remaining) != len(requirement["references"]):
                requirement["references"] = remaining
                resolved = not remaining
        if not resolved:
            retained.append(requirement)
    return retained
