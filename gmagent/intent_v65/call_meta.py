from __future__ import annotations

"""Mechanical observability aggregation for multi-phase V6 calls."""

import copy
from typing import Any


def merge_revision_meta(
    target: dict[str, Any],
    revision: dict[str, Any],
    *,
    phase: str = "action_revision",
) -> None:
    usage_keys = (
        "input_tokens", "output_tokens", "total_tokens",
        "cache_read_tokens", "cache_write_tokens", "cache_miss_tokens",
    )
    current_usage = dict(target.get("usage") or {})
    revision_usage = dict(revision.get("usage") or {})
    for key in usage_keys:
        current_usage[key] = int(current_usage.get(key) or 0) + int(
            revision_usage.get(key) or 0
        )
    current_usage["cache_hit_ratio"] = (
        round(
            int(current_usage.get("cache_read_tokens") or 0)
            / int(current_usage.get("input_tokens") or 1),
            6,
        )
        if current_usage.get("input_tokens") else 0.0
    )
    target["usage"] = current_usage
    target["latency_ms"] = int(target.get("latency_ms") or 0) + int(
        revision.get("latency_ms") or 0
    )
    attempts = list(target.get("attempts") or [])
    for value in revision.get("attempts") or []:
        item = copy.deepcopy(value)
        item["attempt"] = len(attempts) + 1
        item["semantic_phase"] = phase
        attempts.append(item)
    target["attempts"] = attempts
    target["attempt_count"] = len(attempts)
    target["provider_call_count"] = int(
        target.get("provider_call_count") or 0
    ) + int(revision.get("attempt_count") or 1)
    target["semantic_invocation_count"] = int(
        target.get("semantic_invocation_count") or 0
    ) + 1
    target["retry_count"] = int(target.get("retry_count") or 0) + int(
        revision.get("retry_count") or 0
    )
    if revision.get("intervention_disposition") is not None:
        target["intervention_disposition"] = str(
            revision["intervention_disposition"]
        )
    target[f"{phase}_meta"] = {
        "provider": revision.get("provider"),
        "model": revision.get("model"),
        "latency_ms": revision.get("latency_ms"),
        "usage": revision_usage,
        "prompt_budget": copy.deepcopy(revision.get("prompt_budget")),
        "wire_version": (
            revision.get("action_wire_version")
            or revision.get("semantic_wire_version")
        ),
        "max_output_tokens": revision.get("max_output_tokens"),
        "thinking_mode": revision.get("thinking_mode"),
        "reasoning_effort": revision.get("reasoning_effort"),
        "intervention_disposition": revision.get(
            "intervention_disposition"
        ),
    }


__all__ = ["merge_revision_meta"]
