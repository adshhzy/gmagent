from __future__ import annotations

"""Version-neutral observability aggregation for multi-phase LLM calls."""

import copy
from typing import Any


def combine_llm_call_meta(metas: list[dict[str, Any]]) -> dict[str, Any]:
    """Combine physical calls without assigning any semantic meaning."""

    if not metas:
        return {}
    combined = copy.deepcopy(metas[0])
    usage_keys = (
        "input_tokens", "output_tokens", "total_tokens",
        "cache_read_tokens", "cache_write_tokens", "cache_miss_tokens",
    )
    usage = {key: 0 for key in usage_keys}
    attempts: list[dict[str, Any]] = []
    for call_index, meta in enumerate(metas):
        for key in usage_keys:
            usage[key] += int((meta.get("usage") or {}).get(key) or 0)
        for source in meta.get("attempts") or []:
            if not isinstance(source, dict):
                continue
            item = copy.deepcopy(source)
            item["attempt"] = len(attempts) + 1
            item["call_index"] = call_index
            if meta.get("serial_fallback_for_message_id"):
                item["serial_fallback_for_message_id"] = meta[
                    "serial_fallback_for_message_id"
                ]
            attempts.append(item)
    usage["cache_hit_ratio"] = (
        round(usage["cache_read_tokens"] / usage["input_tokens"], 6)
        if usage["input_tokens"] else 0.0
    )
    combined.update({
        "latency_ms": sum(int(item.get("latency_ms") or 0) for item in metas),
        "attempts": attempts,
        "attempt_count": len(attempts),
        "retry_count": sum(int(item.get("retry_count") or 0) for item in metas),
        "usage": usage,
        "completed_at": metas[-1].get("completed_at"),
        "response_id": metas[-1].get("response_id"),
    })
    return combined


def merge_llm_phase_meta(
    target: dict[str, Any],
    phase_meta: dict[str, Any],
    *,
    phase: str,
) -> None:
    usage_keys = (
        "input_tokens", "output_tokens", "total_tokens",
        "cache_read_tokens", "cache_write_tokens", "cache_miss_tokens",
    )
    current_usage = dict(target.get("usage") or {})
    new_usage = dict(phase_meta.get("usage") or {})
    for key in usage_keys:
        current_usage[key] = int(current_usage.get(key) or 0) + int(
            new_usage.get(key) or 0
        )
    current_usage["cache_hit_ratio"] = (
        round(
            int(current_usage.get("cache_read_tokens") or 0)
            / int(current_usage.get("input_tokens") or 1), 6,
        ) if current_usage.get("input_tokens") else 0.0
    )
    target["usage"] = current_usage
    target["latency_ms"] = int(target.get("latency_ms") or 0) + int(
        phase_meta.get("latency_ms") or 0
    )
    attempts = list(target.get("attempts") or [])
    for value in phase_meta.get("attempts") or []:
        item = copy.deepcopy(value)
        item["attempt"] = len(attempts) + 1
        item["semantic_phase"] = phase
        attempts.append(item)
    target["attempts"] = attempts
    target["attempt_count"] = len(attempts)
    target["provider_call_count"] = int(
        target.get("provider_call_count") or 0
    ) + int(phase_meta.get("attempt_count") or 1)
    target["semantic_invocation_count"] = int(
        target.get("semantic_invocation_count") or 0
    ) + 1
    target["retry_count"] = int(target.get("retry_count") or 0) + int(
        phase_meta.get("retry_count") or 0
    )
    target[f"{phase}_meta"] = {
        "provider": phase_meta.get("provider"),
        "model": phase_meta.get("model"),
        "latency_ms": phase_meta.get("latency_ms"),
        "usage": new_usage,
        "prompt_budget": copy.deepcopy(phase_meta.get("prompt_budget")),
        "max_output_tokens": phase_meta.get("max_output_tokens"),
        "thinking_mode": phase_meta.get("thinking_mode"),
        "reasoning_effort": phase_meta.get("reasoning_effort"),
    }


__all__ = ["combine_llm_call_meta", "merge_llm_phase_meta"]
