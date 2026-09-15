"""Offline real-parser integration: compatibility is not execution or correctness."""

import asyncio
from copy import deepcopy
import hashlib
import json
from types import SimpleNamespace

import httpx
import pytest

import gmagent.structured_llm as structured_llm
from gmagent.oneshot_entry.provider import run_entry_planner
from gmagent.oneshot_entry.wire import EntryWire
from gmagent.openai_compatible_chat import StructuredOutputError
from gmagent.protocol_compat import CompatibilityJournal
from gmagent.protocol_compat.journal import invoke_with_compatibility
from test_oneshot_entry_wire import native, payload, regular


@pytest.fixture(autouse=True)
def isolated_protocol_environment(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Protocol compatibility integration must never access the network")

    async def async_forbidden(*args, **kwargs):
        forbidden()

    monkeypatch.setattr(httpx.Client, "send", forbidden)
    monkeypatch.setattr(httpx.AsyncClient, "send", async_forbidden)
    monkeypatch.setattr(structured_llm, "_api_key", lambda provider: "offline-placeholder")
    monkeypatch.setattr(structured_llm, "global_mock_requested", lambda: False)
    monkeypatch.setenv("GM_AGENT_SEMANTIC_WIRE_VERSION", "6.9")
    monkeypatch.delenv("GM_AGENT_PROTOCOL_COMPAT_ENABLED", raising=False)
    monkeypatch.setenv("GM_STRUCTURED_SKILL_RETRY_BACKOFF_SECONDS", "0")


def offline_outputs(monkeypatch, outputs):
    """Mock only physical inference; keep actual transport, parsers and recovery."""
    calls = []

    async def provider_call(p, **kwargs):
        calls.append({"payload": deepcopy(p), "instructions": kwargs["instructions"],
                      "schema": deepcopy(kwargs["output_schema"]), "output_name": kwargs["output_name"]})
        assert len(calls) <= len(outputs), "Unexpected extra model call"
        result = kwargs["parse_output"](outputs[len(calls) - 1])
        return result, {"usage": {"input_tokens": 3, "output_tokens": 2, "total_tokens": 5},
                        "response_id": f"offline-{len(calls)}", "usage_available": True}

    monkeypatch.setattr(structured_llm, "_call_provider", provider_call)
    return calls


def run_entry(p):
    return asyncio.run(run_entry_planner(p, force_mock=False, model="gpt-offline"))


def run_action(parser):
    return asyncio.run(invoke_with_compatibility(
        structured_llm.run_structured_skill, compat_kind="action", compat_delta_count=0,
        payload={"current_message": "unchanged"}, instructions="unchanged instructions",
        output_name="protocol_compat_offline", output_schema={"type": "object"},
        parse_output=parser, model="gpt-offline", retry_limit=0,
    ))


def test_real_transport_success_records_original_and_normalized_action_separately(monkeypatch):
    raw = '```json\n{"participation": {"disposition": "silent"}}\n```'
    calls = offline_outputs(monkeypatch, [raw])
    result, meta = run_action(json.loads)
    assert result == {"participation": {"disposition": "silent"},
                      "interaction": None, "execution": [], "work_readiness": []}
    assert len(calls) == meta["attempt_count"] == 1
    assert meta["retry_count"] == 0
    audit = meta["protocol_compatibility"]
    assert audit["contract"] == "PC-1" and audit["adapted_attempts"] == 1
    entry = audit["attempts"][0]
    assert entry["status"] == "accepted"
    assert entry["original_output"] == raw
    assert entry["original_sha256"] == hashlib.sha256(raw.encode()).hexdigest()
    assert json.loads(entry["normalized_output"]) == result
    assert {change["path"] for change in entry["changes"]} == {
        "$", "$.interaction", "$.execution", "$.work_readiness",
    }
    assert "execution" not in json.loads(raw.splitlines()[1])


def test_real_transport_terminal_failure_retains_failed_proposal_audit(monkeypatch):
    raw = json.dumps({"participation": {"disposition": "silent"},
                      "execution": [{"action": "start_agent_task", "target_agent_refs": ["writer"]}]})
    calls = offline_outputs(monkeypatch, [raw])
    received = []

    def refuse(text):
        received.append(json.loads(text))
        raise StructuredOutputError("silent cannot execute", category="action_coherence",
                                    output_text=text, response_meta={})

    with pytest.raises(StructuredOutputError) as error:
        run_action(refuse)
    assert len(calls) == len(received) == 1
    assert received[0]["execution"] == json.loads(raw)["execution"]
    assert "interaction" not in received[0]
    meta = error.value.planner_meta
    assert meta["attempt_count"] == 1 and meta["retry_count"] == 0
    entry = meta["protocol_compatibility"]["attempts"][0]
    assert entry["original_output"] == raw
    assert entry["status"] == "rejected" and entry["error"] == "silent cannot execute"
    assert json.loads(entry["normalized_output"])["execution"] == json.loads(raw)["execution"]


def test_journal_does_not_count_partially_invalid_batch_as_accepted():
    result = SimpleNamespace(invalid_message_results=[{"message_id": "m0", "error": "bad link"}])
    journal = CompatibilityJournal("observation")
    assert journal.parse('{"message_results": []}', lambda _: result) is result
    assert journal.attempts[0]["status"] == "partially_rejected"


@pytest.mark.parametrize("item", [regular(), native()])
def test_complete_regular_and_native_real_parser_results_are_unchanged(monkeypatch, item):
    p = payload()
    original_payload = deepcopy(p)
    wire = EntryWire(p)
    original_schema = deepcopy(wire.schema)
    raw = json.dumps({"message_results": [item]}, ensure_ascii=False)
    monkeypatch.setenv("GM_AGENT_PROTOCOL_COMPAT_ENABLED", "0")
    old = wire.parse(raw)
    monkeypatch.delenv("GM_AGENT_PROTOCOL_COMPAT_ENABLED")
    journal = CompatibilityJournal("observation")
    new = journal.parse(raw, wire.parse)
    assert new == old
    assert wire.schema == original_schema and p == original_payload
    assert journal.attempts[0]["original_output"] == raw
    assert journal.attempts[0]["changes"] == []
    if "new_one_shot" in item:
        assert new.requests == {"m0": item["new_one_shot"]}
        assert new.batch.message_results == []
    else:
        assert new.requests == {}
        assert new.batch == wire.legacy.parse(raw)


@pytest.mark.parametrize("item", [regular(), native()])
def test_wrapped_observer_output_recovers_in_one_real_parser_call(monkeypatch, item):
    raw = '```json\n' + json.dumps({"message_results": [item]}, ensure_ascii=False) + '\n```'
    calls = offline_outputs(monkeypatch, [raw])
    batch, meta = run_entry(payload())
    assert len(calls) == meta["provider_call_count"] == 1
    assert meta["serial_fallback_count"] == 0
    assert meta["unresolved_message_count"] == 0
    assert meta["protocol_compatibility"]["attempts"][0]["original_output"] == raw
    assert meta["protocol_compatibility"]["attempts"][0]["status"] == "accepted"
    if "new_one_shot" in item:
        assert batch.message_results == []
        assert meta["oneshot_requests"] == {"m0": item["new_one_shot"]}
    else:
        assert meta["oneshot_requests"] == {}
        assert [v.message_id for v in batch.message_results] == ["m0"]


@pytest.mark.parametrize("defect", ["missing_context_links", "null_candidate_reference"])
def test_observer_semantic_holes_remain_rejected_with_exact_audit(defect):
    item = regular()
    if defect == "missing_context_links":
        del item["context_links"]
    else:
        item["context_links"] = [{"link_type": "candidate", "link_id": None, "relation": "references"}]
    raw = json.dumps({"message_results": [item]})
    journal = CompatibilityJournal("observation")
    with pytest.raises(StructuredOutputError):
        journal.parse(raw, EntryWire(payload()).parse)
    assert journal.attempts[0]["status"] == "rejected"
    assert journal.attempts[0]["original_output"] == raw
    assert json.loads(journal.attempts[0]["normalized_output"]) == json.loads(raw)
    assert not journal.attempts[0]["changes"]


@pytest.mark.parametrize("wrapped", [False, True])
def test_recovery_gets_complete_untrusted_initial_proposal_without_applying_it(monkeypatch, wrapped):
    rejected = native()
    rejected["new_one_shot"]["capability_ids"] = ["not-a-directory-capability"]
    rejected["new_one_shot"]["instruction"] = "写四行诗；必须保留的要求和结构。"
    raw = json.dumps({"message_results": [rejected]}, ensure_ascii=False)
    if wrapped:
        raw = "```json\n" + raw + "\n```"
    recovered = json.dumps({"message_results": [regular()]})
    calls = offline_outputs(monkeypatch, [raw, recovered])
    p = payload()
    p["messages"][0]["current_message"]["text"] = "原始用户消息，不得替换成失败提案。"
    before = deepcopy(p)
    batch, meta = run_entry(p)
    assert len(calls) == meta["provider_call_count"] == 2
    assert meta["serial_fallback_count"] == 1 and meta["semantic_invocation_count"] == 2
    assert p == before
    assert "structured_retry_feedback" not in calls[0]["payload"]
    retry = calls[1]["payload"]
    assert {key: value for key, value in retry.items() if key != "structured_retry_feedback"} == calls[0]["payload"]
    assert retry["messages"][0]["current_message"] == before["messages"][0]["current_message"]
    feedback = retry["structured_retry_feedback"]
    assert feedback["rejected_observation"] == rejected
    context = feedback["protocol_repair_context"]
    assert context["original_output"] == raw
    assert context["sha256"] == hashlib.sha256(raw.encode()).hexdigest()
    assert context["status"] == "rejected_unexecuted_untrusted"
    assert context["source_message_indexes"] == [{"message_index": 0, "message_id": "m0"}]
    assert context["repair_message_id"] == feedback["message_id"] == "m0"
    assert feedback["validation_error"]
    assert meta["oneshot_requests"] == {}
    assert len(batch.message_results) == 1
    assert batch.message_results[0].task_deltas == ()
    assert batch.message_results[0].message_acts == ()
    attempts = meta["protocol_compatibility"]["attempts"]
    assert [attempt["status"] for attempt in attempts] == ["rejected", "accepted"]
    assert [attempt["original_output"] for attempt in attempts] == [raw, recovered]
    assert [attempt["call_index"] for attempt in attempts] == [0, 1]


def test_failed_recovery_cannot_turn_rejected_native_proposal_into_state(monkeypatch):
    item = native()
    item["new_one_shot"]["agent_ref"] = "invented-agent"
    raw = json.dumps({"message_results": [item]})
    retry_item = regular()
    del retry_item["context_links"]
    calls = offline_outputs(monkeypatch, [raw, json.dumps({"message_results": [retry_item]})])
    batch, meta = run_entry(payload())
    assert len(calls) == meta["provider_call_count"] == 2
    assert batch.message_results == [] and meta["oneshot_requests"] == {}
    assert meta["unresolved_message_count"] == 1
    assert batch.invalid_message_results[0]["recovery_status"] == "narrow_entry_recovery_failed"
    assert [entry["status"] for entry in meta["protocol_compatibility"]["attempts"]] == ["rejected", "rejected"]


def test_compatibility_off_returns_original_strict_entry_boundary(monkeypatch):
    wire = EntryWire(payload())
    schema = deepcopy(wire.schema)
    raw = "```json\n" + json.dumps({"message_results": [regular()]}) + "\n```"
    monkeypatch.setenv("GM_AGENT_PROTOCOL_COMPAT_ENABLED", "0")
    journal = CompatibilityJournal("observation")
    with pytest.raises(StructuredOutputError):
        journal.parse(raw, wire.parse)
    assert journal.attempts == [] and journal.attach({}) == {}
    assert wire.schema == schema


def test_compatibility_off_does_not_inject_defaults_or_audit(monkeypatch):
    monkeypatch.setenv("GM_AGENT_PROTOCOL_COMPAT_ENABLED", "0")
    raw = '{"participation": {"disposition": "silent"}}'
    calls = offline_outputs(monkeypatch, [raw])
    result, meta = run_action(json.loads)
    assert result == json.loads(raw)
    assert len(calls) == 1 and "protocol_compatibility" not in meta


def test_action_retry_keeps_exact_rejected_bytes_without_replacing_original_messages(monkeypatch):
    from gmagent.intent_v65.action_retry_context import with_action_retry_context
    from gmagent.intent_v65.action_wire_v69 import scoped_sparse_action_schema
    from gmagent.intent_v65.contracts import SemanticObservation

    observation = SemanticObservation(message_id="m0")
    p = {"semantic_observation": observation.model_dump(mode="json"),
         "current_message": {"id": "m0", "text": "原始要求与权限边界不可替换。"}}
    before = deepcopy(p)
    schema = scoped_sparse_action_schema(observation, p)
    original_schema = deepcopy(schema)
    invalid = {"participation": {"disposition": "silent"}, "work_readiness": [],
               "execution": [{"action": "start_agent_task", "target_agent_refs": ["writer"],
                              "instruction": "保留整段执行要求，而不是只保留错误节选。"}]}
    rejected_raw = "```json\n" + json.dumps(invalid, ensure_ascii=False) + "\n```"
    repaired = {"participation": {"disposition": "silent"}, "work_readiness": [],
                "interaction": None, "execution": []}
    outputs = [rejected_raw, json.dumps(repaired)]
    calls = offline_outputs(monkeypatch, outputs)
    seen = []

    def parser(raw):
        value = json.loads(raw)
        seen.append(value)
        if value["execution"]:
            raise StructuredOutputError("silent cannot execute", category="action_coherence",
                                        output_text=raw, response_meta={})
        return value

    result, meta = asyncio.run(invoke_with_compatibility(
        structured_llm.run_structured_skill, compat_kind="action", compat_delta_count=0,
        payload=p, instructions="unchanged action instructions", output_name="action_retry_offline",
        output_schema=schema, parse_output=parser, model="gpt-offline", retry_limit=1,
        retry_payload_builder=lambda base, error, attempt: with_action_retry_context(
            base, error, attempt, output_schema=schema),
    ))
    assert result == repaired and seen == [invalid, repaired]
    assert len(calls) == meta["attempt_count"] == 2 and meta["retry_count"] == 1
    assert p == before and schema == original_schema
    assert calls[0]["payload"] == before
    retry = calls[1]["payload"]
    assert retry["current_message"] == before["current_message"]
    assert retry["semantic_observation"] == before["semantic_observation"]
    assert "action_repair_context" in retry
    feedback = retry["structured_retry_feedback"]
    assert feedback["attempt"] == 2 and feedback["validation_error"] == "silent cannot execute"
    assert feedback["protocol_repair_context"]["original_output"] == rejected_raw
    assert feedback["protocol_repair_context"]["sha256"] == hashlib.sha256(rejected_raw.encode()).hexdigest()
    assert feedback["protocol_repair_context"]["status"] == "rejected_unexecuted_untrusted"
    assert feedback["protocol_repair_context"]["repair_message_id"] == "m0"
    assert calls[0]["schema"] == calls[1]["schema"] == original_schema
    assert calls[0]["instructions"] == calls[1]["instructions"] == "unchanged action instructions"
    entries = meta["protocol_compatibility"]["attempts"]
    assert [entry["original_output"] for entry in entries] == outputs
    assert [entry["status"] for entry in entries] == ["rejected", "accepted"]


@pytest.mark.parametrize("raw", [
    '{"participation": {"disposition": "silent", "disposition": "act_now"}}',
    '{"execution": [], "execution": [{"action": "start_agent_task"}]}',
])
def test_duplicate_key_failure_reaches_structured_transport_and_audit(monkeypatch, raw):
    calls = offline_outputs(monkeypatch, [raw])

    def must_not_parse(_):
        raise AssertionError("Ambiguous JSON must be refused before the business parser")

    with pytest.raises(StructuredOutputError) as error:
        run_action(must_not_parse)
    assert error.value.category == "protocol_or_schema_invalid"
    assert error.value.output_text == error.value.protocol_original_output == raw
    assert len(calls) == error.value.planner_meta["attempt_count"] == 1
    entries = error.value.planner_meta["protocol_compatibility"]["attempts"]
    assert len(entries) == 1 and entries[0]["status"] == "rejected"
    assert entries[0]["original_output"] == raw
    assert entries[0]["error"].startswith("protocol_duplicate_json_key:")
    assert "normalized_output" not in entries[0]
