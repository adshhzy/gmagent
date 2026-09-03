from __future__ import annotations

from collections import defaultdict

from gmagent import service_logging


def test_middleware_summary_flushes_without_llm(monkeypatch) -> None:
    """A quiet LLM minute must not suppress PostgreSQL or Redis summaries."""
    records: list[tuple[str, str, dict[str, object]]] = []
    monkeypatch.setattr(
        service_logging,
        "emit",
        lambda typ, message, **fields: records.append((typ, message, fields)),
    )
    monkeypatch.setattr(service_logging, "_llm_values", defaultdict(int))
    monkeypatch.setattr(service_logging, "_llm_durations", [])
    monkeypatch.setattr(service_logging, "_middleware", {})

    service_logging.observe_middleware(
        "postgres_request_summary", "postgres_client", 7, True
    )
    service_logging._flush()

    assert len(records) == 1
    typ, _message, fields = records[0]
    assert typ == "event"
    assert fields["action"] == "postgres_request_summary"
    assert fields["request_total"] == 1
    assert fields["duration_avg"] == 7
    assert fields["duration_max"] == 7
