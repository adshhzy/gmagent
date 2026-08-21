from __future__ import annotations

import hashlib
import json
import re
from typing import Any


_CACHE_SCOPE_KEYS = (
    "skill",
    "group_members",
    "available_agents",
)


def serialize_prompt_payload(payload: dict[str, Any]) -> str:
    """Serialize an intentionally ordered prompt payload without unstable whitespace."""
    return json.dumps(
        payload,
        ensure_ascii=False,
        separators=(",", ":"),
    )


def build_prompt_cache_diagnostics(
    payload: dict[str, Any],
    *,
    model: str,
    instructions: str,
    output_name: str,
    output_schema: dict[str, Any],
) -> dict[str, Any]:
    """Return privacy-preserving fingerprints for provider cache routing and telemetry."""
    contract_material = serialize_canonical_json({
        "instructions": instructions,
        "output_name": output_name,
        "output_schema": output_schema,
    })
    contract_sha256 = _sha256(contract_material)
    stable_context = {
        key: payload[key]
        for key in _CACHE_SCOPE_KEYS
        if key in payload
    }
    stable_context_text = serialize_canonical_json(stable_context)
    stable_context_sha256 = _sha256(stable_context_text)
    model_slug = re.sub(r"[^A-Za-z0-9_.-]+", "-", model).strip("-")[:16] or "model"
    output_slug = re.sub(r"[^A-Za-z0-9_.-]+", "-", output_name).strip("-")[:20] or "skill"
    cache_key = (
        f"gm:{model_slug}:{output_slug}:"
        f"{contract_sha256[:8]}:{stable_context_sha256[:12]}"
    )[:64]
    payload_text = serialize_prompt_payload(payload)
    return {
        "prompt_cache_key": cache_key,
        "prompt_prefix_fingerprints": {
            "contract_sha256": contract_sha256,
            "stable_context_sha256": stable_context_sha256,
            "payload_sha256": _sha256(payload_text),
        },
        "stable_context_chars": len(stable_context_text),
        "payload_chars": len(payload_text),
    }


def normalize_cache_usage(
    usage: dict[str, Any],
    *,
    input_tokens: int,
) -> dict[str, Any]:
    """Normalize cache counters exposed by OpenAI-compatible token providers."""
    input_details = _first_dict(
        usage.get("input_tokens_details"),
        usage.get("prompt_tokens_details"),
    )
    cache_read_tokens = _first_int(
        usage.get("prompt_cache_hit_tokens"),
        input_details.get("cached_tokens"),
        usage.get("cached_tokens"),
        usage.get("cache_read_input_tokens"),
    )
    cache_write_tokens = _first_int(
        input_details.get("cache_write_tokens"),
        input_details.get("cache_creation_input_tokens"),
        usage.get("cache_write_tokens"),
        usage.get("cache_creation_input_tokens"),
    )
    explicit_miss = _optional_first_int(
        usage.get("prompt_cache_miss_tokens"),
        usage.get("cache_miss_tokens"),
    )
    cache_miss_tokens = (
        explicit_miss
        if explicit_miss is not None
        else max(0, input_tokens - cache_read_tokens)
    )
    cache_hit_ratio = (
        round(cache_read_tokens / input_tokens, 6)
        if input_tokens > 0
        else 0.0
    )
    return {
        "cache_read_tokens": cache_read_tokens,
        "cache_write_tokens": cache_write_tokens,
        "cache_miss_tokens": cache_miss_tokens,
        "cache_hit_ratio": cache_hit_ratio,
    }


def extract_call_cache_usage(call: dict[str, Any]) -> dict[str, Any]:
    """Read comparable cache counters from a persisted provider call."""

    usage = call.get("usage") if isinstance(call.get("usage"), dict) else {}
    raw = usage.get("raw") if isinstance(usage.get("raw"), dict) else {}
    attempts = raw.get("attempts")
    raw_attempts = (
        [item for item in attempts if isinstance(item, dict)]
        if isinstance(attempts, list)
        else [raw]
    )
    persisted_attempts = call.get("attempts")
    if isinstance(persisted_attempts, list):
        for attempt in persisted_attempts:
            if not isinstance(attempt, dict):
                continue
            attempt_usage = (
                attempt.get("usage")
                if isinstance(attempt.get("usage"), dict)
                else {}
            )
            attempt_raw = attempt_usage.get("raw")
            if (
                isinstance(attempt_raw, dict)
                and attempt_raw not in raw_attempts
            ):
                raw_attempts.append(attempt_raw)
    raw_metrics = [_raw_attempt_cache_usage(item) for item in raw_attempts]
    persisted_read = _first_int(
        usage.get("cache_read_tokens"), call.get("cache_read_tokens")
    )
    persisted_write = _first_int(
        usage.get("cache_write_tokens"), call.get("cache_write_tokens")
    )
    # Some OpenAI-compatible adapters persist only normalized counters and
    # intentionally drop the provider's raw usage object. A positive
    # normalized read/write value is still direct cache telemetry and must not
    # be reported as zero coverage.
    observed = bool(
        any(item["cache_metrics_observed"] for item in raw_metrics)
        or persisted_read > 0
        or persisted_write > 0
    )
    raw_read = sum(item["cache_read_tokens"] for item in raw_metrics)
    raw_write = sum(item["cache_write_tokens"] for item in raw_metrics)
    explicit_raw_misses = [
        item["cache_miss_tokens"]
        for item in raw_metrics
        if item["cache_miss_tokens"] is not None
    ]

    input_tokens = _first_int(
        call.get("input_tokens"),
        usage.get("input_tokens"),
        usage.get("prompt_tokens"),
    )
    output_tokens = _first_int(
        call.get("output_tokens"),
        usage.get("output_tokens"),
        usage.get("completion_tokens"),
    )
    cache_read_tokens = (
        persisted_read
        if observed
        else 0
    )
    if observed and not _has_any_value(
        usage.get("cache_read_tokens"),
        call.get("cache_read_tokens"),
    ):
        cache_read_tokens = raw_read
    cache_write_tokens = (
        persisted_write
        if observed
        else 0
    )
    if observed and not _has_any_value(
        usage.get("cache_write_tokens"),
        call.get("cache_write_tokens"),
    ):
        cache_write_tokens = raw_write

    explicit_miss = _optional_first_int(
        usage.get("cache_miss_tokens"),
        call.get("cache_miss_tokens"),
        *explicit_raw_misses,
    )
    cache_miss_tokens = (
        explicit_miss
        if observed and explicit_miss is not None
        else max(0, input_tokens - cache_read_tokens)
        if observed
        else 0
    )
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cache_read_tokens": cache_read_tokens,
        "cache_write_tokens": cache_write_tokens,
        "cache_miss_tokens": cache_miss_tokens,
        "cache_hit_ratio": (
            round(cache_read_tokens / input_tokens, 6)
            if observed and input_tokens > 0
            else 0.0
        ),
        "cache_metrics_observed": observed,
        "cache_hit": bool(observed and cache_read_tokens > 0),
    }


def aggregate_call_cache_usage(calls: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate token-weighted and request-level cache effectiveness."""

    values = [extract_call_cache_usage(call) for call in calls]
    observed = [item for item in values if item["cache_metrics_observed"]]
    observed_input_tokens = sum(item["input_tokens"] for item in observed)
    cache_read_tokens = sum(item["cache_read_tokens"] for item in observed)
    observed_calls = len(observed)
    hit_calls = sum(bool(item["cache_hit"]) for item in observed)
    return {
        "input_tokens": sum(item["input_tokens"] for item in values),
        "output_tokens": sum(item["output_tokens"] for item in values),
        "cache_read_tokens": cache_read_tokens,
        "cache_write_tokens": sum(item["cache_write_tokens"] for item in observed),
        "cache_miss_tokens": sum(item["cache_miss_tokens"] for item in observed),
        "cache_observable_input_tokens": observed_input_tokens,
        "cache_metrics_observed_calls": observed_calls,
        "cache_hit_calls": hit_calls,
        "cache_hit_ratio": (
            round(cache_read_tokens / observed_input_tokens, 6)
            if observed_input_tokens > 0
            else 0.0
        ),
        "cache_request_hit_rate": (
            round(hit_calls / observed_calls, 6)
            if observed_calls > 0
            else 0.0
        ),
        "cache_telemetry_coverage": (
            round(observed_calls / len(calls), 6)
            if calls
            else 0.0
        ),
    }


def serialize_canonical_json(value: Any) -> str:
    """Serialize hash material canonically without changing actual prompt field order."""
    return json.dumps(
        value,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _first_dict(*values: Any) -> dict[str, Any]:
    return next((value for value in values if isinstance(value, dict)), {})


def _first_int(*values: Any) -> int:
    return _optional_first_int(*values) or 0


def _optional_first_int(*values: Any) -> int | None:
    for value in values:
        if value is None:
            continue
        try:
            return max(0, int(value))
        except (TypeError, ValueError):
            continue
    return None


def _raw_attempt_cache_usage(item: dict[str, Any]) -> dict[str, Any]:
    details = _first_dict(
        item.get("input_tokens_details"),
        item.get("prompt_tokens_details"),
    )
    read_values = (
        item.get("prompt_cache_hit_tokens"),
        details.get("cached_tokens"),
        item.get("cached_tokens"),
        item.get("cache_read_input_tokens"),
    )
    write_values = (
        details.get("cache_write_tokens"),
        details.get("cache_creation_input_tokens"),
        item.get("cache_write_tokens"),
        item.get("cache_creation_input_tokens"),
    )
    miss_values = (
        item.get("prompt_cache_miss_tokens"),
        item.get("cache_miss_tokens"),
    )
    return {
        "cache_metrics_observed": any(
            _has_any_value(*values)
            for values in (read_values, write_values, miss_values)
        ),
        "cache_read_tokens": _first_int(*read_values),
        "cache_write_tokens": _first_int(*write_values),
        "cache_miss_tokens": _optional_first_int(*miss_values),
    }


def _has_any_value(*values: Any) -> bool:
    return any(value is not None for value in values)
