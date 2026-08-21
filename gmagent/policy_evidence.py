from __future__ import annotations

"""Pure typed evidence used by the deterministic policy compiler.

The functions in this module deliberately do not parse the original message
text.  Language understanding belongs to the model contract; policy consumes
only canonical observations plus verified directory identity.  Keeping these
small projections outside ``engine.py`` prevents another free-text repair lane
from growing inside the orchestration method.
"""

from typing import Any, Iterable

from .group_member_policy import is_human_member, member_references


def _is_typed_time_fact(value: Any) -> bool:
    """Recognize an explicit time scope in a typed semantic key only."""

    key = str(value or "").strip().casefold()
    if not key:
        return False
    segments = {
        item
        for item in key.replace("-", ".").replace("_", ".").split(".")
        if item
    }
    return bool(segments.intersection({
        "deadline", "due", "eta", "milestone", "checkpoint", "time",
    }))


def typed_human_delivery_proposal_in_progress(
    result: Any,
    *,
    author: str | None,
    author_id: str | None,
    message_id: str | None = None,
    group_members: Iterable[dict[str, Any]],
) -> bool:
    """Return whether a known human is already advancing a bounded delivery.

    A durable ``open/refine`` observation that contains both a deliverable and
    a deadline proves more than an unowned question: a human contributor is
    actively proposing a concrete handoff and the group should get a chance to
    answer its remaining choice without GM echoing the question immediately.
    Pure scope questions (no committed deliverable/deadline) remain eligible
    for a GM clarification obligation.
    """

    actor_keys = {
        str(author or "").strip().casefold(),
        str(author_id or "").strip().casefold(),
    } - {""}
    known_human = any(
        is_human_member(member)
        and actor_keys.intersection({
            value.casefold() for value in member_references(member)
        })
        for member in group_members
        if isinstance(member, dict)
    )
    if not known_human:
        return False

    current_message_id = str(message_id or "").strip()
    current_human_delivery_act = any(
        str(getattr(act, "semantic_kind", ""))
        in {"durable_work", "task_update"}
        and str(getattr(act, "operation", "")) in {"open", "refine"}
        and (
            not current_message_id
            or current_message_id
            in {
                str(value or "").strip()
                for value in getattr(act, "evidence_message_ids", None) or []
            }
        )
        for act in getattr(result, "message_acts", None) or []
    )

    for act in getattr(result, "message_acts", None) or []:
        if str(getattr(act, "semantic_kind", "")) not in {
            "durable_work",
            "task_update",
        }:
            continue
        if str(getattr(act, "operation", "")) not in {"open", "refine"}:
            continue
        fact_keys = {
            str(getattr(fact, "key", ""))
            for fact in getattr(act, "fact_updates", None) or []
        }
        if {"deliverable", "deadline"}.issubset(fact_keys):
            return True

    # Some providers correctly preserve a person's bounded contribution in the
    # TaskDelta lane but omit the duplicate MessageAct fact projection.  Exact
    # existing-work identity + the author as participant/owner + a typed
    # execution step is still sufficient evidence that a human is already
    # advancing the work.  Do not inspect the step's prose or infer a deadline;
    # delayed follow-up remains the obligation ledger's responsibility.
    for event in getattr(result, "task_events", None) or []:
        event_link_type = str(getattr(event, "link_type", ""))
        work_relation = str(getattr(event, "work_relation", ""))
        parent_link_type = str(getattr(event, "parent_link_type", ""))
        parent_link_id = str(getattr(event, "parent_link_id", "") or "").strip()
        exact_existing_work = bool(
            event_link_type in {"candidate", "task"}
            and str(getattr(event, "link_id", "") or "").strip()
        )
        exact_child_of_existing_work = bool(
            event_link_type == "new_intent"
            and work_relation == "child_work"
            and parent_link_type in {"candidate", "task", "goal"}
            and parent_link_id
        )
        if not (exact_existing_work or exact_child_of_existing_work):
            continue
        if str(getattr(event, "event_type", "")) in {
            "block", "cancel", "approval_required",
        }:
            continue
        if str(getattr(event, "formation_signal", "")) in {
            "task_rejected", "task_confirmed",
        }:
            continue
        description = getattr(event, "task_description", None)
        participant_keys = {
            str(value or "").strip().casefold()
            for value in [
                getattr(description, "owner", None),
                *(getattr(description, "participants", None) or []),
            ]
            if str(value or "").strip()
        }
        has_author_participation = bool(actor_keys.intersection(participant_keys))
        has_typed_deliverable = bool(
            str(getattr(description, "deliverable", "") or "").strip()
            or any(
                str(getattr(item, "field", "")) == "deliverable"
                and str(getattr(item, "operation", ""))
                in {"add", "set", "supersede"}
                for item in getattr(event, "field_mutations", None) or []
            )
        )
        has_typed_step = bool(
            getattr(description, "execution_steps", None)
            or any(
                str(getattr(item, "field", "")) == "execution_steps"
                and str(getattr(item, "operation", "")) in {
                    "add", "set", "supersede",
                }
                for item in getattr(event, "field_mutations", None) or []
            )
        )
        if has_author_participation and has_typed_step:
            return True
        # The provider may preserve a bounded human contribution without
        # repeating the actor as a participant. A current-message durable-work
        # act plus an exact existing-work delta containing both an execution
        # step and its typed time slot still proves that the group is actively
        # negotiating a concrete human delivery. This is enough to suppress an
        # immediate GM echo, but it does not resolve or authorize the task.
        event_evidence = {
            str(value or "").strip()
            for value in getattr(event, "evidence_message_ids", None) or []
        }
        has_typed_time = bool(
            str(getattr(description, "deadline", "") or "").strip()
            or any(
                str(getattr(item, "operation", ""))
                in {"add", "set", "supersede"}
                and (
                    str(getattr(item, "field", "")) == "deadline"
                    or _is_typed_time_fact(
                        getattr(item, "semantic_key", None)
                    )
                )
                for item in getattr(event, "field_mutations", None) or []
            )
        )
        # A provider may project a bounded human sub-delivery as the legacy
        # existing-work scalar bundle (deliverable + owner/participant + time)
        # instead of duplicating it in MessageAct facts or execution_steps.
        # It is still typed evidence that a known human is actively advancing
        # the work. Suppressing an immediate GM echo does not accept those
        # scalar values as parent-task truth; reducer authority and identity
        # validation continue independently.
        if (
            has_author_participation
            and has_typed_deliverable
            and has_typed_time
            and (
                not current_message_id
                or current_message_id in event_evidence
            )
        ):
            return True
        if (
            has_author_participation
            and has_typed_time
            and current_message_id
            and current_message_id in event_evidence
        ):
            # A current human participant plus a typed delivery time is a
            # bounded handoff even when the provider encodes the work item in
            # the title rather than duplicating deliverable/execution_steps.
            # This only suppresses an immediate echo; it does not promote the
            # proposed scalar deadline into authoritative parent-task state.
            return True
        if (
            has_typed_step
            and has_typed_time
            and current_message_id
            and current_message_id in event_evidence
        ):
            # The current, directory-verified human authored an exact
            # existing-work delta with both a bounded execution step and time.
            # Participant duplication is optional in TaskDelta and a separate
            # MessageAct call may not run on the task-only route. This evidence
            # is sufficient to let the group answer the person's remaining
            # choice before GM echoes it.
            return True
        if (
            current_human_delivery_act
            and (has_typed_step or has_typed_deliverable)
            and has_typed_time
            and (
                not current_message_id
                or current_message_id in event_evidence
            )
        ):
            return True
    return False


def compile_formal_task_change_obligation(
    meta: dict[str, Any],
) -> dict[str, Any]:
    """Compile an approval obligation from mutation-authority verdicts.

    A non-authoritative request to expand an already formal Task's scope or
    acceptance boundary is not a normal additive fact.  The authorization
    layer labels it as a competing operation; this projection turns only that
    typed verdict into one policy input.  It does not inspect message text,
    provider prose, or guessed role names.
    """

    authorization = (
        meta.get("mutation_authorization")
        if isinstance(meta.get("mutation_authorization"), dict)
        else {}
    )
    matches: list[dict[str, Any]] = []
    for command in authorization.get("commands") or []:
        if not isinstance(command, dict):
            continue
        authority_evidence = (
            command.get("authority_evidence")
            if isinstance(command.get("authority_evidence"), dict)
            else {}
        )
        formal_work_record = bool(
            command.get("resolved_work_ref_type") == "task"
            or authority_evidence.get("formal_work_record")
        )
        if (
            not formal_work_record
            or command.get("identity_verdict") != "resolved_exact"
            or command.get("authority_verified") is True
        ):
            continue
        fields = sorted({
            str((verdict.get("operation") or {}).get("field") or "")
            for verdict in command.get("operation_verdicts") or []
            if isinstance(verdict, dict)
            and isinstance(verdict.get("operation"), dict)
            and verdict.get("verdict") == "competing"
            and "formal_task_contract_change_requires_authority"
            in {
                str(item)
                for item in verdict.get("reason_codes") or []
            }
            and str((verdict.get("operation") or {}).get("field") or "")
        })
        if not fields:
            continue
        matches.append({
            "sourceDeltaIndex": command.get("source_delta_index"),
            "workRefType": command.get("resolved_work_ref_type"),
            "workRefId": command.get("resolved_work_ref_id"),
            "blockingFields": fields,
        })
    return {
        "required": bool(matches),
        "kind": "formal_task_contract_change",
        "acceptableActions": ["ask_clarification", "group_sync"],
        "matches": matches,
    }


def compile_authorized_state_effect_plan(
    meta: dict[str, Any],
) -> dict[str, Any]:
    """Compile exact, authorized Task mutations into persistence effects.

    The provider reports semantic operations such as ``require_confirmation``;
    it does not own the database write decision.  Once the identity resolver and
    mutation-authority compiler agree that every proposed operation targets one
    exact formal Task and is authorized, the compatibility merger may commit the
    update directly.  Keeping that verdict in a separate plan avoids rewriting
    the model's TaskDelta and makes the authority boundary auditable.
    """

    authorization = (
        meta.get("mutation_authorization")
        if isinstance(meta.get("mutation_authorization"), dict)
        else {}
    )
    effects: list[dict[str, Any]] = []
    for command in authorization.get("commands") or []:
        if not isinstance(command, dict):
            continue
        accepted = [
            operation
            for operation in command.get("accepted_ops") or []
            if isinstance(operation, dict)
        ]
        if not (
            command.get("resolved_work_ref_type") == "task"
            and command.get("resolved_work_ref_id")
            and command.get("identity_verdict") == "resolved_exact"
            and command.get("authority_verified") is True
            and command.get("eligible_for_reducer") is True
            and accepted
            and not command.get("competing_ops")
            and not command.get("rejected_ops")
            and str(command.get("event_type") or "")
            not in {"cancel", "block", "approval_required"}
        ):
            continue
        effects.append({
            "sourceDeltaIndex": command.get("source_delta_index"),
            "effect": "commit_update",
            "workRefType": "task",
            "workRefId": command.get("resolved_work_ref_id"),
            "acceptedFields": sorted({
                str(operation.get("field") or "")
                for operation in accepted
                if str(operation.get("field") or "").strip()
            }),
        })
    return {
        "authority": "typed_mutation_authorization",
        "effects": effects,
    }


def compile_pending_execution_continuation(
    meta: dict[str, Any],
    *,
    tasks: dict[str, dict[str, Any]] | None = None,
    active_agent_tasks: Iterable[dict[str, Any]] = (),
) -> dict[str, Any]:
    """Recognize an authorized update that completes a deferred Agent contract.

    A prior policy decision can select an Agent for system planning while the
    execution-effect gate waits for a missing contract field.  A later exact,
    authorized Task update must resume that same intent instead of depending on
    the provider to repeat the original execution request.  This projection uses
    only persisted assignment metadata and the typed state-effect plan.
    """

    task_records = tasks or {}
    active_source_ids = {
        str(item.get("source_task_id") or "").strip()
        for item in active_agent_tasks
        if isinstance(item, dict)
        and str(item.get("status") or "")
        not in {"completed", "cancelled", "failed", "rejected"}
        and str(item.get("source_task_id") or "").strip()
    }
    matches: list[dict[str, Any]] = []
    effect_plan = (
        meta.get("state_effect_plan")
        if isinstance(meta.get("state_effect_plan"), dict)
        else compile_authorized_state_effect_plan(meta)
    )
    for effect in effect_plan.get("effects") or []:
        if not isinstance(effect, dict) or effect.get("effect") != "commit_update":
            continue
        task_id = str(effect.get("workRefId") or "").strip()
        task = task_records.get(task_id)
        if not task_id or not isinstance(task, dict) or task_id in active_source_ids:
            continue
        assignment = (
            task.get("execution_assignment")
            if isinstance(task.get("execution_assignment"), dict)
            else {}
        )
        missing_fields = {
            str(value or "").strip()
            for value in task.get("missing_fields") or []
            if str(value or "").strip()
        }
        accepted_fields = {
            str(value or "").strip()
            for value in effect.get("acceptedFields") or []
            if str(value or "").strip()
        }
        selected_for_system_planning = bool(
            assignment.get("status") == "selected_for_planning"
            and assignment.get("source") == "capability_resolver"
            and str(assignment.get("owner") or "").strip()
        )
        completes_deferred_field = bool(
            accepted_fields.intersection(missing_fields)
            or (
                "deadline" in accepted_fields
                and "deadline" in missing_fields
            )
        )
        if not (selected_for_system_planning and completes_deferred_field):
            continue
        matches.append({
            "sourceDeltaIndex": effect.get("sourceDeltaIndex"),
            "taskId": task_id,
            "targetAgent": assignment.get("owner"),
            "completedFields": sorted(
                accepted_fields.intersection(missing_fields)
            ),
        })
    return {
        "eligible": bool(matches),
        "kind": "deferred_agent_contract_continuation",
        "authority": "persisted_execution_assignment_and_typed_mutation",
        "matches": matches,
    }


def compile_guarded_high_risk_execution(
    result: Any,
    meta: dict[str, Any],
    *,
    root_indexes: set[int] | None = None,
) -> dict[str, Any]:
    """Authorize only a fully bounded, typed incident-orchestration envelope.

    This is deliberately narrower than generic high-risk work. It does not
    authorize a privileged operation from prose. It recognizes that a
    directory-authorized decision has confirmed an incident-response root and
    supplied both a prerequisite gate and a bounded execution/delivery
    contract. The task graph may then be dispatched; its prerequisite remains
    part of the graph and is not treated as already satisfied.
    """

    authorization = (
        meta.get("mutation_authorization")
        if isinstance(meta.get("mutation_authorization"), dict)
        else {}
    )
    events = list(getattr(result, "task_events", None) or [])
    selected = (
        set(root_indexes)
        if root_indexes is not None
        else set(range(len(events)))
    )
    commands_by_index = {
        int(command.get("source_delta_index")): command
        for command in authorization.get("commands") or []
        if isinstance(command, dict)
        and isinstance(command.get("source_delta_index"), int)
    }
    matches: list[dict[str, Any]] = []
    for index in sorted(selected):
        if index < 0 or index >= len(events):
            continue
        event = events[index]
        command = commands_by_index.get(index)
        if not isinstance(command, dict):
            continue
        accepted_fields = {
            str(operation.get("field") or "")
            for operation in command.get("accepted_ops") or []
            if isinstance(operation, dict)
        }
        bounded_contract = bool(
            "deadline" in accepted_fields
            and accepted_fields.intersection({
                "deliverable", "acceptance_criteria",
            })
            and accepted_fields.intersection({
                "dependency", "execution_steps",
            })
        )
        if not (
            str(getattr(event, "task_kind", "")) == "incident_response"
            and str(getattr(event, "formation_signal", ""))
            == "task_confirmed"
            and command.get("identity_verdict") == "resolved_exact"
            and command.get("authority_verified") is True
            and command.get("eligible_for_reducer") is True
            and not command.get("competing_ops")
            and not command.get("rejected_ops")
            and bounded_contract
        ):
            continue
        matches.append({
            "sourceDeltaIndex": index,
            "workRefType": command.get("resolved_work_ref_type"),
            "workRefId": command.get("resolved_work_ref_id"),
            "acceptedContractFields": sorted(accepted_fields),
        })
    return {
        "eligible": bool(matches),
        "kind": "guarded_incident_orchestration",
        "authority": "typed_mutation_authorization",
        "matches": matches,
    }


__all__ = [
    "compile_authorized_state_effect_plan",
    "compile_formal_task_change_obligation",
    "compile_guarded_high_risk_execution",
    "compile_pending_execution_continuation",
    "typed_human_delivery_proposal_in_progress",
]
