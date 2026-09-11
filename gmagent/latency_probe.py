from __future__ import annotations

"""Low-overhead, opt-in latency tracing for the intent pipeline.

The tracer is deliberately inactive unless ``capture_latency_trace`` is used.
This keeps production behavior unchanged while allowing the benchmark CLI to
measure local stages and physical LLM requests in the same trace.
"""

import itertools
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Iterator


@dataclass(slots=True)
class LatencyEvent:
    event_id: str
    name: str
    kind: str
    parent_id: str | None
    start_offset_ms: float
    duration_ms: float
    status: str = "ok"
    attributes: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "name": self.name,
            "kind": self.kind,
            "parent_id": self.parent_id,
            "start_offset_ms": round(self.start_offset_ms, 3),
            "duration_ms": round(self.duration_ms, 3),
            "status": self.status,
            "attributes": dict(self.attributes),
        }


@dataclass(slots=True)
class LatencyTrace:
    name: str
    stream_llm: bool = False
    max_output_tokens: int | None = None
    attributes: dict[str, Any] = field(default_factory=dict)
    trace_id: str = field(default_factory=lambda: f"lat_{uuid.uuid4().hex}")
    started_at: str = field(
        default_factory=lambda: datetime.now(UTC).isoformat()
    )
    events: list[LatencyEvent] = field(default_factory=list)
    _started_perf: float = field(default_factory=time.perf_counter, repr=False)
    _sequence: Any = field(default_factory=lambda: itertools.count(1), repr=False)

    def new_event_id(self) -> str:
        return f"{self.trace_id}_{next(self._sequence)}"

    def add_event(
        self,
        *,
        event_id: str,
        name: str,
        kind: str,
        parent_id: str | None,
        started_perf: float,
        completed_perf: float,
        status: str = "ok",
        attributes: dict[str, Any] | None = None,
    ) -> None:
        self.events.append(LatencyEvent(
            event_id=event_id,
            name=name,
            kind=kind,
            parent_id=parent_id,
            start_offset_ms=max(
                0.0,
                (started_perf - self._started_perf) * 1000,
            ),
            duration_ms=max(0.0, (completed_perf - started_perf) * 1000),
            status=status,
            attributes=dict(attributes or {}),
        ))

    def to_dict(self) -> dict[str, Any]:
        ordered = sorted(
            self.events,
            key=lambda item: (item.start_offset_ms, item.event_id),
        )
        return {
            "trace_id": self.trace_id,
            "name": self.name,
            "started_at": self.started_at,
            "stream_llm": self.stream_llm,
            "max_output_tokens": self.max_output_tokens,
            "attributes": dict(self.attributes),
            "duration_ms": round(
                max(
                    (
                        item.start_offset_ms + item.duration_ms
                        for item in ordered
                    ),
                    default=0.0,
                ),
                3,
            ),
            "events": [item.to_dict() for item in ordered],
        }


_ACTIVE_TRACE: ContextVar[LatencyTrace | None] = ContextVar(
    "gmagent_active_latency_trace",
    default=None,
)
_SPAN_STACK: ContextVar[tuple[str, ...]] = ContextVar(
    "gmagent_latency_span_stack",
    default=(),
)


@contextmanager
def capture_latency_trace(
    name: str,
    *,
    stream_llm: bool = False,
    max_output_tokens: int | None = None,
    attributes: dict[str, Any] | None = None,
) -> Iterator[LatencyTrace]:
    """Activate an isolated trace for the current async context."""

    trace = LatencyTrace(
        name=name,
        stream_llm=stream_llm,
        max_output_tokens=(
            max(1, int(max_output_tokens))
            if max_output_tokens is not None
            else None
        ),
        attributes=dict(attributes or {}),
    )
    trace_token = _ACTIVE_TRACE.set(trace)
    stack_token = _SPAN_STACK.set(())
    try:
        yield trace
    finally:
        _SPAN_STACK.reset(stack_token)
        _ACTIVE_TRACE.reset(trace_token)


@contextmanager
def latency_span(
    name: str,
    *,
    kind: str = "local",
    attributes: dict[str, Any] | None = None,
) -> Iterator[None]:
    """Record a span only when a latency trace is active."""

    trace = _ACTIVE_TRACE.get()
    if trace is None:
        yield
        return

    event_id = trace.new_event_id()
    stack = _SPAN_STACK.get()
    parent_id = stack[-1] if stack else None
    stack_token = _SPAN_STACK.set((*stack, event_id))
    started = time.perf_counter()
    status = "ok"
    final_attributes = dict(attributes or {})
    try:
        yield
    except BaseException as exc:
        status = "error"
        final_attributes["error_type"] = type(exc).__name__
        raise
    finally:
        completed = time.perf_counter()
        _SPAN_STACK.reset(stack_token)
        trace.add_event(
            event_id=event_id,
            name=name,
            kind=kind,
            parent_id=parent_id,
            started_perf=started,
            completed_perf=completed,
            status=status,
            attributes=final_attributes,
        )


def active_latency_trace() -> LatencyTrace | None:
    return _ACTIVE_TRACE.get()


def streaming_llm_timing_requested() -> bool:
    trace = _ACTIVE_TRACE.get()
    return bool(trace and trace.stream_llm)


def benchmark_max_output_tokens() -> int | None:
    trace = _ACTIVE_TRACE.get()
    return trace.max_output_tokens if trace else None


def record_llm_latency(
    *,
    name: str,
    provider: str,
    model: str,
    started_perf: float,
    completed_perf: float,
    timing: dict[str, Any],
    usage: dict[str, Any] | None,
    status: str = "ok",
    attributes: dict[str, Any] | None = None,
) -> None:
    """Attach one physical provider request to the active intent trace."""

    trace = _ACTIVE_TRACE.get()
    if trace is None:
        return
    stack = _SPAN_STACK.get()
    merged = {
        "provider": provider,
        "model": model,
        **dict(timing),
        **{
            key: int((usage or {}).get(key) or 0)
            for key in (
                "input_tokens",
                "output_tokens",
                "total_tokens",
                "cache_read_tokens",
                "cache_write_tokens",
                "cache_miss_tokens",
            )
        },
        **dict(attributes or {}),
    }
    decode_ms = float(merged.get("decode_ms") or 0)
    output_tokens = int(merged.get("output_tokens") or 0)
    merged["decode_tokens_per_second"] = (
        round(max(0, output_tokens - 1) / (decode_ms / 1000), 3)
        if decode_ms > 0 and output_tokens > 1
        else None
    )
    trace.add_event(
        event_id=trace.new_event_id(),
        name=name,
        kind="llm",
        parent_id=stack[-1] if stack else None,
        started_perf=started_perf,
        completed_perf=completed_perf,
        status=status,
        attributes=merged,
    )


__all__ = [
    "LatencyEvent",
    "LatencyTrace",
    "active_latency_trace",
    "benchmark_max_output_tokens",
    "capture_latency_trace",
    "latency_span",
    "record_llm_latency",
    "streaming_llm_timing_requested",
]
