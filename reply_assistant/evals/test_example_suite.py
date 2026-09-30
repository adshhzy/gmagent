"""Offline contract checks for the opt-in evaluation driver, never real API calls."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from reply_assistant.config import Settings
from reply_assistant.contracts import Proposal
from reply_assistant.evals import example_suite
from reply_assistant.tests.test_reply_assistant import Model


def test_workspace_case_consumes_actual_selected_revision_and_keeps_requirements(tmp_path, monkeypatch):
    outputs = ["如果测试通过，我们争取周五给到，不保证具体时间。",
               "如果测试通过，我们争取周五给到，不保证具体时间。请确认方便配合测试的时间窗口。",
               "测试通过后争取周五给到，不保证具体时间。请确认配合测试的时间窗口。"]

    class FakeGateway:
        def __init__(self, settings, limit):
            self.calls, self.limit = 0, limit
            self.delegate = Model([Proposal(status="draft", text=text, reply_to=["q1"]) for text in outputs])

        async def turn(self, messages, tools):
            self.calls += 1
            assert self.calls <= self.limit
            return await self.delegate.turn(messages, tools)

        async def complete(self, stage, payload):
            self.calls += 1
            assert self.calls <= self.limit
            return await self.delegate.complete(stage, payload)

    monkeypatch.setattr(example_suite, "CappedGateway", FakeGateway)
    monkeypatch.setattr(Settings, "from_env", lambda: Settings(api_key="synthetic-fixture-only"))
    report_path = tmp_path / "new-report.json"
    args = SimpleNamespace(output=str(report_path), credential_file=None,
        case=["workspace-recovery"], max_calls=24, recorded_search=False)
    asyncio.run(example_suite.main(args))
    report = json.loads(report_path.read_text(encoding="utf-8"))
    rows = report["cases"][0]["steps"]
    assert report["model_calls"] == 6 and all(row["contract_pass"] for row in rows)
    assert rows[1]["request"]["draft"] == outputs[0]
    assert rows[2]["request"]["draft"] == outputs[0] != outputs[1]
    assert rows[2]["request"]["base_run_id"] == rows[0]["result"]["run_id"]
    assert rows[2]["request"]["requirements"] == rows[1]["request"]["requirements"]
    assert rows[2]["restored_workspace"]["version_revisions"] == [1, 2, 3]
    assert all(row["preflight"] == {"allowed": True, "text_matches": True} for row in rows)
    original_bytes = report_path.read_bytes()
    with pytest.raises(SystemExit, match="immutable"):
        asyncio.run(example_suite.main(args))
    assert report_path.read_bytes() == original_bytes
