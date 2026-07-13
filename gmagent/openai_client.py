from __future__ import annotations

import json
import os
import time
from typing import Any

import httpx

from .intent_skill import INTENT_SKILL_INSTRUCTIONS
from .mock_skill import mock_intent_skill
from .schema import INTENT_OUTPUT_SCHEMA, IntentResult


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
    if force_mock or os.getenv("GM_AGENT_MOCK_LLM") == "1" or not api_key:
        reason = "forced mock" if force_mock else "OPENAI_API_KEY is not set"
        result = mock_intent_skill(payload)
        return result, {
            "provider": "mock",
            "model": "local-heuristic",
            "usedMock": True,
            "used_mock": True,
            "reason": reason,
            "latency_ms": _elapsed_ms(started_at),
            "usage": _empty_usage(),
        }

    try:
        result, response_meta = await _call_openai_responses(
            payload,
            api_key=api_key,
            model=model or os.getenv("GM_AGENT_MODEL", DEFAULT_OPENAI_MODEL),
            reasoning_effort=reasoning_effort
            or os.getenv("GM_AGENT_REASONING_EFFORT", "low"),
            timeout_seconds=timeout_seconds
            or float(os.getenv("GM_AGENT_TIMEOUT_SECONDS", str(DEFAULT_OPENAI_TIMEOUT_SECONDS))),
        )
        return result, {
            "provider": "openai",
            "model": model or os.getenv("GM_AGENT_MODEL", DEFAULT_OPENAI_MODEL),
            "usedMock": False,
            "used_mock": False,
            "latency_ms": _elapsed_ms(started_at),
            **response_meta,
        }
    except Exception as exc:
        if os.getenv("GM_AGENT_FALLBACK_TO_MOCK", "1") != "0":
            result = mock_intent_skill(payload)
            return result, {
                "provider": "mock",
                "model": "local-heuristic",
                "usedMock": True,
                "used_mock": True,
                "fallbackFrom": "openai",
                "fallback_from": "openai",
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
    request_body = {
        "model": model,
        "input": [
            {
                "role": "system",
                "content": INTENT_SKILL_INSTRUCTIONS,
            },
            {
                "role": "user",
                "content": json.dumps(payload, ensure_ascii=False),
            },
        ],
        "reasoning": {
            "effort": reasoning_effort,
        },
        "text": {
            "format": {
                "type": "json_schema",
                "name": "gm_agent_intent_result_v2",
                "schema": INTENT_OUTPUT_SCHEMA,
                "strict": True,
            }
        },
    }

    async with httpx.AsyncClient(timeout=timeout_seconds) as client:
        response = await client.post(
            OPENAI_RESPONSES_URL,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json=request_body,
        )

    if response.status_code >= 400:
        raise RuntimeError(f"OpenAI API {response.status_code}: {response.text[:600]}")

    body = response.json()
    output_text = _extract_output_text(body)
    if not output_text:
        raise RuntimeError("OpenAI response did not contain output text")
    return IntentResult.model_validate_json(output_text), {
        "response_id": body.get("id"),
        "usage": _normalize_usage(body.get("usage")),
    }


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
        "raw": usage,
    }
