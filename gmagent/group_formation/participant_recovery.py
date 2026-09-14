"""Stable, non-executable pending-item references and explicit withdrawal.

IDs bind a requirement to its draft. Reading legacy items never writes a draft;
withdrawal is a new revision-checked user command, not replay of old text.
"""
from __future__ import annotations

import hashlib
import json
import re


def pending_items(draft):
    items = []
    for original in draft.pending_requirements:
        item = dict(original)
        if not item.get("id"):
            identity = [draft.id, item.get("messageId"), item.get("reason"),
                        item.get("originalText", item.get("text", ""))]
            item["id"] = "pqr_" + hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest()[:16]
        items.append(item)
    return items


def identify_requirement(draft, requirement):
    projected = draft.model_copy(update={"pending_requirements": [requirement]})
    return pending_items(projected)[0]


def withdrawal_ids(text, draft):
    """None means not this grammar; [] means explicit but missing/ambiguous item."""
    if draft is None:
        return None
    text = text.strip()
    suffix = r"(?:[，,]\s*(?:其他|其余)(?:要求)?(?:保留|不变))?[。！! ]*"
    match = re.fullmatch(r"(?:请)?(?:撤回|撤销|取消)第?([0-9一二两三四五六七八九十]+)条(?:待处理要求|待办|修改要求)" + suffix, text)
    if not match:
        match = re.fullmatch(r"第([0-9一二两三四五六七八九十]+)条(?:待处理要求|待办|修改要求)(?:不要了|撤回|取消)" + suffix, text)
    items = pending_items(draft)
    if match:
        raw = match[1]
        values = {name: i for i, name in enumerate("零一二三四五六七八九十")}
        values["两"] = 2
        number = int(raw) if raw.isdigit() else values.get(raw, 0)
        return [items[number - 1]["id"]] if 1 <= number <= len(items) else []
    match = re.fullmatch(r"(?:请)?撤回(?:待处理要求|待办)\s*(pqr_[0-9a-f]{16})" + suffix, text)
    if match:
        return [match[1]] if any(item["id"] == match[1] for item in items) else []
    return None


def withdraw_items(draft, identifiers):
    items = pending_items(draft)
    if (not identifiers or len(set(identifiers)) != len(identifiers)
            or not set(identifiers).issubset({item["id"] for item in items})):
        raise ValueError("pending_requirement_not_found")
    # Preserve untouched legacy representations rather than migrating on removal.
    return [original for original, item in zip(draft.pending_requirements, items)
            if item["id"] not in identifiers]


def query_follows_edits(operations, text):
    """Prove write-then-read from separate current-message evidence spans.

    Model array order is not authority. Overlap, repeated/ambiguous spans and
    read-before-write are rejected rather than silently reordered.
    """
    reads, writes = [], []
    for operation in operations:
        if operation.op == "control" and operation.mode == "defer":
            # This turn-level creation guard has no roster/write ordering.
            # The compiler validates it independently and retains the operation.
            continue
        if text.count(operation.evidence) != 1:
            return False
        start = text.index(operation.evidence)
        (reads if operation.op == "query" else writes).append((start, start + len(operation.evidence)))
    return bool(reads and writes and max(end for _, end in writes) <= min(start for start, _ in reads))


def separate_query_suffix(operations, text):
    """Trim a uniquely located trailing query out of over-wide write evidence.

    The resulting shorter evidence is revalidated by the ordinary compiler,
    including identity/value grounding. Query-only names cannot authorize writes.
    """
    queries = [op for op in operations if op.op == "query"]
    if not queries or any(text.count(op.evidence) != 1 for op in queries):
        return operations
    boundary = min(text.index(op.evidence) for op in queries)
    result = []
    for op in operations:
        start = text.find(op.evidence)
        if (op.op != "query" and text.count(op.evidence) == 1
                and start < boundary < start + len(op.evidence)):
            prefix = text[start:boundary].rstrip(" ，,。；;\n")
            # An actual clause delimiter is required; don't split inside a name.
            if prefix and re.search(r"[，,。；;\n]\s*(?:然后|随后|再)?\s*$", text[start:boundary]):
                op = op.model_copy(update={"evidence": prefix})
        result.append(op)
    return result


def current_questions(draft, field):
    return bool(draft and any(q.get("field") == field and q.get("revision", draft.revision) == draft.revision
                             for q in draft.pending_questions))


def identity_answer(draft, evidence, people):
    """A role/name can answer a current disambiguation, never a global guess."""
    if not current_questions(draft, "human_identity"):
        return None
    candidates = {str(p.get("id")) for item in draft.unresolved for p in item.get("candidates", [])}
    matches = []
    for person in people:
        if person.get("id") not in candidates:
            continue
        names = [str(a) for a in person.get("aliases", []) if a != person.get("id") and len(str(a)) >= 2]
        roles = [str(r) for r in person.get("roleLabels", []) if len(str(r)) >= 2]
        named = any(name in evidence for name in names)
        role = any(r in evidence for r in roles)
        if role or named:
            # If a name is supplied, require both that name and any supplied
            # role. A role alone is unique only across ALL unresolved choices.
            other_names = {str(a) for p in people if p.get("id") in candidates
                           for a in p.get("aliases", []) if a != p.get("id") and len(str(a)) >= 2}
            other_roles = {str(r) for p in people if p.get("id") in candidates for r in p.get("roleLabels", [])}
            if any(n in evidence for n in other_names) and not named:
                continue
            if any(r and r in evidence for r in other_roles) and not role:
                continue
            matches.append(person["id"])
    return matches[0] if len(matches) == 1 else None


def purpose_answer(draft, text, evidence, value):
    return normalized_purpose_answer(draft, text, evidence, value) is not None


def normalized_purpose_answer(draft, text, evidence, value):
    if not current_questions(draft, "purpose") or evidence not in text or not isinstance(value, str):
        return None
    from .participant_names import mask_name_values
    from .participant_operations import _non_assertive
    protected = mask_name_values(text)
    if _non_assertive(protected) or value not in protected:
        return None
    answer = re.fullmatch(r"\s*(?:(?:这个群|我们)?(?:主要是|主要用来|就是为了|用来|为了))(.+?)[。！! ]*", protected)
    if not answer:
        answer = re.fullmatch(r"\s*(?:我们|这个群)?(?:主要|就是)?(?:聊|做)(.+?)(?:的)?[。！! ]*", protected)
    if answer and value + "的事" == answer[1].strip() and value in evidence:
        # Restore the full source topic when the model omits a generic suffix;
        # never accept an arbitrary truncated business requirement.
        value = answer[1].strip()
    if (answer and value in evidence and any(value == frame + answer[1].strip()
            for frame in ("为了", "用来", "主要是", "主要用来", "就是为了"))):
        # The model may keep part of the introductory frame, but it must retain
        # the COMPLETE verbatim topic; partial business content is not repaired.
        value = answer[1].strip()
    if (answer and value in {answer[1].strip(), text.strip()} and value in evidence
            and not re.search(r"[，,；;\n]|群名|上限|拉上|邀请|改成|改为|确认建群", value)):
        return answer[1].strip()
    # Some models omit the trailing 的 but retain the introductory 做/聊.
    if (answer and text.strip().endswith("的") and value == text.strip()[:-1]
            and value in evidence and not re.search(r"[，,；;\n]|群名|上限|拉上|邀请|改成|改为|确认建群", value)):
        return answer[1].strip()
    return None


def focused_pending(draft, text, limit=3):
    """Prefer the explicitly addressed item; truncation never implies absence."""
    items = pending_items(draft)
    match = re.search(r"第([0-9一二两三四五六七八九十]+)条(?:待处理要求|待办|修改要求)", text)
    if match:
        raw = match[1]
        index = int(raw) if raw.isdigit() else {name: i for i, name in enumerate("零一二三四五六七八九十")}.get(raw, 0)
        if 1 <= index <= len(items):
            items = [items[index - 1], *items[:index - 1], *items[index:]]
    return items[:limit]
