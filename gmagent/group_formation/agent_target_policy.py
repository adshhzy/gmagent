"""Agent recommendation counts are not automatically immutable creation gates."""
import re


def target_policy(text, previous="ordinary"):
    # This only classifies an already validated count edit; never authorizes one.
    strict = re.search(r"必须|务必|严格|恰好|不多不少|缺一不可|不能少|不得少|不能多|不得多|一定要", text)
    return "strict" if strict or previous == "strict" else "ordinary"


def remember_target(draft, value, policy, source):
    previous = draft.target_agents
    draft.target_agents = value
    draft.agent_target_policy = policy
    draft.agent_target_history = [*draft.agent_target_history, {
        "from": previous, "to": value, "policy": policy, "sourceMessageId": source,
        "revision": draft.revision,
    }][-20:]


def recover_legacy_policy(service, context, draft):
    if draft.agent_target_policy != "legacy" or draft.target_agents is None or not service.source_text_lookup:
        return False
    # Replay evidence is used only to classify the existing requirement. It is
    # never permission to add members or create a group without a new command.
    newer = []
    for message_id in reversed(draft.source_message_ids[-100:]):
        receipt = service.repository.load_receipt(context, message_id)
        if not receipt or receipt.id != draft.id:
            continue
        operations = receipt.routing_trace.get("operations", [])
        if receipt.target_agents != draft.target_agents or not any(
                op.get("op") == "count" and op.get("target") == "agent" and op.get("mode") in {"delta", "exact"}
                for op in operations):
            newer.append(receipt)
            continue
        text = service.source_text_lookup(context, message_id)
        if text:
            remember_target(draft, draft.target_agents, target_policy(text), message_id)
            return any(item.agent_selection_mode == "custom" and item.parser_mode == "member_editor"
                and (item.selected_agent_ids != receipt.selected_agent_ids or receipt.agent_selection_mode != "custom")
                for item in newer)
        return False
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
