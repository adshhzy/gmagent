"""I1 single call / I1.1 at most one model re-decision, never synthetic handoff."""
from copy import deepcopy
import json

from ..protocol_compat.journal import invoke_with_compatibility
from ..structured_llm import run_structured_skill
from . import selected_version
from .wire import CONTRACT, IntakeWire

MAX_OUTPUT_TOKENS = 2304
OUTPUT_NAME = "gm_agent_independent_entry_i1"
TOOL_DESCRIPTION = "Return one new standalone textual request or whole-message handoff per message."


async def run_intake(payload: dict, *, force_mock: bool, model: str, version: str | None = None):
    version = selected_version(version)
    if version == "off":
        raise ValueError("independent_entry_disabled")
    wire = IntakeWire(payload, version)
    retry_options = {}
    if version == "i11":
        from .recovery_i11 import retry_payload
        retry_options["retry_payload_builder"] = retry_payload
    try:
        result, meta = await invoke_with_compatibility(
            run_structured_skill, compat_kind="observation", payload=wire.payload,
            instructions=wire.instructions, output_name=OUTPUT_NAME,
            output_schema=wire.schema, parse_output=wire.parse, model=model, force_mock=force_mock,
            mock_factory=lambda _: wire.parse(json.dumps({"message_results": [
                {"message_index": index, "handoff": True} for index in range(len(payload["messages"]))
            ]})),
            tool_description=TOOL_DESCRIPTION,
            retry_limit=1 if version == "i11" else 0,
            retry_structured_output=version == "i11", max_output_tokens=MAX_OUTPUT_TOKENS,
            **retry_options,
        )
    except Exception as exc:
        failure = {**deepcopy(getattr(exc, "response_meta", None) or {}),
                   **deepcopy(getattr(exc, "planner_meta", None) or {})}
        _audit(failure, wire, status="failed")
        for field in ("planner_meta", "response_meta"):
            setattr(exc, field, deepcopy(failure))
        raise
    _audit(meta, wire, status="accepted")
    meta["independent_entry"].update(
        handoff_message_ids=list(result.handoff_ids),
        accepted_request_message_ids=list(result.requests),
    )
    return result, meta


def _audit(meta, wire, *, status):
    attempts = (meta.get("protocol_compatibility") or {}).get("attempts") or []
    original = attempts[-1].get("original_output") if attempts else wire.last_raw
    meta["independent_entry"] = {
        "contract": "independent_new_text_request.i1.1" if wire.version == "i11" else CONTRACT,
        "version": wire.version, "status": status,
        "original_output": original, "parsed_proposal": deepcopy(wire.last_proposal),
        "output_token_budget": MAX_OUTPUT_TOKENS, "semantic_repairs": 0,
        "model_redecision_limit": 1 if wire.version == "i11" else 0,
        "availability": deepcopy(wire.payload.get("independent_entry_availability")),
    }
    calls = (0 if meta.get("usedMock") or meta.get("used_mock") else
             int(meta.get("attempt_count") or (1 if status == "accepted" or meta.get("llm_called") else 0)))
    meta.update(provider_call_count=calls, independent_entry_call_count=calls,
                independent_entry_latency_ms=meta.get("latency_ms"))
    meta["independent_entry_prompt_budget"] = {
        "instruction_chars": len(wire.instructions),
        "payload_chars": len(json.dumps(wire.payload, ensure_ascii=False, separators=(",", ":"))),
        "max_output_tokens": MAX_OUTPUT_TOKENS,
    }
