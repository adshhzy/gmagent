"""I1.4 provider guidance; preserve inconsistent proposals for compiler review."""
from typing import Any

from ..domain_contracts.approval_interaction import APPROVAL_INTERACTION_ACTIONS
from ..lifecycle_contract import selected_version
from .schema_validation import validate_schema_data


_APPROVAL_CONDITION = "gm_agent.approval_visible_interaction.i14"


def constrain_approval_schema(schema: dict[str, Any], *, compact: bool = False) -> None:
    """Choosing approval requires a visible request; choosing approval is optional."""
    if selected_version() != "i14":
        return
    execution, interaction, action, message, scope = (
        ("e", "i", "a", "m", "s") if compact
        else ("execution", "interaction", "action", "message_draft", "target_scope")
    )
    conditions = _without_approval_condition(schema)
    execution_schema = schema["properties"][execution]
    items = execution_schema["items"]
    variants = items.get("anyOf", [items])
    approval_available = execution_schema.get("maxItems") != 0 and any(
        "request_approval" in variant.get("properties", {}).get(action, {}).get("enum", [])
        for variant in variants
    )
    if not approval_available:
        if conditions:
            schema["allOf"] = conditions
        else:
            schema.pop("allOf", None)
        return
    conditions.append({
        "$comment": _APPROVAL_CONDITION,
        "if": {
            "properties": {execution: {"contains": {
                "type": "object", "properties": {action: {"const": "request_approval"}},
                "required": [action],
            }}},
            "required": [execution],
        },
        "then": {"properties": {interaction: {
            "type": "object",
            "properties": {
                action: {"enum": sorted(APPROVAL_INTERACTION_ACTIONS)},
                message: {"type": "string", "minLength": 1, "pattern": r"\S"},
                scope: {"enum": ["group", "private"]},
            },
            "required": [action, message, scope],
        }}, "required": [interaction]},
    })
    schema["allOf"] = conditions


def validate_action_wire_schema(
    data: dict[str, Any], schema: dict[str, Any], *, error_prefix: str,
) -> None:
    """Keep this cross-field failure as NEEDS_REVISION, not a lost parse result.

    The provider receives the strict condition. A noncompliant but parseable
    original reaches the existing compiler for an explicit rejection and the
    bounded model revision; this never changes data or creates a success action.
    All other schema constraints, including enum/type checks, remain enforced.
    """
    if selected_version() == "i14" and "allOf" in schema:
        schema = {**schema, "allOf": _without_approval_condition(schema)}
        if not schema["allOf"]:
            schema.pop("allOf")
    validate_schema_data(data, schema, error_prefix=error_prefix)


def _without_approval_condition(schema: dict[str, Any]) -> list[dict[str, Any]]:
    return [condition for condition in schema.get("allOf", [])
            if condition.get("$comment") != _APPROVAL_CONDITION]
