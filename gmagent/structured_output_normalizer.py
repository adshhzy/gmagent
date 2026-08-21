from __future__ import annotations

import re
from typing import Any


_EMPTY_COLLECTION_FIELDS = {
    # IntentResult and MessageAct collections.
    "message_acts",
    "task_events",
    "context_links",
    "collaboration_intents",
    "fact_updates",
    "required_capabilities",
    "evidence_message_ids",
    # TaskEvent and structured-task collections.
    "affected_fields",
    "field_mutations",
    "reason_codes",
    "participants",
    "scope",
    "inputs",
    "execution_steps",
    "acceptance_criteria",
    "constraints",
    "dependencies",
    "risks",
    # Field-mutation and user-plan collections.
    "target_fact_ids",
    "assignment_evidence_message_ids",
    "deps",
}


def normalize_structured_output_defaults(
    value: Any,
    repairs: list[str],
    *,
    path: str = "output",
) -> None:
    """Normalize only lossless default representations before validation.

    Strict tool schemas reduce provider drift, but compatible providers may
    still serialize a default-empty list as ``null`` or nullable execution
    retrieval fields as ``null``.  This boundary never invents task semantics;
    complete Pydantic and evidence validation still runs afterwards.
    """

    if isinstance(value, list):
        for index, item in enumerate(value):
            normalize_structured_output_defaults(
                item,
                repairs,
                path=f"{path}[{index}]",
            )
        return
    if not isinstance(value, dict):
        return

    if _looks_like_task_delta(value) and "confidence" not in value:
        # Model-reported confidence is advisory and never grants execution
        # authority.  A missing value must not become 0 (which silently drops
        # the complete delta), nor should it make a fully evidenced delta
        # unrecoverable after the one bounded retry.  0.75 preserves a
        # candidate/update while remaining below the legacy auto-commit
        # threshold (0.8).  The canonicalization is explicitly audited.
        value["confidence"] = 0.75
        _record(repairs, f"defaulted_advisory_confidence:{path}.confidence")

    if _looks_like_execution_decision(value):
        scope_path = f"{path}.retrieval_scope"
        if value.get("retrieval_scope") is None:
            value["retrieval_scope"] = "current_scope"
            _record(repairs, f"normalized_null_default:{scope_path}")
        query_path = f"{path}.retrieval_query"
        if value.get("retrieval_query") is None:
            value["retrieval_query"] = ""
            _record(repairs, f"normalized_null_default:{query_path}")

    # ``semantic_key`` is an optional indexing hint represented as a required
    # string by strict provider schemas.  Providers sometimes serialize the
    # empty default as null.  Mapping null to the model's declared empty value
    # does not create, remove, merge, or reinterpret any task fact.
    if value.get("semantic_key", object()) is None:
        value["semantic_key"] = ""
        _record(repairs, f"normalized_null_default:{path}.semantic_key")

    for key, item in list(value.items()):
        field_path = f"{path}.{key}"
        if item is None and key in _EMPTY_COLLECTION_FIELDS:
            value[key] = []
            _record(repairs, f"normalized_null_collection:{field_path}")
            continue
        normalize_structured_output_defaults(item, repairs, path=field_path)


def repair_common_structured_json_syntax(
    text: str,
    *,
    repair_missing_property_separators: bool = False,
) -> str:
    """Conservatively repair known strict-tool JSON syntax defects.

    The result is only a parse candidate.  Callers must still run their full
    model and semantic validators.  Repairs are deliberately limited to
    punctuation, missing separators and delimiter balancing.
    """

    # Batch-specific outer-item defects. Keeping them here gives single and
    # batch intent one compatibility boundary without weakening validation.
    candidate = re.sub(
        r'("confidence"\s*:\s*(?:0(?:\.\d+)?|1(?:\.0+)?)\s*})'
        r'\s*}\s*]\s*}\s*,(?=\s*{\s*"message_id"\s*:)',
        r'\1}},',
        text,
    )
    candidate = re.sub(
        r'("confidence"\s*:\s*(?:0(?:\.\d+)?|1(?:\.0+)?)\s*})'
        r'\s*}(?=\s*,?\s*{\s*"message_id"\s*:)',
        r'\1}}',
        candidate,
    )
    candidate = re.sub(
        r'}\s*(?={\s*"message_id"\s*:)',
        r'},',
        candidate,
    )

    # Missing object-property and array-item separators observed in named tool
    # arguments. These substitutions only apply immediately before a JSON key
    # or a TaskEvent object, never inside a free-form string.
    if repair_missing_property_separators:
        candidate = re.sub(
            r'([}\]"0-9])\s+(?="[^"\\]+"\s*:)',
            r"\1,",
            candidate,
        )
        candidate = re.sub(
            r'\b(true|false|null)\s+(?="[^"\\]+"\s*:)',
            r"\1,",
            candidate,
        )
    candidate = re.sub(
        r'("confidence"\s*:\s*(?:0(?:\.\d+)?|1(?:\.0+)?)\s*})'
        r'\s*}(?=\s*,\s*{"event_type")',
        r"\1",
        candidate,
    )
    candidate = re.sub(
        r'("confidence"\s*:\s*(?:0(?:\.\d+)?|1(?:\.0+)?)\s*})'
        r'\s*}(?=\s*]\s*,\s*"context_links"\s*:)',
        r"\1",
        candidate,
    )
    candidate = re.sub(
        r'("confidence"\s*:\s*(?:0(?:\.\d+)?|1(?:\.0+)?)\s*})'
        r'\s*}\s*,\s*\{\s*"context_links"\s*:',
        r'\1], "context_links":',
        candidate,
    )
    candidate = re.sub(
        r'("confidence"\s*:\s*(?:0(?:\.\d+)?|1(?:\.0+)?)\s*})'
        r'\s*}(?=\s*,\s*"context_links"\s*:)',
        r"\1]",
        candidate,
    )
    # Volcengine-compatible named-tool responses occasionally close the root
    # object immediately after a top-level array and then continue with the
    # next required top-level property, for example
    # ``"task_events": [...]} , "execution_decision": {...}``.  Removing
    # exactly that premature root delimiter is lossless; complete schema
    # validation still decides whether the repaired candidate is acceptable.
    candidate = re.sub(
        r'(\]\s*)}(?=\s*,\s*"(?:context_links|collaboration_intents|'
        r'execution_decision|gm_agent_decision)"\s*:)',
        r"\1",
        candidate,
    )

    # A named-tool response can close ``task_deltas`` immediately after its
    # nested ``field_ops`` array, then continue emitting the remaining fields
    # of that same TaskDelta.  The two adjacent array closers make the defect
    # structurally unambiguous: the second closer is premature, not data.  Do
    # not infer or rewrite any field value; merely restore the delimiter at
    # the point dictated by the next required top-level ``context_links`` key.
    # Full IntentDeltaResult validation remains mandatory after this repair.
    if '"task_deltas"' in candidate:
        candidate = re.sub(
            r'("field_ops"\s*:\s*\[.*?\}\s*\])\s*\]'
            r'(?=\s*,\s*"(?:user_execution_plan|evidence_message_ids|'
            r'reason_codes|reason_summary|confidence)"\s*:)',
            r"\1",
            candidate,
            count=1,
            flags=re.DOTALL,
        )
        candidate = re.sub(
            r'("confidence"\s*:\s*(?:0(?:\.\d+)?|1(?:\.0+)?)\s*})'
            r'(?=\s*,\s*"context_links"\s*:)',
            r"\1]",
            candidate,
            count=1,
        )
    candidate = re.sub(r",\s*([}\]])", r"\1", candidate)

    output: list[str] = []
    in_string = False
    escaped = False
    length = len(candidate)
    for index, char in enumerate(candidate):
        if not in_string:
            if char == "，":
                output.append(",")
                continue
            if char == "：":
                output.append(":")
                continue
            if char == ";":
                # Semicolons are never legal JSON punctuation. Some strict
                # named-tool providers nevertheless emit one between two
                # properties (``"reason": "..."; "timestamp": ...``).
                # Converting it outside strings is transport-only and cannot
                # alter a user or model-authored text value.
                output.append(",")
                continue
            output.append(char)
            if char == '"':
                in_string = True
            continue
        if escaped:
            output.append(char)
            escaped = False
            continue
        if char == "\\":
            output.append(char)
            escaped = True
            continue
        if char != '"':
            output.append(char)
            continue

        lookahead = index + 1
        while lookahead < length and candidate[lookahead].isspace():
            lookahead += 1
        next_char = candidate[lookahead] if lookahead < length else ""
        if next_char in {"", '"', ":", ",", "，", "：", "}", "]"}:
            output.append(char)
            in_string = False
        else:
            output.append('\\"')
    return _balance_json_delimiters("".join(output))


def _balance_json_delimiters(text: str) -> str:
    output: list[str] = []
    stack: list[str] = []
    in_string = False
    escaped = False
    opening = {"{": "}", "[": "]"}
    closing = {"}": "{", "]": "["}
    for index, char in enumerate(text):
        if in_string:
            output.append(char)
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
            output.append(char)
            continue
        if char in opening:
            stack.append(char)
            output.append(char)
            continue
        if char not in closing:
            output.append(char)
            continue
        expected_open = closing[char]
        while stack and stack[-1] != expected_open:
            output.append(opening[stack.pop()])
        if stack and stack[-1] == expected_open:
            stack.pop()
            output.append(char)
            continue
        if re.fullmatch(r"[}\]\s]*", text[index:]):
            continue
        output.append(char)
    while stack:
        output.append(opening[stack.pop()])
    return "".join(output)


def _looks_like_execution_decision(value: dict[str, Any]) -> bool:
    return {
        "action",
        "request_target",
        "addressing_basis",
        "kind",
        "context_mode",
    }.issubset(value)


def _looks_like_task_delta(value: dict[str, Any]) -> bool:
    return {
        "event_type",
        "operation",
        "link_type",
        "formation_signal",
        "field_ops",
    }.issubset(value)


def _record(repairs: list[str], repair: str) -> None:
    if repair not in repairs:
        repairs.append(repair)


__all__ = [
    "normalize_structured_output_defaults",
    "repair_common_structured_json_syntax",
]
