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
        and (operation.value is None or (isinstance(operation.value, list)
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
                return expected is not None and getattr(draft, exact) == expected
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
            raise ValueError("pending_resolution_effect_unfulfilled")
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
