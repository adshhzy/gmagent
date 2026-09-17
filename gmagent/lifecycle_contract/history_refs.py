"""Exact work association for history; never evidence of an answered question."""
from ..domain_contracts.work_lineage import canonical_work_ref
from . import selected_version


def observation_work_refs(observation, work_items):
    """Include typed IDs and their persisted canonical lineage, not titles."""
    refs = set()
    for item in (*observation.task_deltas, *observation.context_links):
        if item.link_type not in {"task", "candidate"} or not item.link_id:
            continue
        refs.add(f"{item.link_type}:{item.link_id}")
        refs.add(canonical_work_ref(
            work_items, link_type=item.link_type, link_id=item.link_id,
        ))
    return refs


def query_context_work_refs(observation, work_items):
    """Associate no-Delta decisions with known context links only in I1.3.

    These refs locate conversational context. They do not mark linked questions
    answered, close obligations or attest to message delivery.
    """
    if selected_version() not in {"i13", "i14"} or observation.task_deltas:
        return []
    known = {(str(item.get("type")), str(item.get("id"))) for item in work_items}
    return list(dict.fromkeys(
        canonical_work_ref(work_items, link_type=link.link_type, link_id=link.link_id)
        for link in observation.context_links
        if link.link_type in {"task", "candidate"} and link.link_id
        and (link.link_type, str(link.link_id)) in known
    ))
