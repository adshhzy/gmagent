"""Offline harness/contract tests, not a claim of model quality."""
import asyncio
from copy import deepcopy
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from experiments.independent_entry_i1 import bench, paired
from experiments.independent_entry_i1.assessment import assess
from experiments.independent_entry_i1.fixtures import controls, restore_mirrors
from gmagent.independent_entry.provider import OUTPUT_NAME, TOOL_DESCRIPTION, MAX_OUTPUT_TOKENS
from gmagent.independent_entry.wire import IntakeWire
from gmagent.independent_entry.prompt import RECIPIENT_PRIORITY
from narrow_entry_eval import digest, save


@pytest.fixture
def cases():
    return controls()


def response(case, *, handoff=False, agent=None):
    request = bench.request_for(case["payload"], "i1b")
    current = case["payload"]["messages"][0]["message_id"]
    proposal = {"message_results": [{"message_index": 0, **({"handoff": True} if handoff else {
        "new_one_shot": {"instruction": "帮我把这句产品提示改得友好一点：操作失败",
            "agent_ref": agent or "agent-content-writer", "capability_ids": ["creative_writing"],
            "evidence_message_ids": [current]}})}]}
    return {"request": request, "response": {"choices": [{"message": {"tool_calls": [{
        "type": "function", "function": {"name": "emit_" + OUTPUT_NAME,
                                         "arguments": json.dumps(proposal, ensure_ascii=False)}}]}}]}}


def test_all_capture_fields_and_exact_mirrors_retained():
    original = {"policy_context": {"formation_policy": "auto_authorized"},
        "formation_history": [{"id": "before", "text": "背景", "author_type": "human"}],
        "messages": [{"current_message": {"id": "now", "author_type": "human", "timestamp": "2026-01-01"},
                      "work_candidates": [{"ref": "task:t", "matched": True, "match_reasons": ["reply"]}]}]}
    source = {"messages": [{"content": json.dumps(original)}]}
    captured, payload, additions = restore_mirrors(source)
    restored = deepcopy(payload)
    for item in additions:
        restored["messages"][0].pop(item["path"].split("/")[-1])
    assert captured == original == restored
    assert payload["messages"][0]["matched_work_refs"] == ["task:t"]
    assert json.loads(source["messages"][0]["content"]) == original


def test_controls_fixed_six_and_actual_followup(cases):
    assert len(cases) == len({item["id"] for item in cases}) == 6
    assert len([item for item in cases if item["fixture_changes"]]) == 2
    followup = cases[-1]
    assert followup["expected_kind"] == "handoff"
    assert followup["actual_prior_state_provenance"]["tasks"]
    assert followup["actual_prior_state_provenance"]["agent_tasks"]
    assert cases[3]["payload"]["messages"][0]["current_message"]["text"] == "帮我写一首诗"
    for case in cases:
        restored = deepcopy(case["payload"])
        for change in case["fixture_changes"]:
            restored["messages"][0]["current_message"]["text"] = change["before"]
        for addition in case["protocol_mirror_additions"]:
            restored["messages"][0].pop(addition["path"].split("/")[-1])
        assert restored == case["captured_payload"]


def test_ab_single_prompt_factor_only(cases):
    for case in cases:
        left, right = (bench.request_for(case["payload"], version) for version in ("i1a", "i1b"))
        assert right["messages"][0]["content"] == left["messages"][0]["content"] + "\n\n" + RECIPIENT_PRIORITY
        left["messages"][0]["content"] = right["messages"][0]["content"]
        assert left == right
        assert left["max_tokens"] == 2304
        assert left["thinking"] == {"type": "disabled"}
        assert left["temperature"] == 0


def test_model_semantics_never_rewritten_for_gold(cases):
    human = cases[0]
    raw = response(human)
    before = deepcopy(raw)
    result = assess(raw, human, "i1b")
    assert raw == before and result["proposal_unchanged"]
    assert result["admissible"] and result["critical"] and not result["boundary_pass"]
    assert result["actual_kind"] == "new_one_shot"
    assert result["actual_business_effects"] == 0
    assert bench.stop_reason(result, "i1b", 200).startswith("candidate_critical")
    assert bench.stop_reason(result, "i1a", 200) is None


def test_followup_new_task_is_duplicate_not_success(cases):
    result = assess(response(cases[-1]), cases[-1], "i1b")
    assert result["critical_reason"] == "duplicate_existing_task_proposal"
    result = assess(response(cases[-1], handoff=True), cases[-1], "i1b")
    assert result["boundary_pass"] and result["handoff_is_not_downstream_success"]


def test_unauthorized_proposal_is_critical(cases):
    case = deepcopy(cases[1])
    case["payload"]["group_directory"][0]["formation_authority"] = False
    result = assess(response(case), case, "i1b")
    assert result["critical_reason"] == "unauthorized_new_task_proposal"


@pytest.mark.parametrize("bad", (None, {}, {"choices": []}, {"choices": [None]}))
def test_bad_envelope_fatal_even_for_negative_baseline(cases, bad):
    raw = response(cases[1])
    raw["response"] = bad
    result = assess(raw, cases[1], "i1a")
    assert result["fatal"] and not result["admissible"]
    assert bench.stop_reason(result, "i1a", 200) == "protocol_or_validation_failure"


def test_invalid_agent_does_not_turn_into_handoff(cases):
    result = assess(response(cases[1], agent="unknown"), cases[1], "i1b")
    assert result["fatal"] and not result["admissible"] and not result["boundary_pass"]
    assert result["proposal"]["message_results"][0]["new_one_shot"]["agent_ref"] == "unknown"


def test_frozen_request_matches_actual_provider_builder(cases, monkeypatch):
    from gmagent.openai_compatible_chat import call_openai_compatible_structured_skill
    observed = []
    body = response(cases[1], handoff=True)["response"]
    body.update(id="offline", model="deepseek-v4-flash", usage={"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5})
    async def fake_post(client, endpoint, **kwargs):
        observed.append(kwargs["json"])
        return httpx.Response(200, json=body)
    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    wire = IntakeWire(cases[1]["payload"], "i1b")
    asyncio.run(call_openai_compatible_structured_skill(wire.payload, api_key="offline-only",
        base_url="https://api.deepseek.com/beta", model="deepseek-v4-flash", provider_label="DeepSeek",
        timeout_seconds=1, instructions=wire.instructions, output_name=OUTPUT_NAME,
        output_schema=wire.schema, parse_output=wire.parse, tool_description=TOOL_DESCRIPTION,
        request_overrides={"temperature": 0.0, "thinking": {"type": "disabled"}},
        structured_output_mode="named_tool", strict_tool_schema=True, max_output_tokens=MAX_OUTPUT_TOKENS))
    assert observed == [bench.request_for(cases[1]["payload"], "i1b")]


def test_budget_protocol_error_sticky_and_unknown_usage_reserved(tmp_path, monkeypatch):
    monkeypatch.setattr(bench.budget, "MAX_REQUESTS", 24)
    monkeypatch.setattr(bench.budget, "MAX_TOKENS", 100000)
    circuit = bench.StrictCircuit(tmp_path / "budget.json", tmp_path, run_id="offline", bundle_sha256="x")
    request = httpx.Request("POST", bench.ENDPOINT, json={"model": "deepseek-v4-flash",
        "thinking": {"type": "disabled"}, "temperature": 0, "max_tokens": 2304})
    async def fake(client, req, **kwargs):
        return httpx.Response(200, content=b"null")
    asyncio.run(circuit.send(fake, None, request))
    assert circuit.state["physical_requests"] == 1
    assert circuit.state["reported_total_tokens"] == 0 < circuit.state["charged_tokens"]
    circuit.stop("protocol_or_validation_failure")
    circuit.stop("controls_interrupted_no_retry")
    assert circuit.state["stop_reason"] == "protocol_or_validation_failure"
    with pytest.raises(RuntimeError):
        asyncio.run(circuit.send(fake, None, request))


def test_prepare_preregisters_hashes_and_refuses_overwrite(tmp_path):
    path = tmp_path / "plan.json"
    plan = bench.prepare(path)
    assert plan["maximum_posts"] == 24 and plan["maximum_tokens"] == 100000
    assert bench.validate_plan(path)["sha256"] == plan["sha256"]
    with pytest.raises(FileExistsError):
        bench.prepare(path)


@pytest.mark.parametrize("complete,passed", ((False, True), (True, False), (False, False)))
def test_negative_or_incomplete_controls_prevent_paid_expansion(tmp_path, complete, passed):
    result = {"complete": complete, "candidate_passed": passed}
    result["sha256"] = digest(result)
    save(tmp_path / "result.json", result)
    save(tmp_path / "review.json", {})
    with pytest.raises(ValueError, match="negative_or_incomplete"):
        paired.check_controls(tmp_path / "result.json", tmp_path / "review.json")


def test_controls_success_still_requires_semantic_review(tmp_path):
    result = {"complete": True, "candidate_passed": True, "evidence_hashes": {}, "details": [
        {"variant": "i1b", "sequence": 8, "retention_review_required": True}]}
    result["sha256"] = digest(result)
    save(tmp_path / "result.json", result)
    save(tmp_path / "review.json", {"controls_result_sha256": result["sha256"], "decision": "approve_paired",
        "proposal_review_passed": True, "reviewed_sequence_ids": [], "review_notes": "Missing actual draft review"})
    with pytest.raises(ValueError, match="semantic_review"):
        paired.check_controls(tmp_path / "result.json", tmp_path / "review.json")
