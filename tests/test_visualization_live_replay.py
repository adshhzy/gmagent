import json
from pathlib import Path
import httpx
import pytest
from gmagent.visualization.evaluation.live_replay import ReplayTransport, ReplayBudgetExceeded, evaluate_frame, replay_case


@pytest.mark.asyncio
async def test_request_guard_counts_physical_attempts_and_blocks_before_send():
    guard = ReplayTransport(max_calls=1)
    sent = []
    async def send(client, request, **kwargs):
        sent.append(request.url)
        return httpx.Response(200)
    guard.send = send
    request = httpx.Request("POST", "https://example.invalid", json={"synthetic": True})
    await guard.guarded_send(None, request)
    with pytest.raises(ReplayBudgetExceeded):
        await guard.guarded_send(None, request)
    assert len(sent) == 1 and guard.calls == 1


@pytest.mark.asyncio
async def test_capture_has_raw_parse_and_usage_but_no_credentials():
    guard = ReplayTransport(max_output_tokens=2048)
    async def provider(payload, **kwargs):
        assert kwargs["max_output_tokens"] == 2048
        return kwargs["parse_output"]('{"a":1}'), {"usage": {"total_tokens": 8}, "api_key": "do-not-store"}
    guard.call_provider = provider
    await guard.capture({"messages": []}, output_name="observation", parse_output=json.loads, api_key="private")
    trace = json.dumps(guard.traces)
    assert 'a\\"' in trace
    assert "total_tokens" in trace
    assert "do-not-store" not in trace and "private" not in trace


def test_field_display_uses_text_and_lifecycle_is_separate_from_value():
    check = {"turn": 1, "task": "t", "field": "summary", "containsAny": ["9000"], "operation": "correct"}
    fact = {"value": "9000 元", "status": "active"}
    frame = {"message": {"id": "m"}, "snapshot": {"tasks": [{"id": "t", "business_state": {"summary": fact}}]},
             "observation": {"task_deltas": [{"link_id": "t", "business_state": {"summary": fact, "changes": []}}]},
             "graph": {"nodes": [{"data": {"recordRefs": [{"id": "t", "type": "task"}], "businessState": {
                 "factLifecycle": {"summary": {"text": "9000 元", "lifecycleStatus": "active", "evidenceAvailable": True}}}}}]}}
    result = evaluate_frame(frame, [check])[0]
    assert all(result[layer] for layer in ("proposed", "accepted", "displayed"))
    assert result["operationProposed"] is False and result["operationAccepted"] is False


@pytest.mark.asyncio
async def test_sequential_runner_never_supplies_future_or_gold_and_stays_memory_only(monkeypatch):
    from gmagent.intent_application_service import GMAgentEngineV6
    seen = []
    async def ingest(self, message, **kwargs):
        assert kwargs == {"force_mock": False}
        seen.append(message)
        assert not self.store.agent_tasks
        assert "future-secret" not in json.dumps(self.snapshot())
        return {}
    monkeypatch.setattr(GMAgentEngineV6, "ingest_message", ingest)
    case = {"id": "c", "title": "synthetic", "tasks": [], "checks": [{"turn": 2, "task": "t", "field": "summary", "containsAny": ["gold-secret"]}],
            "messages": [{"author": "林晨", "text": "现在核对"}, {"author": "周宁", "text": "future-secret"}]}
    result = await replay_case(case, model="test-only", transport=ReplayTransport())
    assert len(result["frames"]) == 2
    assert "future-secret" not in json.dumps(seen[0])
    assert "gold-secret" not in json.dumps(seen)
    assert result["frames"][0]["execution"] == "memory_records_only_no_dispatcher_no_external_actions"


def test_corpus_explicitly_declares_synthetic_seeded_not_human_gold():
    corpus = json.loads((Path(__file__).resolve().parents[1] / "visualization_eval/replay_cases_v1.json").read_text(encoding="utf-8"))
    assert corpus["provenance"] == "synthetic"
    assert corpus["annotationStatus"] == "ai_draft_not_human_reviewed"
    assert len(corpus["cases"]) == 3
    assert sum(len(case["messages"]) for case in corpus["cases"]) == 12
