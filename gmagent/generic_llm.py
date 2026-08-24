from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

from .llm_config import LLMTarget
from .openai_compatible_chat import (
    OpenAICompatibleResponseError,
    call_openai_compatible_intent_skill,
    call_openai_compatible_structured_skill,
)
from .schema import IntentResult

T = TypeVar("T")

# Negotiation is isolated by endpoint and model. Primary and fallback may use
# different providers and structured-output capabilities even in one request.
_PROTOCOL_CACHE: dict[tuple[str, str], tuple[str, bool, str]] = {}


async def run_generic_intent_skill(
    payload: dict[str, Any],
    *,
    target: LLMTarget,
    timeout_seconds: float,
) -> tuple[IntentResult, dict[str, Any]]:
    async def invoke(
        mode: str,
        strict_tool_schema: bool,
        request_overrides: dict[str, Any] | None,
    ):
        return await call_openai_compatible_intent_skill(
            payload,
            api_key=target.api_key,
            base_url=target.base_url,
            model=target.model,
            provider_label=f"Generic-{target.role}",
            timeout_seconds=timeout_seconds,
            structured_output_mode=mode,
            strict_tool_schema=strict_tool_schema,
            request_overrides=request_overrides,
            tls_verify=target.tls_verify,
        )

    result, meta = await _with_protocol_negotiation(target, invoke)
    return result, {
        "provider": "generic",
        **target.safe_metadata(),
        **meta,
    }


async def run_generic_structured_skill(
    payload: dict[str, Any],
    *,
    target: LLMTarget,
    timeout_seconds: float,
    instructions: str,
    output_name: str,
    output_schema: dict[str, Any],
    parse_output: Callable[[str], T],
    tool_description: str,
) -> tuple[T, dict[str, Any]]:
    async def invoke(
        mode: str,
        strict_tool_schema: bool,
        request_overrides: dict[str, Any] | None,
    ):
        return await call_openai_compatible_structured_skill(
            payload,
            api_key=target.api_key,
            base_url=target.base_url,
            model=target.model,
            provider_label=f"Generic-{target.role}",
            timeout_seconds=timeout_seconds,
            instructions=instructions,
            output_name=output_name,
            output_schema=output_schema,
            tool_name=f"emit_{output_name}",
            tool_description=tool_description,
            parse_output=parse_output,
            structured_output_mode=mode,
            strict_tool_schema=strict_tool_schema,
            request_overrides=request_overrides,
            tls_verify=target.tls_verify,
        )

    result, meta = await _with_protocol_negotiation(target, invoke)
    return result, {
        "provider": "generic",
        **target.safe_metadata(),
        **meta,
    }


async def _with_protocol_negotiation(
    target: LLMTarget,
    invoke: Callable[
        [str, bool, dict[str, Any] | None],
        Awaitable[tuple[T, dict[str, Any]]],
    ],
) -> tuple[T, dict[str, Any]]:
    cache_key = (target.base_url, target.model)
    cached = _PROTOCOL_CACHE.get(cache_key)
    candidates = [
        *([cached] if cached is not None else []),
        ("json_schema", False, "default"),
        ("named_tool", True, "default"),
        ("named_tool", False, "default"),
    ]
    ordered: list[tuple[str, bool, str]] = []
    for candidate in candidates:
        if candidate not in ordered:
            ordered.append(candidate)

    attempts: list[dict[str, Any]] = []
    last_error: OpenAICompatibleResponseError | None = None
    candidate_index = 0
    while candidate_index < len(ordered):
        mode, strict_tool_schema, request_profile = ordered[candidate_index]
        candidate_index += 1
        request_overrides = (
            {"thinking": {"type": "disabled"}}
            if request_profile == "thinking_disabled"
            else None
        )
        try:
            result, meta = await invoke(mode, strict_tool_schema, request_overrides)
        except OpenAICompatibleResponseError as exc:
            attempts.append(
                {
                    "mode": mode,
                    "strict_tool_schema": strict_tool_schema,
                    "request_profile": request_profile,
                    "status": exc.status_code,
                }
            )
            if not _can_negotiate_after(exc):
                raise
            if (
                mode == "named_tool"
                and request_profile == "default"
                and _requires_non_thinking_tool_call(exc)
            ):
                non_thinking_candidate = (
                    mode,
                    strict_tool_schema,
                    "thinking_disabled",
                )
                if non_thinking_candidate not in ordered:
                    ordered.insert(candidate_index, non_thinking_candidate)
            last_error = exc
            continue
        _PROTOCOL_CACHE[cache_key] = (
            mode,
            strict_tool_schema,
            request_profile,
        )
        attempts.append(
            {
                "mode": mode,
                "strict_tool_schema": strict_tool_schema,
                "request_profile": request_profile,
                "status": "succeeded",
            }
        )
        return result, {
            **meta,
            "protocol_attempts": attempts,
            "protocol_negotiated": len(attempts) > 1,
        }

    assert last_error is not None  # candidates is never empty
    raise last_error


def _can_negotiate_after(exc: OpenAICompatibleResponseError) -> bool:
    # 400/422 are the common responses for unsupported response_format,
    # strict-tool, or tool_choice shapes. Authentication, missing models,
    # throttling and server failures are model-attempt failures, not protocol
    # negotiation signals.
    return exc.status_code in {400, 422}


def _requires_non_thinking_tool_call(exc: OpenAICompatibleResponseError) -> bool:
    detail = exc.detail.casefold()
    return "thinking mode" in detail and "tool_choice" in detail


def clear_protocol_cache() -> None:
    """Testing hook; runtime callers rely on automatic cache population."""

    _PROTOCOL_CACHE.clear()
