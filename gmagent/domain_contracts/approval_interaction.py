"""Finite approval/visible-interaction wire contract, without action selection."""

APPROVAL_INTERACTION_ACTIONS = frozenset({
    "ask_clarification", "request_authorization",
    "notify_coordination", "risk_reminder",
})


def has_visible_approval_interaction(interaction, source_delta_indexes=()) -> bool:
    return bool(
        interaction is not None
        and interaction.action in APPROVAL_INTERACTION_ACTIONS
        and interaction.target_scope in {"group", "private"}
        and str(interaction.message_draft or "").strip()
        and set(source_delta_indexes).issubset(interaction.source_delta_indexes)
    )
