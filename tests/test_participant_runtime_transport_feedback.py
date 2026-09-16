"""Transport outages never become unrelated or a successful count change."""
import asyncio
from dataclasses import replace

import httpx

from test_group_formation_participants import setup, send


def test_connect_timeout_has_stage_message_and_no_business_edit(setup, monkeypatch):
    service, context, _ = setup
    prior, _ = send(service, context)

    async def unavailable(*args, **kwargs):
        raise httpx.ConnectTimeout("private provider details")

    monkeypatch.setattr("gmagent.group_formation.participants.run_structured_skill", unavailable)
    current = replace(context, text="加两个Agent", message_id="transport-outage")
    edit, mode = asyncio.run(service.interpret(current, prior))
    assert mode == "llm_unavailable" and edit.action == "clarify"
    assert edit.target_agents is None and not edit.semantic_operations
    assert edit.semantic_metrics["failureCategory"] == "ConnectTimeout"
    assert edit.semantic_metrics["failureStage"] == "connection"
    assert "连接" in edit.clarification_reason and "private" not in edit.clarification_reason
    assert service.continuation_metrics["timeouts"] == 1
    assert service.repository.load(context) == prior
