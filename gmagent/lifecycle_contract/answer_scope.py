"""Exact existing-work answer eligibility, not a reply/content rewrite."""
from . import selected_version
from ..intent_shared.directory_identity import same_directory_identity


def permits_lifecycle_answer(observation, payload, indexes=(), *, explicit_target=False):
    if selected_version() in {'i16', 'i17'}:
        from .narrow import scope
        if scope(observation, payload) is None:
            return False
    if selected_version() not in {"i13", "i14", "i16", "i17"} or observation.execution_followup not in {
        "compatible_update", "status_query", "result_query", "failure_query",
    }:
        return False
    deltas = observation.task_deltas
    if any(index < 0 or index >= len(deltas) for index in indexes):
        return False
    links = [*deltas, *observation.context_links]
    if not links or any(item.link_type not in {"task", "candidate"}
                        or not item.link_id for item in links):
        return False
    refs = {f"{item.link_type}:{item.link_id}" for item in links}
    facts = payload.get("trusted_action_facts") or {}
    envelopes = [item for item in facts.get("execution_envelopes") or []
                 if refs.issubset(item.get("source_work_refs") or [])]
    if explicit_target:
        targets = facts.get("explicit_agent_refs") or []
        if not targets:
            return False
        directory = payload.get("group_directory") or []
        envelopes = [item for item in envelopes if all(
            same_directory_identity(target, item.get("target_agent"), directory,
                                    actor_type="agent")
            for target in targets
        )]
    # A missing result is itself reportable. This identity guard never judges
    # or rewrites answer wording; the model must respect the supplied evidence.
    return bool(envelopes)


__all__ = ["permits_lifecycle_answer"]
