"""I1 wire/provider invariants, not a language-understanding accuracy measure."""
import asyncio
from copy import deepcopy
import json

import pytest

from gmagent.independent_entry import selected_version
from gmagent.independent_entry.prompt import NARROW_INSTRUCTIONS, RECIPIENT_PRIORITY
from gmagent.independent_entry.provider import run_intake
from gmagent.independent_entry.wire import IntakeWire
from gmagent.openai_compatible_chat import StructuredOutputError


def fixture():
    payload = {
        "skill": "original", "contract_version": "6.5",
        "policy_context": {"formation_policy": "auto_authorized"},
        "group_directory": [
            {"id": "u", "name": "小林", "actor_type": "human", "formation_authority": True},
            {"id": "h", "name": "小王", "actor_type": "human", "formation_authority": False},
            {"id": "a", "name": "文案助手", "actor_type": "agent", "capability_ids": ["write"]},
            {"id": "b", "name": "翻译助手", "actor_type": "agent", "capability_ids": ["translate"]},
        ],
        "messages": [{"message_id": "m1", "sequence": 17, "work_candidates": ["task:x"],
                      "current_message": {"id": "m1", "author_id": "u", "author_type": "human",
                                          "timestamp": "2026-09-16T10:00:00+08:00", "text": "帮我写首诗"}}],
        "recent_messages": [{"id": "prior", "text": "想要短诗"}],
        "formation_history": [{"id": "origin", "text": "读书活动"}],
        "active_work_index": [{"id": "x"}], "work_items": [{"id": "x", "revision": 2}],
        "external_facts": {"timezone": "Asia/Shanghai"},
    }
    request = {"instruction": "为读书活动写一首短诗。", "agent_ref": "a",
               "capability_ids": ["write"], "evidence_message_ids": ["m1", "prior", "origin"]}
    return payload, {"message_results": [{"message_index": 0, "new_one_shot": request}]}


def parse(wire, value):
    return wire.parse(json.dumps(value, ensure_ascii=False))


def test_default_off_and_opt_in_does_not_turn_on_n1(monkeypatch):
    monkeypatch.delenv("GM_AGENT_INDEPENDENT_ENTRY_VERSION", raising=False)
    monkeypatch.setenv("GM_AGENT_ONESHOT_ENTRY_VERSION", "n1")
    assert selected_version() == "off"
    with pytest.raises(ValueError, match="mutually_exclusive"):
        selected_version("i1a")
    monkeypatch.setenv("GM_AGENT_ONESHOT_ENTRY_VERSION", "legacy")
    monkeypatch.setenv("GM_AGENT_INDEPENDENT_ENTRY_VERSION", "i1b")
    assert selected_version() == "i1b"
    with pytest.raises(ValueError, match="unknown_version"):
        selected_version("fallback")


def test_ab_only_prompt_paragraph_diff_and_deepcopy_full_payload():
    payload, raw = fixture()
    before = deepcopy(payload)
    a, b = IntakeWire(payload, "i1a"), IntakeWire(payload, "i1b")
    assert a.schema == b.schema
    assert a.payload == b.payload == before
    assert a.instructions == NARROW_INSTRUCTIONS
    assert b.instructions == a.instructions + "\n\n" + RECIPIENT_PRIORITY
    payload["messages"][0]["work_candidates"].clear()
    assert a.payload == b.payload == before
    result = parse(a, raw)
    assert result.requests == {"m1": raw["message_results"][0]["new_one_shot"]}
    assert result.handoff_ids == []


def test_handoff_contains_no_reinterpreted_decision():
    payload, _ = fixture()
    result = parse(IntakeWire(payload), {"message_results": [{"message_index": 0, "handoff": True}]})
    assert result.requests == {} and result.handoff_ids == ["m1"]


@pytest.mark.parametrize("change", [
    {"instruction": " "}, {"instruction": "字" * 6001}, {"agent_ref": "h"},
    {"capability_ids": ["translate"]}, {"capability_ids": ["write", "write"]},
    {"evidence_message_ids": []}, {"evidence_message_ids": ["prior"]},
    {"evidence_message_ids": ["m1", "invented"]}, {"evidence_message_ids": ["m1", "m1"]},
    {"action": "direct_answer"},
])
def test_invalid_fields_do_not_get_repaired_or_handed_off(change):
    payload, raw = fixture()
    raw["message_results"][0]["new_one_shot"].update(change)
    wire = IntakeWire(payload)
    with pytest.raises(StructuredOutputError):
        parse(wire, raw)
    assert wire.last_proposal == raw


@pytest.mark.parametrize("item", [
    {"message_index": 0}, {"message_index": 0, "handoff": False},
    {"message_index": True, "handoff": True}, {"message_index": 0.0, "handoff": True},
    {"message_index": 0, "handoff": True, "new_one_shot": {}},
    {"message_index": 0, "handoff": True, "reason": "cancel"},
])
def test_only_two_complete_disjoint_variants(item):
    payload, _ = fixture()
    with pytest.raises(StructuredOutputError):
        parse(IntakeWire(payload), {"message_results": [item]})


def test_batch_rejected_atomically_for_invalid_later_item():
    payload, raw = fixture()
    payload["messages"].append({"message_id": "m2", "current_message": {"id": "m2"}})
    raw["message_results"].append({"message_index": 1, "new_one_shot": {
        "instruction": "改短点", "agent_ref": "a", "capability_ids": ["invented"],
        "evidence_message_ids": ["m2"],
    }})
    with pytest.raises(StructuredOutputError):
        parse(IntakeWire(payload), raw)


@pytest.mark.parametrize("kind", ["future_batch", "future_in_history", "future_timestamp"])
def test_future_evidence_is_rejected_even_if_exposed_elsewhere(kind):
    payload, raw = fixture()
    if kind != "future_timestamp":
        payload["messages"].append({"message_id": "m2", "current_message": {"id": "m2"}})
        raw["message_results"].append({"message_index": 1, "handoff": True})
    if kind == "future_in_history":
        payload["recent_messages"].append({"id": "m2"})
    if kind == "future_timestamp":
        payload["formation_history"].append({"id": "m2", "timestamp": "2026-09-16T11:00:00+08:00"})
    raw["message_results"][0]["new_one_shot"]["evidence_message_ids"].append("m2")
    with pytest.raises(StructuredOutputError, match="invalid_evidence"):
        parse(IntakeWire(payload), raw)


@pytest.mark.parametrize("indexes", [[0, 0], [0], [1, 2]])
def test_all_batch_indexes_required_exactly_once(indexes):
    payload, _ = fixture()
    payload["messages"].append({"message_id": "m2", "current_message": {"id": "m2"}})
    with pytest.raises(StructuredOutputError):
        parse(IntakeWire(payload), {"message_results": [{"message_index": i, "handoff": True} for i in indexes]})


def test_no_agents_has_handoff_only_schema_not_invalid_empty_enum():
    payload, _ = fixture()
    payload["group_directory"] = payload["group_directory"][:2]
    wire = IntakeWire(payload)
    assert "enum\": []" not in json.dumps(wire.schema)
    assert parse(wire, {"message_results": [{"message_index": 0, "handoff": True}]}).handoff_ids == ["m1"]


def test_pc1_representation_only_preserves_decision(monkeypatch):
    monkeypatch.setenv("GM_AGENT_PROTOCOL_COMPAT_ENABLED", "1")
    payload, raw = fixture()
    encoded = deepcopy(raw)
    encoded["message_results"][0]["new_one_shot"] = json.dumps(encoded["message_results"][0]["new_one_shot"])
    assert parse(IntakeWire(payload), encoded) == parse(IntakeWire(payload), raw)
    del raw["message_results"][0]["new_one_shot"]["instruction"]
    with pytest.raises(StructuredOutputError):
        parse(IntakeWire(payload), raw)


def test_provider_one_call_preserves_full_payload_and_usage(monkeypatch):
    monkeypatch.setenv("GM_AGENT_ONESHOT_ENTRY_VERSION", "legacy")
    monkeypatch.setenv("GM_AGENT_PROTOCOL_COMPAT_ENABLED", "1")
    payload, raw = fixture()
    original = deepcopy(payload)
    calls = []

    async def call(sent, **kwargs):
        calls.append((deepcopy(sent), kwargs))
        assert sent == original
        assert kwargs["retry_limit"] == 0 and kwargs["retry_structured_output"] is False
        assert kwargs["max_output_tokens"] == 2304
        sent["messages"].clear()
        return kwargs["parse_output"](json.dumps(raw)), {"attempt_count": 1, "latency_ms": 100,
                                                       "usage": {"total_tokens": 77}, "used_mock": False}

    # Only the transport may serialize payload; it must not mutate its caller's copy.
    async def nonmutating_call(sent, **kwargs):
        return await call(deepcopy(sent), **kwargs)

    monkeypatch.setattr("gmagent.independent_entry.provider.run_structured_skill", nonmutating_call)
    result, meta = asyncio.run(run_intake(payload, force_mock=False, model="deepseek-v4-flash", version="i1a"))
    assert payload == original and len(calls) == 1
    assert result.requests and meta["provider_call_count"] == meta["independent_entry_call_count"] == 1
    assert meta["usage"]["total_tokens"] == 77 and meta["independent_entry_latency_ms"] == 100
    assert json.loads(meta["independent_entry"]["original_output"]) == raw
    assert meta["independent_entry_prompt_budget"] == {
        "instruction_chars": len(NARROW_INSTRUCTIONS),
        "payload_chars": len(json.dumps(original, ensure_ascii=False, separators=(",", ":"))),
        "max_output_tokens": 2304,
    }


def test_failed_provider_keeps_raw_usage_and_does_not_retry(monkeypatch):
    monkeypatch.setenv("GM_AGENT_ONESHOT_ENTRY_VERSION", "legacy")
    monkeypatch.setenv("GM_AGENT_PROTOCOL_COMPAT_ENABLED", "1")
    payload, raw = fixture()
    raw["message_results"][0]["new_one_shot"]["capability_ids"] = ["translate"]
    calls = []

    async def call(sent, **kwargs):
        calls.append(sent)
        try:
            kwargs["parse_output"](json.dumps(raw))
        except StructuredOutputError as exc:
            exc.response_meta = {"usage": {"total_tokens": 77}, "attempt_count": 1, "latency_ms": 99}
            raise

    monkeypatch.setattr("gmagent.independent_entry.provider.run_structured_skill", call)
    with pytest.raises(StructuredOutputError) as raised:
        asyncio.run(run_intake(payload, force_mock=False, model="deepseek-v4-flash", version="i1b"))
    assert len(calls) == 1
    meta = raised.value.planner_meta
    assert meta["usage"]["total_tokens"] == 77 and meta["provider_call_count"] == 1
    assert meta["independent_entry"]["status"] == "failed"
    assert meta["independent_entry"]["parsed_proposal"] == raw
    assert meta["protocol_compatibility"]["attempts"][-1]["status"] == "rejected"
    assert meta["independent_entry_prompt_budget"]["max_output_tokens"] == 2304
