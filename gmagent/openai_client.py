from __future__ import annotations

import asyncio
import json
import os
import time
from collections.abc import Callable
from typing import Any, TypeVar

import httpx

from .intent_skill import INTENT_SKILL_INSTRUCTIONS, TASK_DELTA_SKILL_INSTRUCTIONS
from .llm_io_logging import emit_llm_io
from .latency_probe import benchmark_max_output_tokens
from .mock_skill import mock_intent_skill
from .prompt_cache import (
    build_prompt_cache_diagnostics,
    normalize_cache_usage,
    serialize_prompt_payload,
)
from .runtime_policy import fallback_to_mock_enabled, resolve_mock_reason
from .schema import INTENT_OUTPUT_SCHEMA, IntentResult, empty_intent_result
from .task_delta_contract import (
    INTENT_DELTA_OUTPUT_SCHEMA,
    IntentDeltaResult,
    canonicalize_task_delta_transport_aliases,
    intent_delta_to_legacy,
)


OPENAI_RESPONSES_URL = "https://api.openai.com/v1/responses"
DEFAULT_OPENAI_MODEL = "gpt-5.4-mini"
DEFAULT_OPENAI_TIMEOUT_SECONDS = 30.0
DEFAULT_AVAILABLE_MODELS = [
    "gpt-5.4-mini",
    "gpt-5.4-mini-2026-03-17",
    "gpt-5-nano",
    "gpt-5-nano-2025-08-07",
    "gpt-5.4",
    "gpt-5.4-2026-03-05",
    "gpt-5.4-nano",
    "gpt-5.4-nano-2026-03-17",
    "gpt-5.4-pro",
    "gpt-5.4-pro-2026-03-05",
    "gpt-5.5",
    "gpt-5.5-2026-04-23",
    "gpt-5.5-pro",
    "gpt-5.5-pro-2026-04-23",
    "gpt-5.6-luna",
    "gpt-5.6-sol",
    "gpt-5.6-terra",
    "gpt-5.3-chat-latest",
    "gpt-5.2",
    "gpt-5.2-2025-12-11",
    "gpt-5.2-chat-latest",
    "gpt-5.2-pro",
    "gpt-5.2-pro-2025-12-11",
    "gpt-5.1",
    "gpt-5.1-2025-11-13",
    "gpt-5.1-chat-latest",
    "gpt-5",
    "gpt-5-2025-08-07",
    "gpt-5-chat-latest",
    "gpt-5-mini",
    "gpt-5-mini-2025-08-07",
    "gpt-5-pro",
    "gpt-5-pro-2025-10-06",
    "gpt-4.1",
    "gpt-4.1-2025-04-14",
    "gpt-4.1-mini",
    "gpt-4.1-mini-2025-04-14",
    "gpt-4.1-nano",
    "gpt-4.1-nano-2025-04-14",
    "gpt-4o",
    "gpt-4o-2024-08-06",
    "gpt-4o-2024-11-20",
    "gpt-4o-mini",
    "gpt-4o-mini-2024-07-18",
    "o1",
    "o1-2024-12-17",
    "o1-pro",
    "o1-pro-2025-03-19",
    "o3",
    "o3-2025-04-16",
    "o3-mini",
    "o3-mini-2025-01-31",
    "o4-mini",
    "o4-mini-2025-04-16",
]


T = TypeVar("T")


class OpenAIResponseError(RuntimeError):
    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(f"OpenAI API {status_code}: {detail}")
        self.status_code = status_code


async def run_intent_skill(
    payload: dict[str, Any],
    *,
    force_mock: bool = False,
    model: str | None = None,
    reasoning_effort: str | None = None,
    timeout_seconds: float | None = None,
) -> tuple[IntentResult, dict[str, Any]]:
    started_at = time.perf_counter()
    api_key = os.getenv("OPENAI_API_KEY")
    mock_reason = resolve_mock_reason(
        force_mock=force_mock,
        api_key=api_key,
        credential_name="OPENAI_API_KEY",
    )
    if mock_reason:
        result = mock_intent_skill(payload)
        return result, {
            "provider": "mock",
            "model": "local-heuristic",
            "usedMock": True,
            "used_mock": True,
            "reason": mock_reason,
            "latency_ms": _elapsed_ms(started_at),
            "usage": _empty_usage(),
        }

    selected_model = model or os.getenv("GM_AGENT_MODEL", DEFAULT_OPENAI_MODEL)
    attempt_history: list[dict[str, Any]] = []
    retry_limit = _transient_retry_limit()
    try:
        for attempt in range(1, retry_limit + 2):
            try:
                result, response_meta = await _call_openai_responses(
                    payload,
                    api_key=api_key,
                    model=selected_model,
                    reasoning_effort=reasoning_effort
                    or os.getenv("GM_AGENT_REASONING_EFFORT", "low"),
                    timeout_seconds=timeout_seconds
                    or float(os.getenv("GM_AGENT_TIMEOUT_SECONDS", str(DEFAULT_OPENAI_TIMEOUT_SECONDS))),
                )
                attempt_history.append({
                    "attempt": attempt,
                    "status": "succeeded",
                    "response_id": response_meta.get("response_id"),
                })
                break
            except Exception as exc:
                attempt_history.append({
                    "attempt": attempt,
                    "status": "failed",
                    "error": _exception_message(exc),
                    "transient": _is_transient_openai_error(exc),
                })
                if attempt > retry_limit or not _is_transient_openai_error(exc):
                    raise
                await asyncio.sleep(_retry_backoff_seconds(attempt))
        else:  # pragma: no cover
            raise RuntimeError("OpenAI retry loop exhausted")
        return result, {
            "provider": "openai",
            "model": selected_model,
            "usedMock": False,
            "used_mock": False,
            "latency_ms": _elapsed_ms(started_at),
            "attempt_count": len(attempt_history),
            "retry_count": max(0, len(attempt_history) - 1),
            "attempts": attempt_history,
            **response_meta,
        }
    except Exception as exc:
        if fallback_to_mock_enabled():
            result = empty_intent_result(
                "OpenAI call failed; state update skipped for safety"
            )
            return result, {
                "provider": "openai",
                "model": selected_model,
                "usedMock": False,
                "used_mock": False,
                "callFailed": True,
                "call_failed": True,
                "fallbackFrom": "openai",
                "fallback_from": "openai",
                "fallbackMode": "safe_noop",
                "fallback_mode": "safe_noop",
                "failure_category": (
                    "transient_api_error"
                    if _is_transient_openai_error(exc)
                    else "provider_api_error"
                ),
                "attempt_count": max(1, len(attempt_history)),
                "retry_count": max(0, len(attempt_history) - 1),
                "attempts": attempt_history,
                "error": _exception_message(exc),
                "latency_ms": _elapsed_ms(started_at),
                "usage": _empty_usage(),
            }
        raise


async def _call_openai_responses(
    payload: dict[str, Any],
    *,
    api_key: str,
    model: str,
    reasoning_effort: str,
    timeout_seconds: float,
) -> tuple[IntentResult, dict[str, Any]]:
    use_v3 = os.getenv(
        "GM_AGENT_INTENT_CONTRACT_VERSION",
        "3.0",
    ).strip() != "2.0"
    result, meta = await call_openai_structured_skill(
        payload,
        api_key=api_key,
        model=model,
        reasoning_effort=reasoning_effort,
        timeout_seconds=timeout_seconds,
        instructions=(
            TASK_DELTA_SKILL_INSTRUCTIONS if use_v3 else INTENT_SKILL_INSTRUCTIONS
        ),
        output_name=(
            "gm_agent_intent_delta_v3" if use_v3 else "gm_agent_intent_result_v2"
        ),
        output_schema=(INTENT_DELTA_OUTPUT_SCHEMA if use_v3 else INTENT_OUTPUT_SCHEMA),
        parse_output=(
            _parse_openai_task_delta_output
            if use_v3
            else IntentResult.model_validate_json
        ),
    )
    meta["intent_contract_version"] = "3.0" if use_v3 else "2.0"
    return result, meta


def _parse_openai_task_delta_output(raw: str) -> IntentResult:
    data = json.loads(raw)
    canonicalizations: list[str] = []
    canonicalize_task_delta_transport_aliases(data, canonicalizations)
    parsed = intent_delta_to_legacy(IntentDeltaResult.model_validate(data))
    # OpenAI strict structured output should not need aliases.  Retain them on
    # the in-memory result only through the canonical projection; callers may
    # reject any future semantic (non-vocabulary) mismatch.
    return parsed


async def call_openai_structured_skill(
    payload: dict[str, Any],
    *,
    api_key: str,
    model: str,
    reasoning_effort: str,
    timeout_seconds: float,
    instructions: str,
    output_name: str,
    output_schema: dict[str, Any],
    parse_output: Callable[[str], T],
    max_output_tokens: int | None = None,
) -> tuple[T, dict[str, Any]]:
    """Call OpenAI Responses with a caller-supplied strict structured contract."""
    cache_diagnostics = build_prompt_cache_diagnostics(
        payload,
        model=model,
        instructions=instructions,
        output_name=output_name,
        output_schema=output_schema,
    )
    request_body = {
        "model": model,
        "prompt_cache_key": cache_diagnostics["prompt_cache_key"],
        "input": [
            {
                "role": "system",
                "content": instructions,
            },
            {
                "role": "user",
                "content": serialize_prompt_payload(payload),
            },
        ],
        "reasoning": {
            "effort": reasoning_effort,
        },
        "text": {
            "format": {
                "type": "json_schema",
                "name": output_name,
                "schema": output_schema,
                "strict": True,
            }
        },
    }
    if max_output_tokens is not None:
        request_body["max_output_tokens"] = _bounded_output_tokens(
            max_output_tokens, benchmark_max_output_tokens()
        )

    started = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=timeout_seconds) as client:
            response = await client.post(
                OPENAI_RESPONSES_URL,
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json=request_body,
            )
    except Exception as exc:
        emit_llm_io(
            phase=f"gmagent.{output_name}", provider="openai", model=model,
            request_body=request_body, response_body=None,
            duration_ms=int((time.perf_counter() - started) * 1000),
            status="transport_error",
            error=f"{type(exc).__name__}: {exc}",
        )
        raise

    if response.status_code >= 400:
        emit_llm_io(
            phase=f"gmagent.{output_name}", provider="openai", model=model,
            request_body=request_body, response_body={"raw": response.text[:4000]},
            duration_ms=int((time.perf_counter() - started) * 1000), status=response.status_code,
            error=f"OpenAI HTTP {response.status_code}",
        )
        raise OpenAIResponseError(response.status_code, response.text[:600])

    body = response.json()
    output_text = _extract_output_text(body)
    response_meta = {
        "response_id": body.get("id"),
        "usage": _normalize_usage(body.get("usage")),
        **cache_diagnostics,
        "prompt_cache_key_sent": True,
        **({"max_output_tokens": request_body["max_output_tokens"]}
           if "max_output_tokens" in request_body else {}),
    }
    incomplete_details = body.get("incomplete_details")
    incomplete_reason = (
        incomplete_details.get("reason")
        if isinstance(incomplete_details, dict) else None
    )
    if body.get("status") == "incomplete" or incomplete_reason == "max_output_tokens":
        # Imported at call time to preserve the existing client import graph.
        from .openai_compatible_chat import StructuredOutputError

        truncated = incomplete_reason == "max_output_tokens"
        response_meta.update({
            "response_status": body.get("status"),
            "incomplete_reason": incomplete_reason,
            "output_truncated": truncated,
        })
        error = "OpenAI structured output was incomplete; partial output was not parsed"
        emit_llm_io(
            phase=f"gmagent.{output_name}", provider="openai", model=model,
            request_body=request_body, response_body=body,
            duration_ms=int((time.perf_counter() - started) * 1000),
            status=response.status_code, error=error,
        )
        raise StructuredOutputError(
            error,
            category="output_truncated" if truncated else "output_incomplete",
            response_meta=response_meta,
            output_text=output_text,
        )
    if not output_text:
        raise RuntimeError("OpenAI response did not contain output text")
    parsed = parse_output(output_text)
    emit_llm_io(
        phase=f"gmagent.{output_name}", provider="openai", model=model,
        request_body=request_body, response_body=body,
        parsed_output=(parsed.model_dump() if hasattr(parsed, "model_dump") else parsed),
        duration_ms=int((time.perf_counter() - started) * 1000), status=response.status_code,
    )
    return parsed, response_meta


def _bounded_output_tokens(requested: int, *other_limits: Any) -> int:
    """Validate an opt-in per-call budget and honor tighter existing limits."""
    if isinstance(requested, bool) or not isinstance(requested, int) or requested < 1:
        raise ValueError("max_output_tokens must be a positive integer")
    valid_limits = [
        value for value in other_limits
        if isinstance(value, int) and not isinstance(value, bool) and value > 0
    ]
    return min(requested, *valid_limits) if valid_limits else requested


def _extract_output_text(body: dict[str, Any]) -> str:
    output_text = body.get("output_text")
    if isinstance(output_text, str):
        return output_text

    output = body.get("output")
    if isinstance(output, list):
        for item in output:
            content = item.get("content") if isinstance(item, dict) else None
            if not isinstance(content, list):
                continue
            for part in content:
                if not isinstance(part, dict):
                    continue
                if isinstance(part.get("text"), str):
                    return part["text"]
                if isinstance(part.get("json"), dict):
                    return json.dumps(part["json"], ensure_ascii=False)

    return ""


def _elapsed_ms(started_at: float) -> int:
    return int(round((time.perf_counter() - started_at) * 1000))


def _exception_message(exc: Exception) -> str:
    detail = str(exc).strip()
    return f"{type(exc).__name__}: {detail}" if detail else type(exc).__name__


def _empty_usage() -> dict[str, Any]:
    return {
        "input_tokens": 0,
        "output_tokens": 0,
        "total_tokens": 0,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "cache_miss_tokens": 0,
        "cache_hit_ratio": 0.0,
        "raw": {},
    }


def _normalize_usage(usage: Any) -> dict[str, Any]:
    if not isinstance(usage, dict):
        return _empty_usage()

    input_tokens = usage.get("input_tokens", usage.get("prompt_tokens", 0)) or 0
    output_tokens = usage.get("output_tokens", usage.get("completion_tokens", 0)) or 0
    total_tokens = usage.get("total_tokens", input_tokens + output_tokens) or 0
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": total_tokens,
        **normalize_cache_usage(usage, input_tokens=int(input_tokens)),
        "raw": usage,
    }


def _transient_retry_limit() -> int:
    try:
        value = int(os.getenv("OPENAI_TRANSIENT_RETRIES", "2"))
    except ValueError:
        value = 2
    return max(0, min(value, 4))


def _retry_backoff_seconds(attempt: int) -> float:
    try:
        base = float(os.getenv("OPENAI_RETRY_BACKOFF_SECONDS", "0.5"))
    except ValueError:
        base = 0.5
    return max(0.0, min(base * (2 ** max(0, attempt - 1)), 8.0))


def _is_transient_openai_error(exc: BaseException) -> bool:
    if isinstance(exc, OpenAIResponseError):
        return exc.status_code in {408, 409, 425, 429} or exc.status_code >= 500
    return isinstance(exc, (
        httpx.ConnectError,
        httpx.ReadError,
        httpx.WriteError,
        httpx.PoolTimeout,
        httpx.ConnectTimeout,
        httpx.ReadTimeout,
        httpx.WriteTimeout,
        httpx.RemoteProtocolError,
    ))
