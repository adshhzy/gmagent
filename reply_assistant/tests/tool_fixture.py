"""Test-only adapter: keeps old lifecycle fixtures while emitting native tool turns.

Production has no compatibility fallback. Harness tests use scripted native turns.
"""
import json


def tool_call(name, args, number=0):
    return {"role": "assistant", "content": None, "tool_calls": [{"id": f"call_{number}", "type": "function",
        "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}]}


def payload_from(messages):
    payload = json.loads(messages[1]["content"])
    for message in messages[2:]:
        if message["role"] == "tool":
            data = json.loads(message["content"])
            for key in ("context", "validation_errors", "rejected_candidate"):
                if key in data:
                    payload[key] = data[key]
            if "sources" in data:
                payload["research"]["sources"] = data["sources"]
    return payload


class ProposalFixture:
    async def turn(self, messages, tools):
        payload = payload_from(messages)
        proposal, usage = await self.complete("generate", payload)
        if proposal.status == "needs_context":
            return tool_call("read_group_context", {"message_ids": proposal.needed_ids}, len(messages)), usage
        return tool_call("submit_reply", proposal.model_dump(), len(messages)), usage
