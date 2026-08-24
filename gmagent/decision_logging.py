from __future__ import annotations

import json
import logging
import os
import re
import sys
import threading
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_LOGGER = logging.getLogger("gmagent.decision")
_LOGGER_LOCK = threading.Lock()
_FILE_LOCK = threading.Lock()
_CONFIGURED = False
_SENSITIVE_KEY = re.compile(
    r"(?i)(api[_-]?key|authorization|secret|password|^(?:token|access[_-]?token|refresh[_-]?token|auth[_-]?token)$)"
)
_BEARER = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]+")
_INLINE_SECRET = re.compile(
    r"(?i)\b(api[_-]?key|authorization|access[_-]?token|refresh[_-]?token|password|secret)\b\s*[:=]\s*([^\s,;]+)"
)


def new_request_id() -> str:
    return f"gm-{uuid.uuid4().hex[:20]}"


def intent_correlation(request: Any, request_id: str | None = None) -> dict[str, str]:
    event = request.event
    return {
        "request_id": request_id or new_request_id(),
        "trace_id": str(event.trace_id or event.event_id),
        "event_id": str(event.event_id),
        "post_id": str(event.message_id),
        "channel_id": str(event.conversation.id),
        "thread_id": str(event.conversation.thread_id or ""),
    }


def decomposition_correlation(request: Any, request_id: str | None = None) -> dict[str, str]:
    context = request.context if isinstance(request.context, dict) else {}
    evidence = context.get("evidence_context")
    if not isinstance(evidence, dict):
        evidence = (request.task or {}).get("evidence_context") or {}
    event_id = str(context.get("event_id") or evidence.get("event_id") or "")
    post_id = str(
        context.get("post_id")
        or context.get("message_id")
        or evidence.get("post_id")
        or evidence.get("message_id")
        or ""
    )
    return {
        "request_id": request_id or new_request_id(),
        "trace_id": str(context.get("trace_id") or evidence.get("trace_id") or event_id or post_id),
        "event_id": event_id,
        "post_id": post_id,
        "channel_id": str(context.get("channel_id") or evidence.get("channel_id") or context.get("group_key") or ""),
        "thread_id": str(context.get("thread_id") or evidence.get("thread_id") or ""),
    }


def redact(value: Any, key: str = "") -> Any:
    if key and _SENSITIVE_KEY.search(key):
        return "[REDACTED]"
    if isinstance(value, dict):
        return {str(item_key): redact(item_value, str(item_key)) for item_key, item_value in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(item) for item in value]
    if isinstance(value, str):
        value = _BEARER.sub("Bearer [REDACTED]", value)
        return _INLINE_SECRET.sub(r"\1=[REDACTED]", value)
    return value


def _metadata(value: Any) -> Any:
    if isinstance(value, dict):
        return {"type": "object", "keys": sorted(str(key) for key in value), "size": len(value)}
    if isinstance(value, (list, tuple)):
        return {"type": "array", "size": len(value)}
    if isinstance(value, str):
        return {"type": "string", "length": len(value)}
    return value


def _payload(value: Any) -> Any:
    mode = os.getenv("GM_AGENT_LOG_PAYLOAD_MODE", "metadata").strip().lower()
    if mode == "off":
        return {"omitted": True, "mode": "off"}
    cleaned = redact(value)
    if mode == "full":
        return cleaned
    return _metadata(cleaned)


def _configure_logger() -> None:
    global _CONFIGURED
    if _CONFIGURED:
        return
    with _LOGGER_LOCK:
        if _CONFIGURED:
            return
        _LOGGER.handlers.clear()
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(logging.Formatter("%(message)s"))
        _LOGGER.addHandler(handler)
        _LOGGER.setLevel(getattr(logging, os.getenv("GM_AGENT_LOG_LEVEL", "INFO").upper(), logging.INFO))
        _LOGGER.propagate = False
        _CONFIGURED = True


def emit_decision(
    event: str,
    *,
    stage: str,
    correlation: dict[str, Any],
    basis: Any = None,
    result: Any = None,
    input_payload: Any = None,
    output_payload: Any = None,
    duration_ms: int | None = None,
    level: str = "INFO",
    error: Any = None,
) -> dict[str, Any]:
    """Emit one correlation-friendly decision event to stdout and optional JSONL.

    Business payloads are controlled by ``GM_AGENT_LOG_PAYLOAD_MODE``. Secret
    fields are always redacted, including in ``full`` test mode.
    """
    record: dict[str, Any] = {
        "timestamp": datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "level": level.upper(),
        "service": "gmagent",
        "type": "gmagent.decision",
        "event": event,
        "stage": stage,
        "message": event,
        **{key: str(value) for key, value in correlation.items() if value not in (None, "")},
    }
    if basis is not None:
        record["basis"] = redact(basis)
    if result is not None:
        record["result"] = redact(result)
    if input_payload is not None:
        record["input"] = _payload(input_payload)
    if output_payload is not None:
        record["output"] = _payload(output_payload)
    if duration_ms is not None:
        record["duration_ms"] = duration_ms
    if error is not None:
        record["error"] = redact(str(error))
    record = redact(record)
    line = json.dumps(record, ensure_ascii=False, default=str, separators=(",", ":"))
    _configure_logger()
    log_method = getattr(_LOGGER, level.lower(), _LOGGER.info)
    log_method(line)

    log_path = os.getenv("GM_AGENT_DECISION_LOG", "").strip()
    if log_path:
        path = Path(log_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with _FILE_LOCK, path.open("a", encoding="utf-8") as file:
            file.write(line + "\n")
    return record
