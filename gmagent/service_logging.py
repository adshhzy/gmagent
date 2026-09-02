"""Fixed-path logging and minute summaries for GM Agent."""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from collections import defaultdict
from logging.handlers import WatchedFileHandler
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit


LOG_DIR = Path("/opt/ai/gmagent/logs")
SERVICE = "gmagent"
_FIELD_ALIASES = {
    "duration_ms": "duration",
    "duration_ms_avg": "duration_avg",
    "duration_ms_max": "duration_max",
    "run_duration_ms": "run_duration",
    "queue_wait_ms": "queue_wait",
    "dispatch_to_start_ms": "dispatch_to_start",
    "total_duration_ms": "total_duration",
}
_UUID_SEGMENT = re.compile(r"(?i)(?<=/)[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}(?=/|$)")
_ULID_SEGMENT = re.compile(r"(?i)(?<=/)[0-9a-hjkmnp-tv-z]{26}(?=/|$)")
_NUMERIC_SEGMENT = re.compile(r"(?<=/)\d+(?=/|$)")

_lock = threading.Lock()
_llm_values: dict[str, Any] = defaultdict(int)
_llm_durations: list[int] = []
_llm_started = time.monotonic()
_middleware: dict[tuple[str, str], tuple[dict[str, int], list[int], float]] = {}


def route_template(path: object) -> str:
    """Return a stable API aggregation key while retaining the raw path."""
    value = str(path or "").split("?", 1)[0] or "/"
    value = _UUID_SEGMENT.sub("{id}", value)
    value = _ULID_SEGMENT.sub("{id}", value)
    return _NUMERIC_SEGMENT.sub("{id}", value)


def configure() -> None:
    """Route ordinary Python diagnostics to the local raw error log."""
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    if any(getattr(handler, "_gm_error", False) for handler in root.handlers):
        return
    handler = WatchedFileHandler(LOG_DIR / "error.log", encoding="utf-8")
    handler._gm_error = True  # type: ignore[attr-defined]
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    )
    root.addHandler(handler)
    root.setLevel(logging.INFO)


def emit(typ: str, message: str, **fields: Any) -> None:
    """Write reportable JSON and keep readable traffic context locally."""
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    if typ in {"access", "request"}:
        fields.setdefault("route", route_template(fields.get("path") or urlsplit(str(fields.get("url") or "")).path))
    fields = {_FIELD_ALIASES.get(key, key): int(round(value)) if key in _FIELD_ALIASES and isinstance(value, (int, float)) else value for key, value in fields.items() if key not in {"service", "log_kind"}}
    row = {
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "log_topic": SERVICE,
        "log_schema": "ai.log.v1",
        "level": "INFO",
        "type": typ,
        "message": message,
        **fields,
    }
    with _lock, (LOG_DIR / "run.log").open("a", encoding="utf-8") as output:
        output.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")

    if typ in {"access", "request"}:
        details = " ".join(f"{key}={value}" for key, value in fields.items())
        with (LOG_DIR / "error.log").open("a", encoding="utf-8") as output:
            output.write(f"{row['timestamp']} INFO {SERVICE}: {message} {details}\n")


def request(
    target: str,
    method: str,
    url: str,
    status_code: int,
    duration_ms: int,
    **fields: Any,
) -> None:
    """Record one outbound request without retaining request payloads."""
    parsed = urlsplit(url)
    server_port = parsed.port or (
        443 if parsed.scheme == "https" else 80 if parsed.scheme == "http" else 0
    )
    emit(
        "request",
        "upstream request completed",
        component="http_client",
        target=target,
        method=method,
        url=url,
        status_code=status_code,
        duration_ms=int(duration_ms),
        client_address="",
        client_port=0,
        server_address=parsed.hostname or "",
        server_port=server_port,
        **fields,
    )


def observe_llm(
    duration_ms: int,
    success: bool,
    provider: str,
    model: str,
    input_tokens: int = 0,
    output_tokens: int = 0,
) -> None:
    """Accumulate safe LLM metadata for the one-minute event."""
    with _lock:
        _llm_values["request_total"] += 1
        _llm_values["success_total" if success else "failed_total"] += 1
        bucket = (
            "5ms"
            if duration_ms <= 5
            else "20ms"
            if duration_ms <= 20
            else "100ms"
            if duration_ms <= 100
            else "over_100ms"
        )
        _llm_values[bucket] += 1
        _llm_values["provider"] = provider
        _llm_values["model"] = model
        _llm_values["input_tokens"] += max(0, int(input_tokens))
        _llm_values["output_tokens"] += max(0, int(output_tokens))
        _llm_durations.append(duration_ms)


def observe_middleware(
    action: str, component: str, duration_ms: int, success: bool
) -> None:
    """Accumulate one Redis or PostgreSQL round trip."""
    with _lock:
        values, durations, _ = _middleware.setdefault(
            (action, component), (defaultdict(int), [], time.monotonic())
        )
        values["request_total"] += 1
        values["success_total" if success else "failed_total"] += 1
        bucket = (
            "5ms"
            if duration_ms <= 5
            else "20ms"
            if duration_ms <= 20
            else "100ms"
            if duration_ms <= 100
            else "over_100ms"
        )
        values[bucket] += 1
        durations.append(duration_ms)


def _flush() -> None:
    """Flush every non-empty summary independently once per minute."""
    global _llm_values, _llm_durations, _llm_started
    with _lock:
        llm_values, llm_durations, llm_started = (
            _llm_values,
            _llm_durations,
            _llm_started,
        )
        _llm_values = defaultdict(int)
        _llm_durations = []
        _llm_started = time.monotonic()

        middleware = []
        for (action, component), (values, durations, started) in _middleware.items():
            if durations:
                middleware.append((action, component, values, durations, started))
            _middleware[(action, component)] = (defaultdict(int), [], time.monotonic())

    if llm_durations:
        emit(
            "event",
            "llm_client minute summary",
            action="llm_request_summary",
            component="llm_client",
            window_seconds=max(1, int(time.monotonic() - llm_started)),
            duration_ms_avg=int(sum(llm_durations) / len(llm_durations)),
            duration_ms_max=max(llm_durations),
            **llm_values,
        )
    for action, component, values, durations, started in middleware:
        emit(
            "event",
            f"{component} minute summary",
            action=action,
            component=component,
            window_seconds=max(1, int(time.monotonic() - started)),
            duration_ms_avg=int(sum(durations) / len(durations)),
            duration_ms_max=max(durations),
            **values,
        )


def start() -> None:
    """Start the service-local minute flush worker."""
    configure()

    def run() -> None:
        while True:
            time.sleep(60)
            _flush()

    threading.Thread(target=run, name="log-minute-summary", daemon=True).start()
