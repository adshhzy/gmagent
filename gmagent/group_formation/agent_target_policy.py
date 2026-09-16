"""Agent recommendation counts are not automatically immutable creation gates."""
def target_policy(text, previous="ordinary"):
    """Compatibility default; prose cannot upgrade a structured count policy."""
    return "strict" if previous == "strict" else "ordinary"


def remember_target(draft, value, policy, source):
    previous = draft.target_agents
    draft.target_agents = value
    draft.agent_target_policy = policy
    draft.agent_target_history = [*draft.agent_target_history, {
        "from": previous, "to": value, "policy": policy, "sourceMessageId": source,
        "revision": draft.revision,
    }][-20:]


def recover_legacy_policy(service, context, draft):
    # Legacy records lack a declared policy. Keep their conservative contract;
    # rereading historical free text would be a new backend semantic decision.
    return False


def align_ordinary_custom_target(service, context, draft, *, manual_edit=False):
    was_legacy = draft.agent_target_policy == "legacy"
    later_manual_edit = recover_legacy_policy(service, context, draft)
    if not manual_edit and not (was_legacy and later_manual_edit):
        # A new language count request AFTER a manual selection must not be
        # overwritten by that older selection when the user confirms.
        return False
    if draft.agent_selection_mode != "custom" or draft.agent_target_policy != "ordinary" or draft.target_agents is None:
        return False
    count = len(draft.selected_agent_ids)
    if count == draft.target_agents:
        return False
    remember_target(draft, count, "ordinary", context.message_id)
    if count == 0:
        draft.agent_policy = "not_requested"
    return True
