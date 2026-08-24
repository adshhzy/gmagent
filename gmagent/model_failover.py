from __future__ import annotations

import asyncio
import os
import re
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, TypeVar

import httpx

from .llm_config import LLMTarget
from .openai_client import OpenAIResponseError
from .openai_compatible_chat import OpenAICompatibleResponseError, StructuredOutputError


T = TypeVar("T")


@dataclass(frozen=True)
class ModelAttempt:
    model: str
    status: str
    duration_ms: int
    error_type: str | None = None
    error: str | None = None
    circuit_open: bool = False
    role: str | None = None
    endpoint_host: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "model": self.model,
            "status": self.status,
            "duration_ms": self.duration_ms,
            "error_type": self.error_type,
            "error": self.error,
            "circuit_open": self.circuit_open,
            "role": self.role,
            "endpoint_host": self.endpoint_host,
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
        targets: list[LLMTarget] | None = None,
        enabled: bool | None = None,
        attempt_timeout_seconds: float | None = None,
        total_timeout_seconds: float | None = None,
        circuit_fail_threshold: int | None = None,
        circuit_cooldown_seconds: float | None = None,
    ) -> None:
        if targets is not None:
            # Do not deduplicate configured slots. Identical targets explicitly
            # mean that the same endpoint/model may be attempted twice.
            self.candidates: list[str | LLMTarget] = list(targets)
        else:
            primary = str(primary_model or os.getenv("GM_AGENT_MODEL") or "").strip()
            configured_fallbacks = (
                fallback_models
                if fallback_models is not None
                else _csv(os.getenv("GM_AGENT_INTENT_FALLBACK_MODELS", ""))
            )
            self.candidates = _unique([primary, *configured_fallbacks])
        self.models = [_candidate_model(candidate) for candidate in self.candidates]
        self.enabled = (
            len(self.candidates) > 1
            if targets is not None
            else (
                enabled
                if enabled is not None
                else _env_bool("GM_AGENT_MODEL_FAILOVER_ENABLED", True)
            )
        )
        if not self.enabled and self.models:
            self.models = self.models[:1]
            self.candidates = self.candidates[:1]
        generic_targets = targets is not None
        self.attempt_timeout_seconds = _positive_float(
            attempt_timeout_seconds,
            (
                os.getenv("GM_AGENT_LLM_ATTEMPT_TIMEOUT_SECONDS")
                if generic_targets
                else os.getenv("GM_AGENT_MODEL_ATTEMPT_TIMEOUT_SECONDS")
            ),
            fallback=(
                90.0
                if generic_targets
                else float(os.getenv("GM_AGENT_TIMEOUT_SECONDS", "30"))
            ),
        )
        self.total_timeout_seconds = _positive_float(
            total_timeout_seconds,
            (
                os.getenv("GM_AGENT_LLM_TOTAL_TIMEOUT_SECONDS")
                if generic_targets
                else os.getenv("GM_AGENT_MODEL_TOTAL_TIMEOUT_SECONDS")
            ),
            fallback=(
                190.0 if generic_targets else max(self.attempt_timeout_seconds, 60.0)
            ),
        )
        self.circuit_fail_threshold = _bounded_int(
            circuit_fail_threshold,
            (
                os.getenv("GM_AGENT_LLM_CIRCUIT_FAIL_THRESHOLD")
                if generic_targets
                else os.getenv("GM_AGENT_MODEL_CIRCUIT_FAIL_THRESHOLD")
            ),
            fallback=3,
            minimum=1,
            maximum=20,
        )
        self.circuit_cooldown_seconds = _positive_float(
            circuit_cooldown_seconds,
            (
                os.getenv("GM_AGENT_LLM_CIRCUIT_COOLDOWN_SECONDS")
                if generic_targets
                else os.getenv("GM_AGENT_MODEL_CIRCUIT_COOLDOWN_SECONDS")
            ),
            fallback=60.0 if generic_targets else 30.0,
        )
        self._circuits: dict[str, _CircuitState] = {}

    async def run(
        self,
        call: Callable[[str | LLMTarget], Awaitable[T]],
    ) -> tuple[T, dict[str, Any]]:
        if not self.candidates:
            raise RuntimeError("no primary LLM is configured")
        started = time.monotonic()
        deadline = started + self.total_timeout_seconds
        attempts: list[ModelAttempt] = []
        last_error: BaseException | None = None

        for index, candidate in enumerate(self.candidates):
            model = _candidate_model(candidate)
            if self._circuit_is_open(candidate):
                attempts.append(ModelAttempt(
                    model=model,
                    status="skipped",
                    duration_ms=0,
                    error_type="circuit_open",
                    error="model circuit is open",
                    circuit_open=True,
                    **_attempt_target_fields(candidate),
                ))
                continue

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                last_error = TimeoutError("intent model failover budget exhausted")
                break
            timeout = min(self.attempt_timeout_seconds, remaining)
            attempt_started = time.monotonic()
            try:
                result = await asyncio.wait_for(call(candidate), timeout=timeout)
            except Exception as exc:
                if not is_failover_eligible(exc):
                    raise
                next_candidate = (
                    self.candidates[index + 1]
                    if index + 1 < len(self.candidates)
                    else None
                )
                same_target_non_retryable = (
                    isinstance(candidate, LLMTarget)
                    and isinstance(next_candidate, LLMTarget)
                    and candidate.same_endpoint_as(next_candidate)
                    and not is_same_target_retry_eligible(exc)
                )
                last_error = exc
                self._record_failure(candidate)
                attempts.append(ModelAttempt(
                    model=model,
                    status="failed",
                    duration_ms=int((time.monotonic() - attempt_started) * 1000),
                    error_type=type(exc).__name__,
                    error=_safe_error(exc),
                    **_attempt_target_fields(candidate),
                ))
                if same_target_non_retryable:
                    break
                continue

            self._record_success(candidate)
            attempts.append(ModelAttempt(
                model=model,
                status="success",
                duration_ms=int((time.monotonic() - attempt_started) * 1000),
                **_attempt_target_fields(candidate),
            ))
            primary_candidate = self.candidates[0]
            same_target_retry = (
                index > 0
                and isinstance(primary_candidate, LLMTarget)
                and isinstance(candidate, LLMTarget)
                and primary_candidate.same_endpoint_as(candidate)
            )
            return result, {
                "primary_model": self.models[0],
                "selected_model": model,
                "selected_role": candidate.role if isinstance(candidate, LLMTarget) else None,
                "fallback_used": index > 0 and not same_target_retry,
                "same_target_retry_used": same_target_retry,
                "attempts": [attempt.to_dict() for attempt in attempts],
                "duration_ms": int((time.monotonic() - started) * 1000),
            }

        raise ModelFailoverExhausted(attempts, last_error)

    def _circuit_is_open(self, candidate: str | LLMTarget) -> bool:
        state = self._circuits.get(_candidate_circuit_key(candidate))
        if state is None or state.opened_at is None:
            return False
        if time.monotonic() - state.opened_at >= self.circuit_cooldown_seconds:
            state.failures = 0
            state.opened_at = None
            return False
        return True

    def _record_failure(self, candidate: str | LLMTarget) -> None:
        key = _candidate_circuit_key(candidate)
        state = self._circuits.setdefault(key, _CircuitState())
        state.failures += 1
        if state.failures >= self.circuit_fail_threshold:
            state.opened_at = time.monotonic()

    def _record_success(self, candidate: str | LLMTarget) -> None:
        self._circuits[_candidate_circuit_key(candidate)] = _CircuitState()


def is_failover_eligible(exc: BaseException) -> bool:
    if isinstance(exc, (
        StructuredOutputError,
        asyncio.TimeoutError,
        TimeoutError,
        httpx.TransportError,
        httpx.TimeoutException,
    )):
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        return status in {401, 402, 403, 404, 408, 409, 425, 429} or status >= 500
    if isinstance(exc, OpenAIResponseError):
        # Authentication/authorization and missing-model failures are scoped to
        # one configured provider/model and may be recovered by the next one.
        # Other semantic/business 4xx responses remain fail-closed and never
        # trip the provider circuit.
        return exc.status_code in {401, 402, 403, 404, 408, 409, 425, 429} or exc.status_code >= 500
    if isinstance(exc, OpenAICompatibleResponseError):
        return exc.status_code in {401, 402, 403, 404, 408, 409, 425, 429} or exc.status_code >= 500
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
        return status in {401, 402, 403, 404, 408, 409, 425, 429} or status >= 500
    return False


def is_same_target_retry_eligible(exc: BaseException) -> bool:
    """Retry an identical target only when another call can plausibly differ."""

    if isinstance(exc, (StructuredOutputError, asyncio.TimeoutError, TimeoutError)):
        return True
    if isinstance(exc, (httpx.TransportError, httpx.TimeoutException)):
        return True
    if isinstance(exc, (OpenAIResponseError, OpenAICompatibleResponseError)):
        return exc.status_code in {408, 409, 425, 429} or exc.status_code >= 500
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        return status in {408, 409, 425, 429} or status >= 500
    text = str(exc).casefold()
    if any(marker in text for marker in (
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
        return status in {408, 409, 425, 429} or status >= 500
    return False


def _candidate_model(candidate: str | LLMTarget) -> str:
    return candidate.model if isinstance(candidate, LLMTarget) else str(candidate)


def _candidate_circuit_key(candidate: str | LLMTarget) -> str:
    return candidate.circuit_key if isinstance(candidate, LLMTarget) else str(candidate)


def _attempt_target_fields(candidate: str | LLMTarget) -> dict[str, str | None]:
    if isinstance(candidate, LLMTarget):
        return {"role": candidate.role, "endpoint_host": candidate.endpoint_host}
    return {"role": None, "endpoint_host": None}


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
