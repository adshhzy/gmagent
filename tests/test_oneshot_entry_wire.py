import json
from copy import deepcopy

import pytest

from gmagent.oneshot_entry.wire import EntryWire
from gmagent.oneshot_entry.provider import run_entry_planner
from gmagent.oneshot_entry.prompt import REFERENCE_CONTRACT
from gmagent.openai_compatible_chat import StructuredOutputError


@pytest.fixture(autouse=True)
def wire_version(monkeypatch):
    monkeypatch.setenv("GM_AGENT_SEMANTIC_WIRE_VERSION", "6.9")


def payload(count=1):
    return {"messages": [{"message_id": f"m{i}", "current_message": {"id": f"m{i}"}}
                         for i in range(count)],
            "group_directory": [{"id": "writer", "name": "文案助手", "actor_type": "agent",
                                 "capability_ids": ["writing"]}],
            "work_items": [], "active_work_index": [], "formation_history": [], "recent_messages": []}


def regular(index=0):
    return {"message_index": index, "message_acts": [], "task_deltas": [], "context_links": []}


def native(index=0):
    return {"message_index": index, "new_one_shot": {"instruction": "写一首四行诗。",
            "agent_ref": "writer", "capability_ids": ["writing"], "evidence_message_ids": [f"m{index}"]}}


def test_original_schema_payload_and_prompt_embedded_unchanged():
    p = payload()
    before = deepcopy(p)
    wire = EntryWire(p)
    assert wire.schema["properties"]["message_results"]["items"]["anyOf"][0] == (
        wire.legacy.schema["properties"]["message_results"]["items"])
    assert wire.legacy.instructions in wire.instructions
    assert wire.instructions.endswith(REFERENCE_CONTRACT)
    assert p == before
    raw = json.dumps({"message_results": [regular()]})
    assert wire.parse(raw).batch == wire.legacy.parse(raw)


def test_native_is_not_fabricated_semantic_observation():
    result = EntryWire(payload()).parse(json.dumps({"message_results": [native()]}))
    assert result.batch.message_results == []
    assert result.requests == {"m0": native()["new_one_shot"]}


def test_mixed_batch_preserves_real_legacy_fields():
    wire = EntryWire(payload(2))
    result = wire.parse(json.dumps({"message_results": [native(), regular(1)]}))
    assert [v.message_id for v in result.batch.message_results] == ["m1"]
    assert set(result.requests) == {"m0"}


@pytest.mark.parametrize("change", ["both", "duplicate", "missing", "future", "unknown_agent", "wrong_cap", "extra_action"])
def test_invalid_request_cannot_partially_commit(change):
    wire = EntryWire(payload(2))
    items = [native(), regular(1)]
    if change == "both":
        items[0].update(regular())
    elif change == "duplicate":
        items[1] = native()
    elif change == "missing":
        items.pop()
    elif change == "future":
        items[0]["new_one_shot"]["evidence_message_ids"].append("m1")
    elif change == "unknown_agent":
        items[0]["new_one_shot"]["agent_ref"] = "invented"
    elif change == "wrong_cap":
        items[0]["new_one_shot"]["capability_ids"] = ["payment"]
    else:
        items[0]["new_one_shot"]["action"] = "revise_work"
    with pytest.raises(StructuredOutputError):
        wire.parse(json.dumps({"message_results": items}))


def test_no_agent_disables_only_new_contract():
    p = payload()
    p["group_directory"] = []
    wire = EntryWire(p)
    assert wire.schema == wire.legacy.schema


def test_duplicate_source_ids_rejected_before_inference():
    p = payload(2)
    p["messages"][1]["message_id"] = "m0"
    with pytest.raises(ValueError, match="unique_message_ids"):
        EntryWire(p)


@pytest.mark.asyncio
async def test_invalid_entry_reunderstands_raw_input_once(monkeypatch):
    from gmagent.oneshot_entry import provider
    from gmagent.intent_v65.contracts import UnifiedIntentBatchV65
    seen = []

    async def fail(p, **kwargs):
        raise StructuredOutputError("test", category="schema", output_text="bad", response_meta={})

    async def recover(p, **kwargs):
        seen.append((p, kwargs))
        return UnifiedIntentBatchV65(message_results=[]), {"attempt_count": 1, "usedMock": False}

    monkeypatch.setattr(provider, "run_structured_skill", fail)
    monkeypatch.setattr(provider, "invoke_regular_recovery", recover)
    p = payload()
    batch, meta = await run_entry_planner(p, force_mock=False, model="test")
    assert batch.message_results == []
    assert len(seen) == 1
    # N1.2.1 passes the diagnostic to the LLM, not an edited conversation.
    assert {k: v for k, v in seen[0][0].items() if k != "structured_retry_feedback"} == p
    assert seen[0][0]["structured_retry_feedback"]["validation_error"] == "test"
    assert seen[0][1]["retry_limit"] == 0
    assert meta["unresolved_message_count"] == 1
    assert meta["provider_call_count"] == 2
