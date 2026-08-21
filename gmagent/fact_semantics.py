from __future__ import annotations

import re
from collections.abc import Iterable
from difflib import SequenceMatcher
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
_DIMENSION_KEY_TOKENS = {
    "dimension", "dimensions", "axis", "axes", "维度", "拆分",
}
_RESULT_KEY_TOKENS = {
    "result", "results", "outcome", "outcomes", "finding", "findings",
    "结果", "结论",
}
_SCOPE_KEY_TOKENS = {
    "scope", "area", "coverage", "range", "范围", "区域", "影响面",
}
_DETAIL_KEY_TOKENS = {
    "detail", "details", "evidence", "finding", "findings", "observation",
    "明细", "详情", "证据", "发现",
}

_NEGATED_SUBJECT = re.compile(
    r"(?:不再|不要|不用|不做|不搞|不采用|不使用|不需要|无需|不必|"
    r"禁止|不得|不能|取消|排除)\s*"
    r"([^，,；;。！？!?]{1,32}?)"
    r"(?=(?:，|,|；|;|。|！|!|？|\?|$|改用|改为|换成|而是|转为))",
    flags=re.IGNORECASE,
)
_REPLACEMENT_VALUE = re.compile(
    r"(?:改用|改为|换成|而是|转为|调整为|采用|使用)\s*"
    r"([^，,；;。！？!?]{1,48})",
    flags=re.IGNORECASE,
)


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
        collection_replacement = _same_event_collection_replacement(items)
        if not conflict_group or not (
            conflict_group_is_composable(items) or collection_replacement
        ):
            continue
        for item in items:
            semantic_key = str(item.get("semantic_key") or "").strip()
            operation = str(item.get("operation") or "add")
            if operation == "add" or collection_replacement:
                # ``set/supersede A`` followed by ``add B`` and ``add C`` in
                # one source event means "replace the old collection with
                # A+B+C", not three competing scalar decisions.  Keeping the
                # replacement operation while making its new values additive
                # preserves removal of the prior semantic set and prevents a
                # false conflict among the replacement members.
                item["value_mode"] = "additive"
                item["conflict_group"] = None
            else:
                # A superseded step can remain exclusive within its own stable
                # slot, but must not compete with a different composable step.
                item["conflict_group"] = semantic_key or None
        repairs.append(f"split_composable_conflict_group:{field}:{conflict_group}")
    return repairs


def _same_event_collection_replacement(
    records: Iterable[dict[str, Any]],
) -> bool:
    """Recognize one atomic replacement whose new value is a list.

    This deliberately requires a single source event, one replacement
    mutation, and at least one following add.  Two independent speakers or two
    plain exclusive adds remain a real conflict and are never collapsed.
    """

    items = [item for item in records if isinstance(item, dict)]
    if len(items) < 2:
        return False
    semantic_keys = {
        str(item.get("semantic_key") or "").strip().casefold()
        for item in items
    }
    source_ids = {
        str(item.get("source_message_id") or "").strip()
        for item in items
    }
    operations = [str(item.get("operation") or "add") for item in items]
    values = "；".join(
        str(item.get("value") or "").strip()
        for item in items
        if str(item.get("value") or "").strip()
    )
    return bool(
        len(semantic_keys) == 1
        and "" not in semantic_keys
        and len(source_ids) == 1
        and "" not in source_ids
        and sum(operation in {"set", "supersede"} for operation in operations)
        == 1
        and any(operation == "add" for operation in operations)
        and not _ALTERNATIVE_CUES.search(values)
    )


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
    return _has_complementary_semantic_slots(semantic_keys)


def fact_values_equivalent(left: str, right: str) -> bool:
    """Return whether two exclusive values express one compatible decision.

    This deliberately distinguishes a refinement from a competing replacement:
    ``不用 X`` and ``不用 X，改用 Y`` are compatible, while two different
    explicit replacements for ``X`` still conflict.  The logic is domain-neutral
    and therefore applies to promotion methods, rollout strategies, tools, and
    other mutually exclusive decision slots.
    """
    left_norm = normalize_fact_value(left)
    right_norm = normalize_fact_value(right)
    if not left_norm or not right_norm:
        return left_norm == right_norm
    if (
        confirmed_value_matches_tentative(left, right)
        or confirmed_value_matches_tentative(right, left)
    ):
        return True
    if _selection_rule_matches_complement(left, right):
        return True

    left_anchors = fact_value_anchors(left)
    right_anchors = fact_value_anchors(right)
    if left_anchors and right_anchors and left_anchors != right_anchors:
        return False

    left_negated = negated_fact_subjects(left)
    right_negated = negated_fact_subjects(right)
    if left_negated or right_negated:
        if not left_negated or not right_negated:
            return False
        if not _sets_overlap_by_containment(left_negated, right_negated):
            return False
        left_replacements = replacement_fact_values(left)
        right_replacements = replacement_fact_values(right)
        if left_replacements and right_replacements:
            return _sets_overlap_by_containment(
                left_replacements,
                right_replacements,
            )
        # One value merely adds the chosen alternative or explanatory detail
        # to an already shared negative decision.
        return True

    if fact_polarity(left) != fact_polarity(right):
        return False
    if left_norm == right_norm or left_norm in right_norm or right_norm in left_norm:
        return True
    return SequenceMatcher(None, left_norm, right_norm).ratio() >= 0.9


def _selection_rule_matches_complement(left: str, right: str) -> bool:
    """Treat an inclusion rule and its generic complement as one decision.

    Models sometimes expand ``only include records matching X`` into a second
    mutation such as ``exclude records that do not match the criteria``.  The
    latter adds no competing value: it is the logical complement of the same
    filter.  Keep this deliberately narrow; an exclusion naming another
    concrete segment is still a separate policy and must not be collapsed.
    """

    values = (str(left or ""), str(right or ""))
    include_index = next(
        (
            index
            for index, value in enumerate(values)
            if re.search(r"(?:只|仅)(?:保留|包含|纳入|选择|统计|看)", value)
        ),
        None,
    )
    if include_index is None:
        return False
    complement = values[1 - include_index]
    return bool(re.search(
        r"(?:排除|剔除|过滤掉|不纳入).{0,12}"
        r"(?:不符合(?:上述|该|这些)?条件|不满足(?:上述|该|这些)?条件|"
        r"条件外|范围外|其余|剩余)",
        complement,
    ))


def normalize_fact_value(value: str) -> str:
    return re.sub(r"[^0-9a-z\u4e00-\u9fff%]+", "", str(value or "").lower())


def confirmed_value_matches_tentative(
    confirmed_value: str,
    tentative_value: str,
) -> bool:
    tentative_markers = re.compile(
        r"(待确认|暂定|先写|建议|拟定|可以吗|是否|[?？])",
        re.I,
    )
    if (
        not tentative_markers.search(tentative_value)
        or tentative_markers.search(confirmed_value)
    ):
        return False
    scalar_pattern = re.compile(
        r"(?:\b\d{1,2}:\d{2}\b|\b\d+(?:\.\d+)?%|"
        r"\b[vV]?\d+(?:\.\d+){1,3}\b|\b\d{4}-\d{1,2}-\d{1,2}\b)"
    )
    confirmed_scalars = set(scalar_pattern.findall(confirmed_value))
    tentative_scalars = set(scalar_pattern.findall(tentative_value))
    return bool(confirmed_scalars and confirmed_scalars & tentative_scalars)


def fact_value_anchors(value: str) -> set[str]:
    return set(re.findall(
        r"(?:周|星期)[一二三四五六日天]|\d+(?:\.\d+)?%|\d{1,2}[:：]\d{2}|"
        r"\d{1,2}点|P[0-3]|S[1-4]|\d+(?:\.\d+)?",
        str(value or ""),
        re.I,
    ))


def fact_polarity(value: str) -> str:
    return "negative" if negated_fact_subjects(value) else "positive"


def negated_fact_subjects(value: str) -> set[str]:
    return {
        normalized
        for match in _NEGATED_SUBJECT.finditer(str(value or ""))
        if (normalized := normalize_fact_value(match.group(1)))
    }


def replacement_fact_values(value: str) -> set[str]:
    return {
        normalized
        for match in _REPLACEMENT_VALUE.finditer(str(value or ""))
        if (normalized := normalize_fact_value(match.group(1)))
    }


def _sets_overlap_by_containment(left: set[str], right: set[str]) -> bool:
    return any(
        left_value == right_value
        or (
            min(len(left_value), len(right_value)) >= 2
            and (
                left_value in right_value
                or right_value in left_value
            )
        )
        for left_value in left
        for right_value in right
    )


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


def _has_complementary_semantic_slots(semantic_keys: set[str]) -> bool:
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
    if has_source and has_target:
        return True

    # A requested analysis dimension and its later observed result are two
    # complementary facts, not alternative values.  Require a shared subject
    # token so unrelated dimension/result facts cannot be merged accidentally.
    entries = list(tokenized.values())
    slot_tokens = _DIMENSION_KEY_TOKENS | _RESULT_KEY_TOKENS
    for left_index, left in enumerate(entries):
        for right in entries[left_index + 1 :]:
            shared_subject = (left & right) - slot_tokens
            if not shared_subject:
                continue
            left_is_dimension = bool(left & _DIMENSION_KEY_TOKENS)
            right_is_dimension = bool(right & _DIMENSION_KEY_TOKENS)
            left_is_result = bool(left & _RESULT_KEY_TOKENS)
            right_is_result = bool(right & _RESULT_KEY_TOKENS)
            if (left_is_dimension and right_is_result) or (
                right_is_dimension and left_is_result
            ):
                return True
            left_is_scope = bool(left & _SCOPE_KEY_TOKENS)
            right_is_scope = bool(right & _SCOPE_KEY_TOKENS)
            left_is_detail = bool(left & _DETAIL_KEY_TOKENS)
            right_is_detail = bool(right & _DETAIL_KEY_TOKENS)
            if (left_is_scope and right_is_detail) or (
                right_is_scope and left_is_detail
            ):
                return True
    return False
