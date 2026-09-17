"""Optional provider choices after a rejected effect; never choose an action."""
from typing import Any


def retain_revision_affordances(
    schema: dict[str, Any], *, graph_confirmation: bool,
    authorization_request: bool, safe_suggestion: bool,
) -> None:
    if not (graph_confirmation or authorization_request or safe_suggestion):
        return
    execution = schema["properties"]["execution"]
    execution["maxItems"] = 0
    execution.pop("minItems", None)
    optional_actions = set()
    if authorization_request or graph_confirmation:
        optional_actions.add("request_authorization")
    if graph_confirmation:
        optional_actions.add("propose_execution_plan")
    interaction = schema["properties"]["interaction"]
    for variant in interaction.get("anyOf", [interaction]):
        action = variant.get("properties", {}).get("action")
        if action is not None:
            action["enum"] = sorted(set(action["enum"]) | optional_actions)
