from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Iterator

from .decision_logging import redact
from .llm_config import current_llm_target
from .service_logging import observe_llm


_CORRELATION: ContextVar[dict[str, str]] = ContextVar(
    "gmagent_llm_correlation",
    default={},
)
_FILE_LOCK = threading.Lock()


@contextmanager
def bind_llm_correlation(correlation: dict[str, Any]) -> Iterator[None]:
    token = _CORRELATION.set(
        {str(key): str(value) for key, value in correlation.items() if value not in (None, "")}
    )
    try:
        yield
    finally:
        _CORRELATION.reset(token)


def _metadata(value: Any) -> Any:
    encoded = json.dumps(value, ensure_ascii=False, default=str, separators=(",", ":"))
    return {
        "type": type(value).__name__,
        "length": len(encoded),
        "sha256": hashlib.sha256(encoded.encode("utf-8")).hexdigest(),
        **({"keys": sorted(str(key) for key in value)} if isinstance(value, dict) else {}),
    }


def _payload(value: Any) -> Any:
    mode = os.getenv("GM_AGENT_LLM_IO_MODE", "metadata").strip().lower()
    cleaned = redact(value)
    if mode == "full":
        maximum = max(4096, int(os.getenv("GM_AGENT_LLM_IO_MAX_BYTES", "262144")))
        encoded = json.dumps(cleaned, ensure_ascii=False, default=str)
        if len(encoded.encode("utf-8")) <= maximum:
            return cleaned
        return {**_metadata(cleaned), "truncated": True, "max_bytes": maximum}
    return _metadata(cleaned)


def _usage_tokens(response_body: dict[str, Any] | None) -> tuple[int, int]:
    usage = (response_body or {}).get("usage") if isinstance(response_body, dict) else None
    if not isinstance(usage, dict):
        return 0, 0
    input_tokens = usage.get("input_tokens", usage.get("prompt_tokens", 0))
    output_tokens = usage.get("output_tokens", usage.get("completion_tokens", 0))
    try:
        return max(0, int(input_tokens or 0)), max(0, int(output_tokens or 0))
    except (TypeError, ValueError):
        return 0, 0


def emit_llm_io(
    *,
    phase: str,
    provider: str,
    model: str,
    request_body: dict[str, Any],
    response_body: dict[str, Any] | None,
    duration_ms: int,
    status: int | str,
    parsed_output: Any = None,
    error: str | None = None,
) -> None:
    """Best-effort LLM IO capture; observability must never break inference."""

    input_tokens, output_tokens = _usage_tokens(response_body)
    observe_llm(
        int(duration_ms),
        str(status).startswith("2"),
        provider,
        model,
        input_tokens,
        output_tokens,
    )
    mode = os.getenv("GM_AGENT_LLM_IO_MODE", "metadata").strip().lower()
    path_text = os.getenv("GM_AGENT_LLM_IO_LOG", "").strip()
    if mode == "off" or not path_text:
        return
    correlation = dict(_CORRELATION.get())
    target = current_llm_target()
    record: dict[str, Any] = {
        "ts_unix": time.time(),
        "phase": phase,
        "component": "gmagent",
        "provider": provider,
        "model": model,
        "duration_ms": duration_ms,
        "status": status,
        **(target.safe_metadata() if target is not None else {}),
        **correlation,
        "request": {"body": _payload(request_body)},
        "response": {
            "body": _payload(response_body or {}),
            "parsed_output": _payload(parsed_output) if parsed_output is not None else None,
        },
    }
    if error:
        record["error"] = str(redact(error))
    try:
        path = Path(path_text)
        path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(redact(record), ensure_ascii=False, default=str, separators=(",", ":"))
        with _FILE_LOCK, path.open("a", encoding="utf-8") as file:
            file.write(line + "\n")
    except Exception:
        # Logging is diagnostics-only and must never change the decision result.
        return
