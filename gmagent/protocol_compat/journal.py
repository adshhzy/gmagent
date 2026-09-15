"""Per-invocation audit, including rejected proposals; never shared global state."""
import os
from time import perf_counter
from ..openai_compatible_chat import StructuredOutputError

from .adapter import normalize_protocol_output
from .recovery_context import preserve_action_retry_proposal


def protocol_compat_enabled():
    return os.getenv("GM_AGENT_PROTOCOL_COMPAT_ENABLED", "1").strip().lower() not in {"0", "false", "off"}


class CompatibilityJournal:
    def __init__(self, kind, *, task_delta_count=None):
        self.kind = kind
        self.task_delta_count = task_delta_count
        self.attempts = []
        self.enabled = protocol_compat_enabled()

    def parse(self, raw, parser):
        if not self.enabled:
            return parser(raw)
        started = perf_counter()
        entry = {"contract": "PC-1", "original_output": raw, "status": "rejected"}
        try:
            adapted = normalize_protocol_output(raw, kind=self.kind, task_delta_count=self.task_delta_count)
            entry.update(adapted.as_audit(), normalized_output=adapted.json_text)
            result = parser(adapted.json_text)
            invalid = getattr(getattr(result, "batch", result), "invalid_message_results", None)
            if invalid:
                entry["status"] = "partially_rejected"
            else:
                entry["status"] = "accepted"
            return result
        except Exception as exc:
            exc.protocol_original_output = raw
            entry["error_type"] = type(exc).__name__
            entry["error"] = str(exc)
            if isinstance(exc, ValueError) and not isinstance(exc, StructuredOutputError):
                wrapped = StructuredOutputError(str(exc), category="protocol_or_schema_invalid",
                    output_text=raw, response_meta={})
                wrapped.protocol_original_output = raw
                raise wrapped from exc
            raise
        finally:
            entry["parse_elapsed_ms"] = (perf_counter() - started) * 1000
            self.attempts.append(entry)

    def attach(self, meta):
        if self.enabled:
            meta["protocol_compatibility"] = {"contract": "PC-1", "attempts": list(self.attempts),
                "adapted_attempts": sum(bool(v.get("changed")) for v in self.attempts)}
        return meta


async def invoke_with_compatibility(call, *, compat_kind, compat_delta_count=None, **kwargs):
    journal = CompatibilityJournal(compat_kind, task_delta_count=compat_delta_count)
    parser = kwargs["parse_output"]
    kwargs["parse_output"] = lambda raw: journal.parse(raw, parser)
    builder = kwargs.get("retry_payload_builder")
    if journal.enabled and compat_kind == "action" and builder is not None:
        kwargs["retry_payload_builder"] = lambda base, error, attempt: preserve_action_retry_proposal(
            builder(base, error, attempt), error)
    try:
        payload = kwargs.pop("payload")
        result, meta = await call(payload, **kwargs)
    except Exception as exc:
        # Structured transport attaches aggregated usage before rethrowing.
        # Preserve the audit for terminal failures as well as successful retries.
        for name in ("planner_meta", "response_meta"):
            value = getattr(exc, name, None)
            if isinstance(value, dict):
                journal.attach(value)
        raise
    return result, journal.attach(meta)
