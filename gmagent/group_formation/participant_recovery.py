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
    """Protocol order only; source wording cannot reorder the proposal."""
    reads = [i for i, op in enumerate(operations) if op.op == "query"]
    writes = [i for i, op in enumerate(operations) if op.op not in {"query", "control"}]
    return bool(reads and writes and max(writes) < min(reads))


def separate_query_suffix(operations, text):
    """Compatibility API: never alter the model's original evidence spans."""
    return operations


def current_questions(draft, field):
    return bool(draft and any(q.get("field") == field and q.get("revision", draft.revision) == draft.revision
                             for q in draft.pending_questions))


def identity_answer(draft, evidence, people):
    """Retired language inference; answers require model-chosen question/ID."""
    return None


def purpose_answer(draft, text, evidence, value):
    """Literal data provenance only; no purpose-frame interpretation."""
    return isinstance(value, str) and evidence in text and value in text


def normalized_purpose_answer(draft, text, evidence, value):
    """Never trim or restore a model-proposed field."""
    return value if purpose_answer(draft, text, evidence, value) else None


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
