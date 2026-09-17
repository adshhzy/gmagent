"""GF-33 output ceiling: protocol-compatible, no implicit retries or live calls."""
import asyncio
import json
from dataclasses import replace

import pytest

from test_group_formation_participants import setup
from test_participant_name_contracts import seed


@pytest.mark.parametrize("protocol", ["legacy", "typed", "typed_repair"])
@pytest.mark.parametrize("override,expected", [
    (None, 1024), ("256", 256), ("512", 512), ("1024", 1024),
    ("4096", 1024), ("1", 128), ("invalid", 1024),
])
def test_actual_parser_budget_and_explicit_host_override(setup, monkeypatch, protocol, override, expected):
    service, context, groups = setup
    prior = seed(service, context)
    monkeypatch.setenv("GM_PARTICIPANT_OPERATION_PROTOCOL", protocol)
    if override is None:
        monkeypatch.delenv("GM_PARTICIPANT_OPERATION_MAX_OUTPUT_TOKENS", raising=False)
    else:
        monkeypatch.setenv("GM_PARTICIPANT_OPERATION_MAX_OUTPUT_TOKENS", override)
    calls = []

    async def provider(payload, **kwargs):
        calls.append(kwargs)
        proposal = {"route": "related", "draft": 1, "ask": None}
        if protocol == "legacy":
            proposal["ops"] = [{"op": "set", "target": "name", "mode": None,
                "value": "项目评审群", "evidence": "名字就用项目评审群"}]
        else:
            proposal["actions"] = [{"kind": "name", "value": "项目评审群",
                "evidence": "名字就用项目评审群"}]
        return kwargs["parse_output"](json.dumps(proposal, ensure_ascii=False)), {
            "usage": {"input_tokens": 100, "output_tokens": 48}}

    monkeypatch.setattr("gmagent.group_formation.participants.run_structured_skill", provider)
    edit, mode = asyncio.run(service.interpret(
        replace(context, text="名字就用项目评审群"), prior, route_candidates=[prior]))
    assert edit.display_name == "项目评审群"
    assert len(calls) == 1
    assert calls[0]["max_output_tokens"] == expected
    assert calls[0]["retry_limit"] == 0
    assert edit.semantic_metrics["maxOutputTokens"] == expected
    assert edit.semantic_metrics["outputTokens"] == 48
    assert service.repository.load(context) == prior and not groups
