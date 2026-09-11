from __future__ import annotations

import math
import time
from json import JSONDecodeError
from collections import Counter, defaultdict
from typing import Any, get_args

from .protocol import ListChange, ScalarChange, RelativeCostChange, RelativeCostOffsetChange, ListField, ScalarField


def percentile(values: list[float], quantile: float) -> float | None:
    """Nearest-rank percentile; unavailable samples stay null, never zero."""
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[max(0, math.ceil(quantile * len(ordered)) - 1)], 2)


class EvaluationInterpreterRecorder:
    """Observe actual interpreter invocations, avoiding stale session traces.

    Used only by offline evaluators. Metadata identifies mock/stub runs even
    when a development provider incorrectly labels them llm_called=True.
    The wrapped interpreter and its errors retain their normal behavior.
    """

    def __init__(self, interpreter: Any) -> None:
        self.interpreter = interpreter
        self.calls: list[dict[str, Any]] = []

    def __getattr__(self, name: str) -> Any:
        return getattr(self.interpreter, name)

    async def interpret_request(self, **kwargs: Any) -> Any:
        return await self._invoke("initial_request", "interpret_request", kwargs)

    async def interpret_feedback(self, **kwargs: Any) -> Any:
        return await self._invoke("feedback", "interpret_feedback", kwargs)

    async def _invoke(self, kind: str, method: str, kwargs: dict[str, Any]) -> Any:
        started = time.perf_counter()
        record: dict[str, Any] = {"kind": kind, "status": "completed"}
        meta: dict[str, Any] = {}
        try:
            result = await getattr(self.interpreter, method)(**kwargs)
            meta = result[1]
            analysis = result[0]
            if hasattr(analysis, "decision"):
                record.update({
                    "analysisDecision": analysis.decision,
                    "confidence": getattr(analysis, "confidence", None),
                    "changedFields": list(getattr(analysis, "changed_fields", []))[:20],
                    "protocolChangeDescriptors": _protocol_change_descriptors(analysis),
                    "maxRecommendations": getattr(analysis, "max_recommendations", None),
                    "nextBatch": getattr(analysis, "next_batch", None),
                    "lifecycleAction": getattr(analysis, "lifecycle_action", None),
                    "requiredCapabilityIds": list(getattr(analysis, "required_capability_ids", []))[:12],
                    "optionalCapabilityIds": list(getattr(analysis, "optional_capability_ids", []))[:12],
                    "requiredAgentIds": list(getattr(analysis, "required_agent_ids", []))[:20],
                    "excludedAgentIds": list(getattr(analysis, "excluded_agent_ids", []))[:20],
                    "selectedRecommendationNumber": getattr(analysis, "selected_recommendation_number", None),
                    "selectedRecommendationLabel": getattr(analysis, "selected_recommendation_label", None),
                    "clarificationQuestions": [
                        str(question)[:300]
                        for question in getattr(analysis, "clarification_questions", [])[:2]
                    ],
                    "deliverables": [str(value)[:200] for value in getattr(analysis, "deliverables", [])[:3]],
                    "constraintPatch": (
                        analysis.constraints.model_dump(by_alias=True, exclude_none=True)
                        if hasattr(analysis, "constraints") else {}
                    ),
                })
            return result
        except Exception as exc:
            record["status"] = "failed"
            record["errorType"] = type(exc).__name__
            record.update(_safe_failure_diagnostic(exc))
            for field in ("planner_meta", "formation_meta", "metadata", "meta"):
                candidate = getattr(exc, field, None)
                if isinstance(candidate, dict):
                    meta = candidate
                    break
            raise
        finally:
            provider = str(meta.get("provider") or "")
            simulated = (
                kwargs.get("force_mock", False)
                or provider.casefold() in {"mock", "stub", "test"}
                or provider.casefold().startswith(("test-", "mock-", "stub-"))
                or meta.get("execution_mode") == "mock"
                or bool(meta.get("usedMock")) or bool(meta.get("used_mock"))
            )
            called = bool(meta.get("llm_called")) and not simulated
            execution_mode = (
                "mock" if simulated else "fallback" if record["status"] == "failed"
                else "live" if called else "deterministic"
            )
            record.update({
                "executionMode": execution_mode,
                "realLLMCalled": called,
                "provider": provider or None,
                "model": meta.get("model"),
                "latencyMs": round((time.perf_counter() - started) * 1000, 2),
                "attemptCount": meta.get("attempt_count"),
                "retryCount": meta.get("retry_count"),
                "inputTokens": _token(meta, "input_tokens"),
                "outputTokens": _token(meta, "output_tokens"),
                "totalTokens": _token(meta, "total_tokens"),
                "stageLatencyMs": meta.get("stage_latency_ms") or {},
                "modelAttempts": meta.get("model_attempts") or [],
                "firstPassSchemaValid": (
                    meta.get("first_pass_schema_valid")
                    if isinstance(meta.get("first_pass_schema_valid"), bool) else None
                ),
                "diagnosticCoverage": meta.get("diagnostic_coverage"),
                "parseAttempted": (
                    (meta.get("model_attempts") or [{}])[0].get("parse_attempted")
                    if meta.get("model_attempts") else meta.get("parse_attempted")
                ),
                "protocolVersion": meta.get("protocol_version"),
            })
            first_attempt = (meta.get("model_attempts") or [{}])[0]
            for stage in ("syntax", "core_schema", "business_contract", "authorization"):
                value = meta.get(f"first_pass_{stage}_valid", first_attempt.get(f"{stage}_valid"))
                record[f"firstPass{_stage_label(stage)}Valid"] = value if isinstance(value, bool) else None
            self.calls.append(record)


def _protocol_change_descriptors(analysis: Any) -> list[dict[str, str]]:
    """Offline diagnostic shape only: no values, IDs, evidence or raw output."""
    descriptors = []
    fields = set(get_args(ListField)) | set(get_args(ScalarField))
    for change in getattr(analysis, "_protocol_changes", [])[:20]:
        if not isinstance(change, (ListChange, ScalarChange, RelativeCostChange, RelativeCostOffsetChange)):
            continue
        if change.field not in fields or change.op not in {"set", "keep", "add", "remove", "scale", "offset"}:
            continue
        descriptor = {"field": change.field, "operation": change.op}
        basis = getattr(change, "basis", None)
        if basis in {"initial", "current", "history"}:
            descriptor["basis"] = basis
        direction = getattr(change, "direction", None)
        if direction in {"add", "subtract"}:
            descriptor["direction"] = direction
        descriptors.append(descriptor)
    return descriptors


def summarize_measurements(
    calls: list[dict[str, Any]],
    turns: list[dict[str, Any]],
    *,
    requested_mode: str,
) -> dict[str, Any]:
    modes = Counter(call["executionMode"] for call in calls)
    stages: dict[str, list[float]] = defaultdict(list)
    for turn in turns:
        stages["service_turn"].append(turn["latencyMs"])
        stages[f"service_{turn['action']}"].append(turn["latencyMs"])
        if turn.get("recommendationRelevant"):
            stages["recommendation_request"].append(turn["latencyMs"])
        if turn.get("recommendationRequested"):
            stages["requested_recommendation_operation"].append(turn["latencyMs"])
        for name, value in turn.get("stageLatencyMs", {}).items():
            if isinstance(value, (int, float)) and value >= 0:
                stages[name].append(float(value))
    stages["interpreter"] = [call["latencyMs"] for call in calls]
    tokens: dict[str, Any] = {"scope": "real_llm_invocations_only"}
    for field in ("inputTokens", "outputTokens", "totalTokens"):
        observed = [
            call[field] for call in calls
            if call[field] is not None and call["realLLMCalled"]
        ]
        tokens[field] = {
            "total": sum(observed) if observed else None,
            "observedInvocations": len(observed),
        }
    initial_calls = [call for call in calls if call["kind"] == "initial_request"]
    live_calls = [call for call in calls if call["realLLMCalled"]]
    first_pass_observed = [call for call in live_calls
                           if isinstance(call.get("firstPassSchemaValid"), bool)
                           and call.get("parseAttempted") is True]
    first_pass_valid = sum(call["firstPassSchemaValid"] is True for call in first_pass_observed)
    failure_categories = Counter(
        call.get("failureCategory", "unclassified") for call in calls if call["status"] == "failed"
    )
    provider_attempt_failures = Counter(
        attempt["failure_category"] for call in calls if call["realLLMCalled"]
        for attempt in call.get("modelAttempts", []) if attempt.get("failure_category")
    )
    return {
        "requestedMode": requested_mode,
        "executionModeCounts": dict(modes),
        "interpreterInvocationCount": len(calls),
        "realLLMInvocationCount": sum(call["realLLMCalled"] for call in calls),
        "mockInvocationCount": modes["mock"],
        "failedInvocationCount": sum(call["status"] == "failed" for call in calls),
        "failureCategoryCounts": dict(failure_categories),
        "providerAttemptFailureCategoryCounts": dict(provider_attempt_failures),
        "firstPassStructured": {
            "realInvocationCount": len(live_calls),
            "observedCount": len(first_pass_observed),
            "validCount": first_pass_valid,
            "invalidCount": len(first_pass_observed) - first_pass_valid,
            "unknownCount": len(live_calls) - len(first_pass_observed),
            "validityRate": _rate(first_pass_valid, len(first_pass_observed)),
            "observationCoverage": _rate(len(first_pass_observed), len(live_calls)),
        },
        # Additive diagnostics: none of these replace the original combined
        # schema/contract gate. A skipped layer is unknown, never valid.
        "firstPassStages": {
            stage: _summarize_first_pass_stage(live_calls, stage)
            for stage in ("syntax", "core_schema", "business_contract", "authorization")
        },
        "structuredNormalizations": _summarize_normalizations(live_calls),
        "liveInitialRequestCoverage": _rate(
            sum(call["realLLMCalled"] for call in initial_calls), len(initial_calls),
        ),
        "llmFallbackRate": _rate(
            sum(call["status"] == "failed" for call in calls), len(calls),
        ),
        "tokens": tokens,
        "latencyMs": {
            name: {
                "sampleCount": len(values), "p50": percentile(values, 0.5),
                "p95": percentile(values, 0.95),
                "max": round(max(values), 2) if values else None,
            }
            for name, values in sorted(stages.items())
        },
        "measuredBoundary": "standalone service; IM queue and card delivery not measured",
    }


def _stage_label(stage: str) -> str:
    return "".join(word.capitalize() for word in stage.split("_"))


def _summarize_first_pass_stage(calls: list[dict[str, Any]], stage: str) -> dict[str, Any]:
    field = f"firstPass{_stage_label(stage)}Valid"
    observed = [call for call in calls
                if call.get("parseAttempted") is True and isinstance(call.get(field), bool)]
    valid = sum(call[field] is True for call in observed)
    return {
        "realInvocationCount": len(calls), "observedCount": len(observed),
        "validCount": valid, "invalidCount": len(observed) - valid,
        "unknownCount": len(calls) - len(observed),
        "validityRate": _rate(valid, len(observed)),
        "observationCoverage": _rate(len(observed), len(calls)),
        "unknownReasonCounts": dict(Counter(
            "first_parse_not_observed" if call.get("parseAttempted") is not True
            else "stage_not_observed_or_legacy_trace"
            for call in calls if call.get("parseAttempted") is not True
            or not isinstance(call.get(field), bool)
        )),
    }


def _summarize_normalizations(calls: list[dict[str, Any]]) -> dict[str, Any]:
    attempts = [attempt for call in calls for attempt in call.get("modelAttempts", [])]
    first_attempts = [(call.get("modelAttempts") or [{}])[0] for call in calls]
    def codes(attempt: dict[str, Any]) -> set[str]:
        return {code for code in attempt.get("normalization_codes", []) if isinstance(code, str)}
    return {
        "scope": "real_llm_invocations_only",
        "firstPassNormalizedInvocationCount": sum(bool(codes(attempt)) for attempt in first_attempts),
        "firstPassCodeCounts": dict(Counter(code for attempt in first_attempts for code in codes(attempt))),
        "normalizedAttemptCount": sum(bool(codes(attempt)) for attempt in attempts),
        "attemptCodeCounts": dict(Counter(code for attempt in attempts for code in codes(attempt))),
        "countingUnit": "unique_code_per_attempt_not_normalized_item_count",
    }


def _token(meta: dict[str, Any], field: str) -> int | None:
    value = meta.get(field)
    if value is None:
        usage = meta.get("usage") or {}
        value = usage.get(field) if isinstance(usage, dict) else None
    return value if isinstance(value, int) and value >= 0 else None


def _rate(hits: int, total: int) -> float | None:
    return round(hits / total, 4) if total else None


def _safe_failure_diagnostic(error: BaseException) -> dict[str, Any]:
    """Describe transport/schema failures without serializing model inputs.

    Pydantic's default str(error) includes input_value, which can contain the
    full model response or prompt. Only public error location/type/message
    fields are retained here; arbitrary provider exception text is omitted.
    """
    underlying = error
    seen: set[int] = set()
    for _ in range(8):
        seen.add(id(underlying))
        nested = getattr(underlying, "last_error", None) or underlying.__cause__
        if not isinstance(nested, BaseException) or id(nested) in seen:
            break
        underlying = nested
    name = type(underlying).__name__
    validation_errors: list[dict[str, Any]] = []
    if name == "ValidationError" and callable(getattr(underlying, "errors", None)):
        try:
            details = underlying.errors(include_input=False, include_context=False, include_url=False)
        except TypeError:
            details = []
        validation_errors = [{
            "location": list(item.get("loc", ())),
            "type": item.get("type"),
            # The Pydantic error code and field path locate the schema defect;
            # custom validator messages may contain user text and are omitted.
        } for item in details[:8]]
        category = "structured_output_validation"
        message = "; ".join(
            f"{'.'.join(map(str, item['location']))}: {item['type']}"
            for item in validation_errors
        ) or "Structured output did not match the declared schema."
    elif isinstance(underlying, JSONDecodeError):
        category = "structured_output_parse"
        message = f"Invalid JSON at line {underlying.lineno}, column {underlying.colno}: {underlying.msg}"
    elif isinstance(underlying, TimeoutError) or "timeout" in name.casefold():
        category, message = "timeout", "Model invocation exceeded its time budget."
    elif name == "GroupFormationLLMDisabled":
        category, message = "disabled", "Group formation LLM is disabled by configuration."
    else:
        status = getattr(underlying, "status_code", None)
        category = (
            "authentication" if status in {401, 403}
            else "rate_limit" if status == 429
            else "provider_request" if status is not None
            else "model_or_output_error"
        )
        message = f"{name}: provider status {status}" if isinstance(status, int) else (
            f"{name}: model invocation failed; arbitrary exception content omitted."
        )
    return {
        "underlyingErrorType": name, "underlyingErrorMessage": message[:400],
        "failureCategory": category, "validationErrors": validation_errors,
    }
