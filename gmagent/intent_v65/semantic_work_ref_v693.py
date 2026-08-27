from __future__ import annotations

"""Make work identity atomic on the compact semantic wire."""

from typing import Any


def combine_work_reference_fields(schema: dict[str, Any]) -> None:
    result = schema["properties"]["message_results"]["items"]
    delta = result["properties"]["task_deltas"]["items"]
    context_link = result["properties"]["context_links"]["items"]
    delta_refs = _typed_refs(delta)
    context_refs = _typed_refs(context_link)
    _replace_identity(delta, delta_refs or ["new"])
    delta["allOf"] = [{
        "if": {
            "properties": {"work_ref": {"const": "new"}},
            "required": ["work_ref"],
        },
        "then": {"properties": {"event_type": {"enum": ["create"]}}},
    }]
    if context_refs:
        _replace_identity(context_link, context_refs)
        context_link.pop("allOf", None)


def expand_delta_work_reference(value: Any) -> Any:
    if not isinstance(value, dict) or "work_ref" not in value:
        return value
    result = dict(value)
    link_type, link_id = _split_ref(result.pop("work_ref"))
    result["link_type"] = link_type
    result["link_id"] = link_id
    return result


def expand_context_work_reference(value: Any) -> Any:
    return expand_delta_work_reference(value)


def _replace_identity(schema: dict[str, Any], refs: list[str]) -> None:
    properties = schema["properties"]
    ordered: dict[str, Any] = {}
    for key, value in properties.items():
        if key == "link_type":
            ordered["work_ref"] = {
                "type": "string",
                "enum": refs,
                "description": (
                    "Atomic work reference: new or type:id from the allowed list."
                ),
            }
        elif key != "link_id":
            ordered[key] = value
    schema["properties"] = ordered
    required = schema.get("required") or []
    schema["required"] = [
        "work_ref" if key == "link_type" else key
        for key in required if key != "link_id"
    ]


def _typed_refs(schema: dict[str, Any]) -> list[str]:
    refs: list[str] = []
    for constraint in schema.get("allOf") or []:
        condition = constraint.get("if", {}).get("properties", {})
        consequence = constraint.get("then", {}).get("properties", {})
        link_type = condition.get("link_type", {}).get("const")
        ids = consequence.get("link_id", {}).get("enum") or []
        if link_type == "new_intent":
            refs.append("new")
        elif link_type:
            refs.extend(
                f"{link_type}:{item}" for item in ids if item is not None
            )
    if refs:
        return list(dict.fromkeys(refs))
    properties = schema.get("properties") or {}
    link_types = properties.get("link_type", {}).get("enum") or []
    ids = properties.get("link_id", {}).get("enum") or []
    if link_types == ["new_intent"] or ("new_intent" in link_types and not ids):
        return ["new"]
    return []


def _split_ref(value: Any) -> tuple[Any, Any]:
    if value == "new":
        return "new_intent", None
    if isinstance(value, str) and ":" in value:
        return tuple(value.split(":", 1))
    return value, None


__all__ = [
    "combine_work_reference_fields",
    "expand_context_work_reference",
    "expand_delta_work_reference",
]
