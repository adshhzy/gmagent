from __future__ import annotations

import asyncio
import os
import re
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, TypeVar

import httpx

from .openai_client import OpenAIResponseError
from .openai_compatible_chat import StructuredOutputError
from .structured_llm import StructuredSkillConfigurationError


T = TypeVar("T")


@dataclass(frozen=True)
class ModelAttempt:
    model: str
    status: str
    duration_ms: int
    error_type: str | None = None
    error: str | None = None
    circuit_open: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "model": self.model,
            "status": self.status,
            "duration_ms": self.duration_ms,
            "error_type": self.error_type,
            "error": self.error,
            "circuit_open": self.circuit_open,
        }


class ModelFailoverExhausted(RuntimeError):
    def __init__(self, attempts: list[ModelAttempt], last_error: BaseException | None) -> None:
        super().__init__("all configured intent models failed")
        self.attempts = attempts
        self.last_error = last_error


@dataclass
class _CircuitState:
    failures: int = 0
    opened_at: float | None = None


class ModelFailoverController:
    """Sequential, request-local model failover with a per-model circuit breaker.

    Provider clients retain responsibility for retries against the same model.
    This controller moves to the next configured model only after those retries
    are exhausted, so a valid semantic result is never re-litigated by another
    provider.
    """

    def __init__(
        self,
        *,
        primary_model: str | None,
        fallback_models: list[str] | None = None,
        enabled: bool | None = None,
        attempt_timeout_seconds: float | None = None,
        total_timeout_seconds: float | None = None,
        circuit_fail_threshold: int | None = None,
        circuit_cooldown_seconds: float | None = None,
    ) -> None:
        primary = str(primary_model or os.getenv("GM_AGENT_MODEL") or "").strip()
        configured_fallbacks = (
            fallback_models
            if fallback_models is not None
            else _csv(os.getenv("GM_AGENT_INTENT_FALLBACK_MODELS", ""))
        )
        self.models = _unique([primary, *configured_fallbacks])
        self.enabled = (
            enabled
            if enabled is not None
            else _env_bool("GM_AGENT_MODEL_FAILOVER_ENABLED", True)
        )
        if not self.enabled and self.models:
            self.models = self.models[:1]
        self.attempt_timeout_seconds = _positive_float(
            attempt_timeout_seconds,
            os.getenv("GM_AGENT_MODEL_ATTEMPT_TIMEOUT_SECONDS"),
            fallback=float(os.getenv("GM_AGENT_TIMEOUT_SECONDS", "30")),
        )
        self.total_timeout_seconds = _positive_float(
            total_timeout_seconds,
            os.getenv("GM_AGENT_MODEL_TOTAL_TIMEOUT_SECONDS"),
            fallback=max(self.attempt_timeout_seconds, 60.0),
        )
        self.circuit_fail_threshold = _bounded_int(
            circuit_fail_threshold,
            os.getenv("GM_AGENT_MODEL_CIRCUIT_FAIL_THRESHOLD"),
            fallback=3,
            minimum=1,
            maximum=20,
        )
        self.circuit_cooldown_seconds = _positive_float(
            circuit_cooldown_seconds,
            os.getenv("GM_AGENT_MODEL_CIRCUIT_COOLDOWN_SECONDS"),
            fallback=30.0,
        )
        self._circuits: dict[str, _CircuitState] = {}

    async def run(
        self,
        call: Callable[[str], Awaitable[T]],
    ) -> tuple[T, dict[str, Any]]:
        if not self.models:
            raise RuntimeError("GM_AGENT_MODEL is not configured")
        started = time.monotonic()
        deadline = started + self.total_timeout_seconds
        attempts: list[ModelAttempt] = []
        last_error: BaseException | None = None

        for index, model in enumerate(self.models):
            if self._circuit_is_open(model):
                attempts.append(ModelAttempt(
                    model=model,
                    status="skipped",
                    duration_ms=0,
                    error_type="circuit_open",
                    error="model circuit is open",
                    circuit_open=True,
                ))
                continue

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                last_error = TimeoutError("intent model failover budget exhausted")
                break
            timeout = min(self.attempt_timeout_seconds, remaining)
            attempt_started = time.monotonic()
            try:
                result = await asyncio.wait_for(call(model), timeout=timeout)
            except Exception as exc:
                if not is_failover_eligible(exc):
                    raise
                last_error = exc
                self._record_failure(model)
                attempts.append(ModelAttempt(
                    model=model,
                    status="failed",
                    duration_ms=int((time.monotonic() - attempt_started) * 1000),
                    error_type=type(exc).__name__,
                    error=_safe_error(exc),
                ))
                continue

            self._record_success(model)
            attempts.append(ModelAttempt(
                model=model,
                status="success",
                duration_ms=int((time.monotonic() - attempt_started) * 1000),
            ))
            return result, {
                "primary_model": self.models[0],
                "selected_model": model,
                "fallback_used": index > 0,
                "attempts": [attempt.to_dict() for attempt in attempts],
                "duration_ms": int((time.monotonic() - started) * 1000),
            }

        raise ModelFailoverExhausted(attempts, last_error)

    def _circuit_is_open(self, model: str) -> bool:
        state = self._circuits.get(model)
        if state is None or state.opened_at is None:
            return False
        if time.monotonic() - state.opened_at >= self.circuit_cooldown_seconds:
            state.failures = 0
            state.opened_at = None
            return False
        return True

    def _record_failure(self, model: str) -> None:
        state = self._circuits.setdefault(model, _CircuitState())
        state.failures += 1
        if state.failures >= self.circuit_fail_threshold:
            state.opened_at = time.monotonic()

    def _record_success(self, model: str) -> None:
        self._circuits[model] = _CircuitState()


def is_failover_eligible(exc: BaseException) -> bool:
    if isinstance(exc, (
        StructuredOutputError,
        StructuredSkillConfigurationError,
        asyncio.TimeoutError,
        TimeoutError,
        httpx.TransportError,
        httpx.TimeoutException,
    )):
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        return status in {401, 403, 404, 408, 409, 425, 429} or status >= 500
    if isinstance(exc, OpenAIResponseError):
        # Authentication/authorization and missing-model failures are scoped to
        # one configured provider/model and may be recovered by the next one.
        # Other semantic/business 4xx responses remain fail-closed and never
        # trip the provider circuit.
        return exc.status_code in {401, 403, 404, 408, 409, 425, 429} or exc.status_code >= 500
    if not isinstance(exc, RuntimeError):
        return False
    text = str(exc).casefold()
    if any(marker in text for marker in (
        "api key is not set",
        "model not found",
        "model does not exist",
        "model_not_found",
        "invalid model",
        "did not contain output",
        "empty response",
        "connection failed",
        "timed out",
        "timeout",
        "too many requests",
        "rate limit",
        "temporarily unavailable",
    )):
        return True
    status_match = re.search(r"(?:api|http)\s+(\d{3})", text)
    if status_match:
        status = int(status_match.group(1))
        return status in {401, 403, 404, 408, 409, 425, 429} or status >= 500
    return False


def _safe_error(exc: BaseException) -> str:
    value = " ".join(str(exc).split())
    return value[:500]


def _csv(value: str) -> list[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


def _unique(values: list[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        normalized = str(value or "").strip()
        if normalized and normalized not in seen:
            result.append(normalized)
            seen.add(normalized)
    return result


def _env_bool(name: str, fallback: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return fallback
    return value.strip().casefold() not in {"0", "false", "no", "off"}


def _positive_float(
    explicit: float | None,
    configured: str | None,
    *,
    fallback: float,
) -> float:
    try:
        value = float(explicit if explicit is not None else configured or fallback)
    except (TypeError, ValueError):
        value = fallback
    return max(0.1, value)


def _bounded_int(
    explicit: int | None,
    configured: str | None,
    *,
    fallback: int,
    minimum: int,
    maximum: int,
) -> int:
    try:
        value = int(explicit if explicit is not None else configured or fallback)
    except (TypeError, ValueError):
        value = fallback
    return max(minimum, min(value, maximum))
