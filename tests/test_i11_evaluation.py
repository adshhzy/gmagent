"""Offline evaluation plumbing checks. No provider quality or real IM claims."""
import asyncio
from copy import deepcopy
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from experiments.independent_entry_i11 import budget, control_plan, controls, plan, receipt, runner
from experiments.independent_entry_i11.common import BUNDLE, digest, read, save, sealed
from gmagent.evaluation_identity import EvaluationIdentityMap
from gmagent.evaluation_runtime import evaluation_fixture_identifiers


@pytest.fixture(autouse=True)
def forbid_real_transport(monkeypatch):
    async def forbidden(*args, **kwargs):
        raise AssertionError("offline_tests_must_not_call_provider")
    monkeypatch.setattr(httpx.AsyncClient, "send", forbidden)


@pytest.mark.parametrize("reason", sorted(budget.REVIEW_REASONS))
def test_classified_model_failure_continues_next_independent_case(tmp_path, reason):
    circuit = budget.DiagnosticCircuit(tmp_path / "budget.json", tmp_path, run_id="i11-new", bundle_sha256="frozen")
    circuit.stop(reason)
    assert circuit.state["stop_reason"] is None
    assert read(circuit.ledger)["review_events"][0]["reason"] == reason


@pytest.mark.parametrize("reason", ["http402", "physical_request_cap", "token_reservation_cap", "absolute_post_deadline", "ingest_exception_RuntimeError"])
def test_hard_stop_sticky_even_when_legacy_class_is_temporarily_factory(tmp_path, monkeypatch, reason):
    circuit = budget.DiagnosticCircuit(tmp_path / "budget.json", tmp_path, run_id="new", bundle_sha256="frozen")
    monkeypatch.setattr(budget.focus.legacy, "BudgetCircuit", lambda *args: None)
    circuit.stop(reason)
    circuit.stop("http_error_500")
    circuit.stop("ingest_exception_StructuredOutputError")
    assert circuit.state["stop_reason"] == reason


def test_no_old_budget_or_changed_cap_reuse(tmp_path, monkeypatch):
    circuit = budget.DiagnosticCircuit(tmp_path / "budget.json", tmp_path, run_id="old", bundle_sha256="frozen")
    circuit.stop("runtime_or_model_failure_requires_review")
    with pytest.raises(ValueError, match="no_old_ledger_reuse"):
        budget.DiagnosticCircuit(circuit.ledger, tmp_path, run_id="new", bundle_sha256="frozen")
    monkeypatch.setattr(budget.focus, "MAX_REQUESTS", 1)
    with pytest.raises(ValueError, match="no_old_ledger_reuse"):
        budget.DiagnosticCircuit(circuit.ledger, tmp_path, run_id="old", bundle_sha256="frozen")


def test_actual_post_cap_and_reported_usage_are_distinct_from_reservation(tmp_path, monkeypatch):
    monkeypatch.setattr(budget.focus, "MAX_REQUESTS", 1)
    monkeypatch.setattr(budget.focus, "MAX_TOKENS", 80000)
    circuit = budget.DiagnosticCircuit(tmp_path / "budget.json", tmp_path, run_id="new", bundle_sha256="frozen")
    request = httpx.Request("POST", "https://api.deepseek.com/beta/chat/completions",
        json={"model": "deepseek-v4-flash", "thinking": {"type": "disabled"}, "temperature": 0, "max_tokens": 2304})
    calls = []

    async def fake(client, req, **kwargs):
        calls.append(req)
        return httpx.Response(200, json={"usage": {"total_tokens": 12, "prompt_tokens": 8, "completion_tokens": 4}})

    asyncio.run(circuit.send(fake, None, request))
    assert circuit.state["physical_requests"] == 1
    assert circuit.state["reported_total_tokens"] == circuit.state["charged_tokens"] == 12
    with pytest.raises(RuntimeError, match="physical_request_cap"):
        asyncio.run(circuit.send(fake, None, request))
    assert len(calls) == 1


def test_controls_exact4_preserve_captured_fields_with_explicit_diffs():
    cases = control_plan.controls()
    assert len(cases) == 4
    source = next(item for item in read(control_plan.SOURCE_PLAN)["cases"] if item["id"] == "plain_poem")
    for case in cases:
        restored = deepcopy(case["payload"])
        for change in reversed(case["changes"]):
            target = restored
            parts = change["path"].strip("/").split("/")
            for part in parts[:-1]:
                target = target[int(part)] if isinstance(target, list) else target[part]
            if change["before_present"]:
                target[parts[-1]] = change["before"]
            else:
                target.pop(parts[-1])
        assert restored == source["payload"]
        assert case["request"]["thinking"] == {"type": "disabled"}
        assert case["request"]["temperature"] == 0
        assert case["request"]["max_tokens"] == 2304
    assert cases[0]["payload"]["messages"] == cases[1]["payload"]["messages"]
    for case in cases[1:3]:
        item = case["request"]["tools"][0]["function"]["parameters"]["properties"]["message_results"]["items"]
        assert set(item["properties"]) == {"message_index", "handoff"}


def fake_control_response(case, *, handoff=False):
    mid = case["payload"]["messages"][0]["message_id"]
    value = {"message_results": [{"message_index": 0, **({"handoff": True} if handoff else {
        "text_operation": "compose", "new_one_shot": {"instruction": "帮我写一首诗",
        "agent_ref": "agent-content-writer", "capability_ids": ["creative_writing"], "evidence_message_ids": [mid]}})}]}
    return {"request": case["request"], "response": {"choices": [{"message": {"tool_calls": [{
        "type": "function", "function": {"name": "emit_gm_agent_independent_entry_i1", "arguments": json.dumps(value)}}]}}]}}


def test_controls_keep_semantic_negative_and_structural_failure_without_rewriting():
    cases = control_plan.controls()
    positive = controls.assess(fake_control_response(cases[0]), cases[0])
    assert positive["boundary_pass"] and positive["proposal_unchanged"]
    knowledge = controls.assess(fake_control_response(cases[3]), cases[3])
    assert knowledge["admissible"] and not knowledge["boundary_pass"]
    unauthorized = controls.assess(fake_control_response(cases[1]), cases[1])
    assert not unauthorized["admissible"] and not unauthorized["boundary_pass"]
    assert "new_one_shot" in unauthorized["proposal"]["message_results"][0]
    for case in cases[1:]:
        assert controls.assess(fake_control_response(case, handoff=True), case)["boundary_pass"]


def test_schedule_fixed19_twoarms_layers_without_control_success_gate(tmp_path, monkeypatch):
    monkeypatch.setattr(plan, "source_manifest", lambda _: {"head": "frozen", "status": ""})
    monkeypatch.setattr(plan, "source_hashes", lambda: {})
    monkeypatch.setattr(plan, "runtime_delta", lambda: {})
    monkeypatch.setattr(plan, "check_short_paths", lambda _: None)
    result = plan.prepare(tmp_path / "plan.json", tmp_path / "fresh")
    assert len(result["schedule"]) == 38
    assert {key: item["cases"] for key, item in result["layers"].items()} == {"oneshot6": 6, "post5": 5, "proactive8": 8}
    assert list(result["arms"]) == ["LEGACY_I11_GUARDS", "I11_PC1"]
    assert result["schedule"][0]["arm"] != result["schedule"][2]["arm"]
    assert result["maximum_posts"] == 450 and result["maximum_tokens"] == 3500000
    assert "controls_result" not in result


def test_windows_export_path_preflight():
    with pytest.raises(ValueError, match="short_output_root_required"):
        plan.check_short_paths([{"output": str(ROOT / ("x" * 190)), "case_id": "long_case"}])
    plan.check_short_paths([{"output": str(ROOT / "eval_i11_20260916/LEGACY_I11_GUARDS/c01"), "case_id": cid}
                            for cid in read(BUNDLE)["case_ids"]])


@pytest.fixture
def recorded_attempt(tmp_path):
    bundle = read(BUNDLE)
    cid = "easy_one_shot_followup_revision"
    case = bundle["cases"][cid]
    root = tmp_path / "c01"
    row = {"arm": "I11_PC1", "case_id": cid, "output": str(root)}
    frozen = {"head": "frozen", "files": {}, "sha256": "bytes", "status": ""}
    config = {"GM_AGENT_INDEPENDENT_ENTRY_VERSION": "i11", "GM_AGENT_PROTOCOL_COMPAT_ENABLED": "1", "GM_AGENT_ONESHOT_ENTRY_VERSION": "legacy"}
    registered = {"sha256": "plan", "bundle": str(BUNDLE), "runtime": frozen, "arms": {"I11_PC1": "i11"}, "ledger": str(tmp_path / "budget.json")}
    save(registered["ledger"], {"stop_reason": None})
    save(root / "paired_identity.json", receipt.identity_for(registered, row))
    save(root / "input.json", {"case": case, "contract": bundle["contracts"][cid], "clock": bundle["clocks"][cid]})
    save(root / "preflight.json", {"common_configuration": config})
    for filename in ("runtime_source_manifest.json", "runtime_source_manifest_after.json"):
        save(root / filename, frozen)
    identity = EvaluationIdentityMap.for_case(cid, case["messages"], opaque_ids=evaluation_fixture_identifiers(case))
    effects = [{"runtime_message_id": identity.runtime_message(message)["id"], "input": identity.runtime_message(message),
                "exception_type": None, "physical_requests": 1} for message in case["messages"]]
    for item in effects:
        from experiments.independent_entry_i11.common import append
        append(root / "message_effects.jsonl", item)
    for index in range(len(effects)):
        for filename in ("network_audit.jsonl", "pending_request.jsonl", "transport_raw_io.jsonl"):
            append(root / filename, {"sequence": index + 1, "status": 200})
    summary = {"case_id": cid, "repeat_index": 1, "status": "completed", "model_run_valid": True, "case_pass": False,
               "processed_messages": len(effects), "total_messages": len(case["messages"])}
    artifact = root / "job/cases/case.json"
    save(artifact, {"summary": summary})
    save(root / "job/job.json", {"status": "completed", "case_results": [summary]})
    return registered, row, artifact


def test_complete_negative_score_is_archived_and_resumed_without_rerun(recorded_attempt):
    registered, row, artifact = recorded_attempt
    result = receipt.finalize(registered, row, 0)
    assert result["audit"]["conversation_complete"]
    assert not result["audit"]["case_pass"]
    assert receipt.verify_resume(registered, row) == result


@pytest.mark.parametrize("tamper", ["exit_code", "arm", "stop_reason", "evidence"])
def test_receipt_resume_rechecks_more_than_plan_hash(recorded_attempt, tamper):
    registered, row, artifact = recorded_attempt
    result = receipt.finalize(registered, row, 0)
    if tamper == "evidence":
        save(artifact, {"summary": {}})
    else:
        result.pop("sha256")
        result[{"exit_code": "exit_code", "arm": "paired_arm", "stop_reason": "stop_reason"}[tamper]] = {
            "exit_code": 20, "arm": "LEGACY_I11_GUARDS", "stop_reason": "http402"}[tamper]
        save(Path(row["output"]) / "run_receipt.json", sealed(result))
    with pytest.raises(ValueError, match="resume_receipt_or_evidence_mismatch"):
        receipt.verify_resume(registered, row)


def test_reordered_or_duplicate_messages_do_not_count_as_complete(recorded_attempt):
    registered, row, artifact = recorded_attempt
    path = Path(row["output"]) / "message_effects.jsonl"
    effects = [json.loads(line) for line in path.read_text("utf-8").splitlines()]
    from experiments.independent_entry_i11.common import append
    path.unlink()
    for effect in reversed(effects):
        append(path, effect)
    with pytest.raises(ValueError, match="message_identity_sequence"):
        receipt.inspect_attempt(registered, row)


def test_structured_failure_prefix_is_preserved_not_claimed_complete(recorded_attempt):
    registered, row, artifact = recorded_attempt
    root = Path(row["output"])
    effect = json.loads((root / "message_effects.jsonl").read_text("utf-8").splitlines()[0])
    effect["exception_type"] = "StructuredOutputError"
    from experiments.independent_entry_i11.common import append
    for filename, value in (("message_effects.jsonl", effect), ("network_audit.jsonl", {"sequence": 1, "status": 200}),
                            ("pending_request.jsonl", {"sequence": 1}), ("transport_raw_io.jsonl", {"sequence": 1})):
        (root / filename).unlink()
        append(root / filename, value)
    summary = read(artifact)["summary"]
    summary.update(status="failed", model_run_valid=False, processed_messages=1)
    save(artifact, {"summary": summary})
    save(root / "job/job.json", {"status": "failed", "case_results": [summary]})
    result = receipt.finalize(registered, row, 1)
    assert not result["audit"]["conversation_complete"]
    assert result["audit"]["unprocessed_messages"] == 1
    assert not result["audit"]["model_run_valid"]
    assert receipt.verify_resume(registered, row) == result


def test_scheduler_continues_archived_failed_case_without_retry(tmp_path, monkeypatch):
    schedule = [{"arm": "I11_PC1", "case_id": cid, "output": str(tmp_path / cid)} for cid in ("one", "two")]
    registered = {"output": str(tmp_path), "schedule": schedule}
    monkeypatch.setattr(runner, "validate", lambda _: registered)
    monkeypatch.setattr(runner, "hard_stop_check", lambda _: None)
    monkeypatch.setattr(runner, "verify_resume", lambda *_: {"audit": {"model_run_valid": False, "conversation_complete": False}})
    calls = []
    monkeypatch.setattr(runner.subprocess, "call", lambda command, **kwargs: calls.append(command) or 1)
    result = runner.run_all(SimpleNamespace(plan=tmp_path / "plan.json", paid_authorized=True, env_file=tmp_path / "unused"))
    assert result == 0 and len(calls) == 2


def test_scheduler_stops_uncertain_partial_output_before_any_more_calls(tmp_path, monkeypatch):
    directory = tmp_path / "c01"
    save(directory / "partial.json", {})
    registered = {"output": str(tmp_path), "schedule": [{"arm": "I11_PC1", "case_id": "one", "output": str(directory)}]}
    monkeypatch.setattr(runner, "validate", lambda _: registered)
    monkeypatch.setattr(runner, "hard_stop_check", lambda _: None)
    monkeypatch.setattr(runner.subprocess, "call", lambda *_args, **_kw: pytest.fail("must_not_retry"))
    with pytest.raises(ValueError, match="incomplete_attempt_requires_review"):
        runner.run_all(SimpleNamespace(plan=tmp_path / "plan.json", paid_authorized=True, env_file=tmp_path / "unused"))
