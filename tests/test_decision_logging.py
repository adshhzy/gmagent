from __future__ import annotations

import json

from gmagent.decision_logging import emit_decision, redact


def test_redact_always_removes_credentials():
    value = redact({
        "authorization": "Bearer top-secret",
        "nested": {"api_key": "secret-value", "text": "password=also-secret"},
    })

    assert value["authorization"] == "[REDACTED]"
    assert value["nested"]["api_key"] == "[REDACTED]"
    assert "also-secret" not in value["nested"]["text"]


def test_emit_full_payload_jsonl_keeps_business_data_and_redacts_secret(tmp_path, monkeypatch):
    path = tmp_path / "orchestration.jsonl"
    monkeypatch.setenv("GM_AGENT_LOG_PAYLOAD_MODE", "full")
    monkeypatch.setenv("GM_AGENT_DECISION_LOG", str(path))

    emit_decision(
        "gmagent.intent.request",
        stage="api_input",
        correlation={"trace_id": "trace-1", "post_id": "post-1"},
        basis={"endpoint": "/api/v1/orchestration/intent-evaluations"},
        result={"accepted": True},
        input_payload={"event": {"content": {"text": "生成发布计划"}}, "token": "secret"},
    )

    record = json.loads(path.read_text(encoding="utf-8"))
    assert record["input"]["event"]["content"]["text"] == "生成发布计划"
    assert record["input"]["token"] == "[REDACTED]"
    assert record["post_id"] == "post-1"
