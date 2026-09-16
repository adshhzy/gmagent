"""Project the submission authority once, only into the independent intake.

The legacy compact formation flag is not an execution grant. Original planner
input remains untouched; no permissions are inferred from conversation text.
"""
from copy import deepcopy

from ..action_protocol.execution_permissions import can_start_new_own_request
from ..action_protocol.helpers import actor_member


def authorized_payload(payload, group_members):
    result = deepcopy(payload)
    result["trusted_new_request_permissions"] = {
        item["message_id"]: bool(
            item.get("current_message", {}).get("author_type") == "human"
            and can_start_new_own_request(actor_member(
                group_members or [], item.get("current_message", {}).get("author_id")
                or item.get("current_message", {}).get("author", "")
            ))
        ) for item in result.get("messages", [])
    }
    return result
