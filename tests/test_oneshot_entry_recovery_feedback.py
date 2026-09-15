"""Offline transport-boundary tests: recovery gets diagnostics, not invented facts."""
import asyncio
from copy import deepcopy
import json

import pytest

from gmagent.intent_v65.contracts import UnifiedIntentBatchV65
from gmagent.oneshot_entry import provider, recovery as regular_recovery
from gmagent.oneshot_entry.wire import EntryResult
from gmagent.openai_compatible_chat import StructuredOutputError
from test_oneshot_entry_wire import native, payload, regular


@pytest.fixture(autouse=True)
def wire_version(monkeypatch):
    monkeypatch.setenv("GM_AGENT_SEMANTIC_WIRE_VERSION", "6.9")


def failure(message="first schema error: message_acts.0.semantic_kind", category="schema"):
    return StructuredOutputError(message, category=category, output_text="invalid response",
                                 response_meta={"attempt_count": 1})


def install_transport(monkeypatch, responses):
    """Keep strict regular invoke, frozen wire projection and actual parsers."""
    physical, recovery = [], []
    actual_invoke = regular_recovery.invoke_regular_recovery

    async def run_skill(p, **kwargs):
        physical.append((deepcopy(p), kwargs))
        value = responses[len(physical) - 1]
        if isinstance(value, Exception):
            raise value
        if isinstance(value, str):
            value = kwargs["parse_output"](value)
        return value, {"attempt_count": 1, "used_mock": False, "model": "offline"}

    async def invoke(p, **kwargs):
        recovery.append((deepcopy(p), deepcopy(kwargs)))
        return await actual_invoke(p, **kwargs)

    monkeypatch.setattr(provider, "run_structured_skill", run_skill)
    monkeypatch.setattr(regular_recovery, "run_structured_skill", run_skill)
    monkeypatch.setattr(provider, "invoke_regular_recovery", invoke)
    return physical, recovery


def run(p):
    return asyncio.run(provider.run_entry_planner(p, force_mock=False, model="offline"))


def test_initial_schema_error_reaches_frozen_transport_with_raw_messages(monkeypatch):
    physical, recovery = install_transport(monkeypatch, [
        failure(), json.dumps({"message_results": [regular()]}),
    ])
    p = payload()
    p["messages"][0]["current_message"]["text"] = "原始内容，不能使用失败提案代替"
    before = deepcopy(p)
    batch, meta = run(p)
    assert len(physical) == 2 and len(recovery) == 1
    assert p == before
    retry_payload, kwargs = recovery[0]
    assert retry_payload["messages"] == before["messages"]
    assert {k: v for k, v in retry_payload.items() if k != "structured_retry_feedback"} == before
    feedback = retry_payload["structured_retry_feedback"]
    assert feedback["message_id"] == "m0"
    assert feedback["validation_error"] == str(failure())
    assert feedback["recovery_attempt"] == 1
    assert physical[1][0]["structured_retry_feedback"] == feedback
    assert "structured_retry_feedback" not in physical[0][0]
    assert kwargs["retry_limit"] == physical[0][1]["retry_limit"] == physical[1][1]["retry_limit"] == 0
    assert [item.message_id for item in batch.message_results] == ["m0"]
    assert batch.message_results[0].task_deltas == ()
    assert meta["oneshot_requests"] == {}
    assert meta["serial_fallback_count"] == 1 and meta["provider_call_count"] == 2


@pytest.mark.parametrize("mode", ["returned_invalid", "raised_schema_error"])
def test_failed_recovery_preserves_specific_diagnostic_without_a_second_retry(monkeypatch, mode):
    diagnostic = {"message_id": "m0", "category": "semantic_schema",
                  "error": "specific field_ops.0.operation mismatch", "invalid_observation": {"bad": "raw"}}
    response = UnifiedIntentBatchV65(message_results=[], invalid_message_results=[diagnostic])
    if mode == "raised_schema_error":
        response = failure(diagnostic["error"], "schema_retry_failed")
    physical, recovery = install_transport(monkeypatch, [failure(), response])
    batch, meta = run(payload())
    assert len(physical) == 2 and len(recovery) == 1
    assert batch.message_results == [] and meta["oneshot_requests"] == {}
    unresolved = batch.invalid_message_results[0]
    assert unresolved["message_id"] == "m0"
    assert unresolved["error"] == diagnostic["error"]
    if mode == "returned_invalid":
        assert {key: unresolved[key] for key in diagnostic} == diagnostic
    assert unresolved["recovery_status"] == "narrow_entry_recovery_failed"
    assert meta["unresolved_message_observations"] == batch.invalid_message_results
    assert meta["unresolved_message_count"] == 1
    assert meta["serial_fallback_count"] == 1 and meta["provider_call_count"] == 2


def test_valid_mixed_batch_has_one_call_and_no_recovery_feedback(monkeypatch):
    physical, recovery = install_transport(monkeypatch, [
        json.dumps({"message_results": [native(), regular(1)]}),
    ])
    p = payload(2)
    before = deepcopy(p)
    batch, meta = run(p)
    assert len(physical) == 1 and recovery == []
    assert "structured_retry_feedback" not in physical[0][0]
    assert [item.message_id for item in batch.message_results] == ["m1"]
    assert meta["oneshot_requests"] == {"m0": native()["new_one_shot"]}
    assert meta["serial_fallback_count"] == 0
    assert meta["initial_invalid_message_observations"] == []
    assert p == before


def test_partial_batch_retries_only_invalid_message_and_preserves_valid_request(monkeypatch):
    diagnostic = {"message_id": "m1", "category": "semantic_schema", "error": "missing intent_key"}
    initial = EntryResult(UnifiedIntentBatchV65(
        message_results=[], invalid_message_results=[diagnostic],
    ), {"m0": native()["new_one_shot"]})
    physical, recovery = install_transport(monkeypatch, [
        initial, json.dumps({"message_results": [regular()]}),
    ])
    p = payload(2)
    before = deepcopy(p)
    batch, meta = run(p)
    assert len(physical) == 2 and len(recovery) == 1
    assert recovery[0][0]["messages"] == [before["messages"][1]]
    assert recovery[0][0]["structured_retry_feedback"]["validation_error"] == diagnostic["error"]
    assert recovery[0][0]["structured_retry_feedback"]["message_id"] == "m1"
    assert meta["oneshot_requests"] == initial.requests
    assert [item.message_id for item in batch.message_results] == ["m1"]
    assert meta["recovered_message_count"] == 1
    assert p == before


def test_invalid_native_request_never_becomes_fabricated_observation(monkeypatch):
    rejected = native()
    rejected["new_one_shot"]["capability_ids"] = ["not-a-directory-capability"]
    physical, recovery = install_transport(monkeypatch, [
        json.dumps({"message_results": [rejected]}),
        json.dumps({"message_results": [regular()]}),
    ])
    batch, meta = run(payload())
    assert len(physical) == 2 and len(recovery) == 1
    assert meta["oneshot_requests"] == {}
    assert batch.message_results[0].task_deltas == ()
    assert batch.message_results[0].message_acts == ()
    assert meta["initial_invalid_message_observations"][0]["error"]
    assert meta["recovered_message_count"] == 1


@pytest.mark.parametrize("null_reference", [False, True])
def test_strict_recovery_rejects_null_context_link_without_deleting_it(monkeypatch, null_reference):
    item = regular()
    if null_reference:
        item["context_links"] = [{"link_type": "candidate", "link_id": None,
                                  "relation": "references"}]
    raw = json.dumps({"message_results": [item]})
    physical, recovery = install_transport(monkeypatch, [failure(), raw])
    batch, meta = run(payload())
    assert len(physical) == 2 and len(recovery) == 1
    assert item["context_links"] == ([] if not null_reference else [
        {"link_type": "candidate", "link_id": None, "relation": "references"},
    ])
    from gmagent.oneshot_entry.prompt import REFERENCE_CONTRACT
    assert all(call[1]["instructions"].endswith(REFERENCE_CONTRACT) for call in physical)
    if null_reference:
        assert batch.message_results == []
        assert meta["unresolved_message_count"] == 1
        assert batch.invalid_message_results[0]["error"]
    else:
        assert len(batch.message_results) == 1
        assert batch.message_results[0].context_links == ()
        assert meta["unresolved_message_count"] == 0
