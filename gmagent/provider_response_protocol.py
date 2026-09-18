"""Validate provider envelopes, never infer or repair a model's decision."""
from __future__ import annotations

import hashlib
import json

from .decision_logging import redact


class ProviderProtocolError(RuntimeError):
    """An HTTP response is not a usable structured-provider envelope."""

    def __init__(self, category: str, response_meta: dict):
        super().__init__(category)
        self.category = category
        self.response_meta = {**response_meta, "failure_category": category}
        self.status_code = response_meta.get("http_status")


def decode_response(response, api_key: str) -> tuple[dict, dict]:
    raw = response.content
    text = raw.decode(json.detect_encoding(raw), errors="replace")
    safe = text.replace(api_key, "[REDACTED]") if api_key else text
    evidence = {
        "http_status": response.status_code,
        "response_body_length": len(raw),
        "response_body_sha256": hashlib.sha256(raw).hexdigest(),
        "response_preview": str(redact(safe))[:1024],
        "response_body_type": "unavailable", "json_decode_status": "not_attempted",
        "usage_available": False,
    }
    if not raw.strip():
        evidence["json_decode_status"] = "empty_body"
        raise ProviderProtocolError("provider_empty_body", evidence)
    try:
        body = response.json()
    except (ValueError, UnicodeError):
        evidence["json_decode_status"] = "invalid_json"
        raise ProviderProtocolError("provider_invalid_json", evidence) from None
    evidence.update(json_decode_status="decoded", response_body_type=type(body).__name__)
    if not isinstance(body, dict):
        raise ProviderProtocolError("provider_invalid_body_type", evidence)
    return body, evidence


def validated_output(body: dict, mode: str, tool_name: str, evidence: dict) -> str:
    def reject(code):
        raise ProviderProtocolError(code, evidence)

    choices = body.get("choices")
    if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
        reject("provider_invalid_choices")
    message = choices[0].get("message")
    if not isinstance(message, dict):
        reject("provider_invalid_message")
    if message.get("refusal"):
        reject("provider_refusal")
    if mode == "named_tool":
        calls = message.get("tool_calls")
        if isinstance(calls, dict):  # Existing lossless provider representation.
            calls = [calls]
        # Only structural counts are feedback-safe; never forward returned names
        # or arguments (which may contain arbitrary text or secrets).
        evidence["tool_contract"] = {
            "mode": mode, "expected_tool": tool_name, "expected_count": 1,
            "actual_count": len(calls) if isinstance(calls, list) else None,
            "matching_name_count": sum(
                isinstance(c, dict) and isinstance(c.get("function"), dict)
                and c["function"].get("name") == tool_name for c in calls
            ) if isinstance(calls, list) else 0,
        }
        if not isinstance(calls, list) or len(calls) != 1 or not isinstance(calls[0], dict):
            reject("provider_invalid_tool_calls")
        function = calls[0].get("function")
        if not isinstance(function, dict):
            reject("provider_invalid_tool_calls")
        if function.get("name") != tool_name:
            reject("provider_unexpected_tool_name")
        arguments = function.get("arguments")
        if isinstance(arguments, dict):
            return json.dumps(arguments, ensure_ascii=False)
        if not isinstance(arguments, str) or not arguments.strip():
            reject("provider_invalid_arguments")
        return arguments  # JSON/schema validation remains the skill's responsibility.
    content = message.get("content")
    if message.get("tool_calls"):
        reject("provider_invalid_tool_calls")
    if isinstance(content, dict):
        return json.dumps(content, ensure_ascii=False)
    if isinstance(content, list):
        if not all(isinstance(part, dict) and isinstance(part.get("text"), str)
                   and part.get("type") in (None, "text", "output_text") for part in content):
            reject("provider_missing_content")
        content = "".join(part["text"] for part in content)
    if not isinstance(content, str) or not content.strip():
        reject("provider_missing_content")
    return content


def observed_usage(body: dict, normalize) -> dict:
    """Bad/missing telemetry must not discard a valid semantic proposal."""
    raw = body.get("usage")
    counters = ("input_tokens", "prompt_tokens", "output_tokens", "completion_tokens", "total_tokens")
    available = isinstance(raw, dict) and any(key in raw for key in counters)
    if available:
        available = all(type(raw[key]) is int and raw[key] >= 0 for key in counters if key in raw)
    try:
        usage = normalize(raw) if available else normalize(None)
    except (ValueError, TypeError, AttributeError, OverflowError):
        available, usage = False, normalize(None)
    return {"usage": usage, "usage_available": available}


def protocol_attempt_meta(attempts: list[dict], usage_available: bool = True) -> dict:
    failures = [row["provider_protocol"] for row in attempts if "provider_protocol" in row]
    if not failures:
        return {}
    return {"protocol_failure_count": len(failures), "usage_complete": bool(usage_available)
            and all(row.get("usage_available", False) for row in failures)}
