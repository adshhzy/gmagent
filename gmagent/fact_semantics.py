from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any


_COMPOSITION_CUES = re.compile(
    r"(并行|同时|先.{0,80}(?:再|然后|后)|完成后|执行后|验证后|之后|随后|"
    r"等待|依赖|→|->|\bparallel\b|\bafter\b|\bthen\b|\bfollow(?:ed)? by\b)",
    flags=re.IGNORECASE,
)
_ALTERNATIVE_CUES = re.compile(
    r"(二选一|要么.{0,60}要么|或者|或是|不可同时|互斥|待定|尚未确定|"
    r"\beither\b|\balternative\b|\bversus\b|\bvs\.?\b)",
    flags=re.IGNORECASE,
)
_SOURCE_KEY_TOKENS = {"source", "origin", "from", "src", "源", "来源"}
_TARGET_KEY_TOKENS = {
    "target", "destination", "dest", "to", "dst", "目标", "目的", "去向",
}


def repair_composable_conflict_groups(
    records: list[dict[str, Any]],
) -> list[str]:
    """Repair broad conflict groups that combine facts which can coexist.

    The model is still allowed to mark true alternatives as exclusive. This
    only repairs groups with strong compositional evidence, such as ordered or
    parallel steps, or distinct source/target slots.
    """
    repairs: list[str] = []
    for (field, conflict_group), items in _exclusive_groups(records).items():
        if not conflict_group or not conflict_group_is_composable(items):
            continue
        for item in items:
            semantic_key = str(item.get("semantic_key") or "").strip()
            operation = str(item.get("operation") or "add")
            if operation == "add":
                item["value_mode"] = "additive"
                item["conflict_group"] = None
            else:
                # A superseded step can remain exclusive within its own stable
                # slot, but must not compete with a different composable step.
                item["conflict_group"] = semantic_key or None
        repairs.append(f"split_composable_conflict_group:{field}:{conflict_group}")
    return repairs


def conflict_group_is_composable(records: Iterable[dict[str, Any]]) -> bool:
    items = [item for item in records if isinstance(item, dict)]
    if len(items) < 2:
        return False
    semantic_keys = {
        str(item.get("semantic_key") or "").strip().casefold()
        for item in items
        if str(item.get("semantic_key") or "").strip()
    }
    if len(semantic_keys) < 2:
        return False

    values = "；".join(
        str(item.get("value") or "").strip()
        for item in items
        if str(item.get("value") or "").strip()
    )
    if _ALTERNATIVE_CUES.search(values):
        return False
    if _COMPOSITION_CUES.search(values):
        return True
    return _has_distinct_source_and_target_slots(semantic_keys)


def _exclusive_groups(
    records: Iterable[dict[str, Any]],
) -> dict[tuple[str, str], list[dict[str, Any]]]:
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for item in records:
        if not isinstance(item, dict) or item.get("value_mode") != "exclusive":
            continue
        conflict_group = str(
            item.get("conflict_group") or item.get("semantic_key") or ""
        ).strip()
        if not conflict_group:
            continue
        key = (str(item.get("field") or ""), conflict_group)
        groups.setdefault(key, []).append(item)
    return groups


def _has_distinct_source_and_target_slots(semantic_keys: set[str]) -> bool:
    tokenized = {
        key: {
            token
            for token in re.split(r"[^a-z0-9\u4e00-\u9fff]+", key)
            if token
        }
        for key in semantic_keys
    }
    has_source = any(
        tokens.intersection(_SOURCE_KEY_TOKENS)
        or any(token.startswith(("source", "origin", "src")) for token in tokens)
        for tokens in tokenized.values()
    )
    has_target = any(
        tokens.intersection(_TARGET_KEY_TOKENS)
        or any(
            token.startswith(("target", "destination", "dest", "dst"))
            for token in tokens
        )
        for tokens in tokenized.values()
    )
    return has_source and has_target
