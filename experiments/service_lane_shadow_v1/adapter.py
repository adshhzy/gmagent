"""Read-only fixture view and independent request builder; no decision routing."""
from copy import deepcopy
import hashlib
import json

import httpx

from .contract import PROMPT, schema_for


def wire_sha256(body):
    return hashlib.sha256(httpx.Request("POST", "https://api.deepseek.com/beta/chat/completions", json=body).content).hexdigest()


def request_for(payload):
    name = "gm_service_intake_shadow_v1"
    return {"model": "deepseek-v4-flash", "temperature": 0, "thinking": {"type": "disabled"}, "max_tokens": 2200,
        "messages": [{"role": "system", "content": PROMPT},
                     {"role": "user", "content": json.dumps(payload, ensure_ascii=False, separators=(",", ":"))}],
        "tools": [{"type": "function", "function": {"name": name, "description": "Declare an explicit service request or pass the entire message unchanged to ordinary collaboration.",
            "strict": True, "parameters": schema_for(payload)}}],
        "tool_choice": {"type": "function", "function": {"name": name}}, "parallel_tool_calls": False}


def from_captured_request(request, *, accepted_task_ids=()):
    """Copy all supplied business context; only add explicit fixture permissions.

    formation_authority was already emitted by the trusted captured directory.
    This does not reimplement production authentication or infer from role/text.
    accepted_task_ids comes from recorded AgentTask.source_task_id, not prose.
    """
    source = json.loads(request["messages"][-1]["content"])
    directory = deepcopy(source.get("group_directory", []))
    members = {m["id"]: m for m in directory}
    if len(members) != len(directory):
        raise ValueError("ambiguous_directory_ids")
    works = deepcopy(source.get("work_items", []))
    for work in works:
        work["agent_task"] = work["id"] in accepted_task_ids
    task_ids = [w["id"] for w in works if w.get("type") == "task" and w["agent_task"]]
    messages, permissions = [], {}
    for wrapped in source["messages"]:
        msg = wrapped["current_message"]
        author_id = msg.get("author_id") or msg.get("authorId") or msg.get("author")
        # Captured synthetic fixtures use exact directory IDs as author names.
        if author_id not in members:
            raise ValueError("capture_author_not_exact_directory_id")
        grant = members[author_id].get("formation_authority") is True
        message = {"id": msg["id"], "author_id": author_id, "text": msg["text"]}
        for name in ("reply_to_message_id", "replyToMessageId", "mentions"):
            if name in msg:
                message[name] = deepcopy(msg[name])
        messages.append(message)
        permissions[msg["id"]] = {"can_create_task": grant, "mutable_task_refs": task_ids if grant else [],
                                   "readable_task_refs": task_ids}
    return {"group_directory": directory, "recent_messages": deepcopy(source.get("recent_messages", [])),
            "messages": messages, "work_items": works, "permissions": permissions}
