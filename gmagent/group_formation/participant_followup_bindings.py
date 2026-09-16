"""Model-selected answers bound to current questions, never language inference.

A binding only resolves one already requested ambiguous person. It is not an
invitation, a replacement of an existing person, or permission from old prose.
"""
from __future__ import annotations

import time
import hashlib


def identity_questions(context, draft, resolver):
    """Current question registry. IDs bind scope, revision and reference, not prose."""
    from .continuation import is_recent
    if (draft is None or draft.status in {"created", "cancelled", "blocked"}
            or draft.dialogue_state != "active" or not is_recent(draft)
            or draft.last_related_at > time.time()
            or any(getattr(context, key) != getattr(draft, key) for key in
                   ("tenant_id", "platform", "origin_group_key", "requester_id"))):
        return []
    fields = {q.get("field") for q in draft.pending_questions if q.get("revision") == draft.revision}
    references = set()
    if "human_identity" in fields:
        references.update(u.get("reference") for u in draft.unresolved if u.get("status") == "ambiguous")
    if "pending_amendment" in fields:
        references.update(r for item in draft.pending_requirements if item.get("reason") == "identity"
                          and not item.get("opaque") for r in item.get("references", []))
    questions = []
    for reference in sorted(r for r in references if isinstance(r, str) and 2 <= len(r) <= 60):
        people = resolver.resolve(reference, context)
        if len(people) < 2:
            continue
        key = repr((draft.tenant_id, draft.platform, draft.origin_group_key, draft.requester_id,
                    draft.id, draft.revision, reference)).encode("utf-8")
        questions.append({"id": "iq_" + hashlib.sha256(key).hexdigest()[:12],
                          "reference": reference, "candidates": people})
    return questions


def validate_identity_answer(question_id, candidate_id, evidence, context, draft, resolver):
    """Bind a proposed answer to the live registry, not a second language parser."""
    questions = identity_questions(context, draft, resolver)
    question = next((q for q in questions if q["id"] == question_id), None)
    if (question is None or not isinstance(evidence, str) or not 1 <= len(evidence) <= 120
            or evidence not in context.text):
        return None
    # The model chooses; only exact candidate membership is an execution fact.
    if candidate_id not in {str(person["id"]) for person in question["candidates"]}:
        return None
    return {"questionId": question_id, "reference": question["reference"], "candidateId": candidate_id,
            "revision": draft.revision, "evidence": evidence}

