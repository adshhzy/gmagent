"""Scope a lifecycle contract by typed references, never by message wording."""
from copy import deepcopy

from . import enabled, selected_version


def lifecycle_action_scope(observation, payload):
    if selected_version() in {'i16', 'i17'}:
        from .narrow import scope
        return scope(observation, payload)
    if not enabled():
        return None
    facts = payload.get("trusted_action_facts") or {}
    delta_refs = {
        f"{delta.link_type}:{delta.link_id}"
        for delta in observation.task_deltas
        if delta.link_type in {"candidate", "task"} and delta.link_id
    }
    refs = delta_refs | {
        f"{link.link_type}:{link.link_id}"
        for link in observation.context_links
        if link.link_type in {"candidate", "task"} and link.link_id
    }
    envelopes = [item for item in facts.get("execution_envelopes") or []
                 if refs.intersection(item.get("source_work_refs") or [])]
    if not envelopes:
        return None
    followup = observation.execution_followup
    requested_update = bool(
        any(delta.event_type == "update" and delta.field_ops
            and f"{delta.link_type}:{delta.link_id}" in delta_refs
            and any(f"{delta.link_type}:{delta.link_id}" in item.get("source_work_refs", [])
                    for item in envelopes)
            for delta in observation.task_deltas)
        and any(act.act_type in {"request", "refine"}
                and act.requested_service in {"agent_execution", "work_change", "work_execution"}
                for act in observation.message_acts)
    )
    if followup == "none" and not requested_update:
        return None
    return {
        "version": selected_version(), "phase": "before_plan_commit",
        "execution_followup": followup,
        "source_work_refs": sorted(refs.intersection({
            ref for item in envelopes for ref in item.get("source_work_refs") or []
        })),
        "execution_receipts": [_receipt(item, facts) for item in envelopes],
    }


def attach_lifecycle_facts(payload, observation):
    scope = lifecycle_action_scope(observation, payload)
    if scope is not None:
        payload = deepcopy(payload)
        payload["trusted_action_facts"]["lifecycle_contract"] = scope
    return payload


def acknowledgement_delta_indexes(observation, payload):
    """Allow a reply beside an exact lifecycle effect, not a new work action."""
    from .receipt_contract import enabled as receipt_enabled
    if selected_version() in {'i16', 'i17'}:
        scope = lifecycle_action_scope(observation, payload)
        refs = set(scope['source_work_refs']) if scope else set()
        return frozenset(i for i, d in enumerate(observation.task_deltas)
            if f'{d.link_type}:{d.link_id}' in refs)
    if receipt_enabled():
        # Only permits an accompanying model-authored answer, never an execution.
        return frozenset(range(len(observation.task_deltas)))
    if observation.execution_followup not in {"retry", "reassign", "destructive_change"}:
        return frozenset()
    scope = lifecycle_action_scope(observation, payload)
    if scope is None:
        return frozenset()
    refs = set(scope["source_work_refs"])
    return frozenset(index for index, delta in enumerate(observation.task_deltas)
                     if f"{delta.link_type}:{delta.link_id}" in refs)


def _receipt(envelope, facts):
    if selected_version() == "i14":
        from .facts_v14 import receipt
        return receipt(envelope, facts)
    if selected_version() == "i13":
        from .facts_v13 import receipt
        return receipt(envelope, facts)
    refreshable = bool(set(envelope.get("source_work_refs") or []).intersection(
        facts.get("refreshable_execution_work_refs") or []
    ))
    unapplied = envelope.get("source_update_sync") == "not_applied"
    return {
        "agent_task_id": envelope.get("agent_task_id"),
        "status": envelope.get("status"),
        "source_work_refs": deepcopy(envelope.get("source_work_refs") or []),
        "source_update_mode": (
            "recorded_not_applied" if unapplied else
            "snapshot_refresh_after_validated_commit" if refreshable else
            "no_executor_update_acknowledgement"
        ),
        "executor_hot_update_available": False,
        **({"pending_source_revision": envelope["pending_source_revision"]}
           if "pending_source_revision" in envelope else {}),
        "result_evidence": deepcopy(envelope.get("result")),
    }


__all__ = ["acknowledgement_delta_indexes", "attach_lifecycle_facts", "lifecycle_action_scope"]
