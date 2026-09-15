from __future__ import annotations

"""Aggregate metadata from bounded V6 semantic recovery calls."""

from copy import deepcopy
from typing import Any


def combine_call_meta(metas: list[dict[str, Any]]) -> dict[str, Any]:
    if not metas:
        return {}
    combined = deepcopy(metas[0])
    attempts: list[dict[str, Any]] = []
    usage_keys = (
        "input_tokens", "output_tokens", "total_tokens", "cache_read_tokens",
        "cache_write_tokens", "cache_miss_tokens",
    )
    usage = {key: 0 for key in usage_keys}
    latency_ms = 0
    for call_index, meta in enumerate(metas):
        latency_ms += int(meta.get("latency_ms") or 0)
        for key in usage_keys:
            usage[key] += int((meta.get("usage") or {}).get(key) or 0)
        for source in meta.get("attempts") or []:
            if not isinstance(source, dict):
                continue
            item = deepcopy(source)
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
        "latency_ms": latency_ms,
        "attempts": attempts,
        "attempt_count": len(attempts),
        "retry_count": sum(int(meta.get("retry_count") or 0) for meta in metas),
        "usage": usage,
        "completed_at": metas[-1].get("completed_at"),
        "response_id": metas[-1].get("response_id"),
    })
    compatibility = []
    for call_index, meta in enumerate(metas):
        for entry in (meta.get("protocol_compatibility") or {}).get("attempts", []):
            compatibility.append({**deepcopy(entry), "call_index": call_index})
    if compatibility:
        combined["protocol_compatibility"] = {"contract": "PC-1", "attempts": compatibility,
            "adapted_attempts": sum(bool(v.get("changed")) for v in compatibility)}
    return combined


__all__ = ["combine_call_meta"]
