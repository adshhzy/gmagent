"""Source-proven answers to current questions, never general identity inference.

A binding only resolves one already requested ambiguous person. It is not an
invitation, a replacement of an existing person, or permission from old prose.
"""
from __future__ import annotations

import re
import time


def identity_binding(context, draft, resolver):
    from .continuation import is_recent
    from .participant_operations import _non_assertive

    if (not 1 <= len(context.text) <= 1600 or draft is None or draft.status in {"created", "cancelled", "blocked"}
            or draft.dialogue_state != "active" or not is_recent(draft)
            or draft.last_related_at > time.time()
            or any(getattr(context, key) != getattr(draft, key) for key in
                   ("tenant_id", "platform", "origin_group_key", "requester_id"))
            or _non_assertive(context.text) or re.search(r"同事说|朋友说", context.text)):
        return None
    fields = {q.get("field") for q in draft.pending_questions if q.get("revision") == draft.revision}
    references = set()
    if "human_identity" in fields:
        references.update(u.get("reference") for u in draft.unresolved
                          if u.get("status") == "ambiguous" and len(u.get("candidates", [])) > 1)
    if "pending_amendment" in fields:
        references.update(r for item in draft.pending_requirements if item.get("reason") == "identity"
                          and not item.get("opaque") for r in item.get("references", []))
    proved = set()
    text = context.text.strip().rstrip("。！! ")
    for reference in references:
        if not isinstance(reference, str) or not 2 <= len(reference) <= 60:
            continue
        people = resolver.resolve(reference, context)
        if len(people) < 2:
            continue
        for person in people:
            # Entire aliases must resolve uniquely in the CURRENT host roster.
            names = [str(a) for a in person.get("aliases", []) if a != person["id"]
                     and len(str(a)) >= 2 and {p["id"] for p in resolver.resolve(a, context)} == {person["id"]}]
            roles = [str(r) for r in person.get("roleLabels", []) if len(str(r)) >= 2]
            name = "(?:" + "|".join(re.escape(n) for n in names) + ")" if names else r"(?!)"
            role = "(?:" + "|".join(re.escape(r) for r in roles) + ")" if roles else r"(?!)"
            ref = re.escape(reference)
            # No optional arbitrary tail: a second edit or a negation is not
            # discarded just because one known name happens to occur first.
            pattern = (rf"(?:(?:(?:就选|选|就是|我要的是){name}|{ref}(?:就选|选|要){name})(?:那个|这位|那位)?|"
                       rf"{ref}(?:就选|选|要){role}(?:的|那个|这位)?(?:[，,]名单里(?:那个|那位){name})?)")
            if re.fullmatch(pattern, text):
                proved.add((reference, str(person["id"])))
    if len(proved) != 1:
        return None
    reference, identifier = proved.pop()
    return {"reference": reference, "candidateId": identifier, "revision": draft.revision}


def identity_operation(op, binding, context, refs, resolver):
    """Require the model's objects to agree; never drop a wrong sibling/value."""
    if (not binding or op.op != "members" or op.target not in {None, "human", "members"}
            or op.mode not in {"add", "replace"} or not isinstance(op.value, list)):
        return False
    values = op.value
    if op.mode == "replace":
        if len(values) != 2 or values[0] != binding["reference"]:
            return False
        values = values[1:]
    if len(values) != 1 or not isinstance(values[0], str):
        return False
    people = [refs[values[0]]] if values[0] in refs else resolver.resolve(values[0], context)
    return len(people) == 1 and str(people[0]["id"]) == binding["candidateId"]


def deferred_review_reason(op, operations, context, draft):
    """'I still need to check' explains a pause; 'show me' remains a query."""
    from .participant_operations import _control_authorized, _operation_clauses
    if (op.op != "query" or op.mode != "status" or op.target is not None or op.value is not None
            or not re.fullmatch(r"我(?:还要|还需要|还没)(?:核对|看完)(?:一下|名单|方案)?", op.evidence)):
        return False
    clauses = _operation_clauses(context, op.evidence)
    if clauses != [op.evidence]:
        return False
    return any(item.op == "control" and item.mode == "pause" and item.target is None and item.value is None
               and item.evidence in context.text and _control_authorized(item, context, draft)
               for item in operations)


def requester_inclusion(op, context, draft, refs, resolver):
    """An already included requester is a scope qualifier, not another write."""
    from .participant_operations import _mutation_blocked, _operation_clauses
    if (draft is None or op.op != "members" or op.mode != "add" or op.target not in {None, "human", "members"}
            or not isinstance(op.value, list) or len(op.value) != 1 or not isinstance(op.value[0], str)
            or not re.fullmatch(r"(?:也)?包括我(?:自己|在内)?", op.evidence)
            or _operation_clauses(context, op.evidence) != [op.evidence] or _mutation_blocked(context, op)
            or draft.requester_id != context.requester_id
            or context.requester_id not in {p.directory_id for p in draft.participants if p.kind == "human"}):
        return False
    people = [refs[op.value[0]]] if op.value[0] in refs else resolver.resolve(op.value[0], context)
    return len(people) == 1 and str(people[0]["id"]) == context.requester_id
