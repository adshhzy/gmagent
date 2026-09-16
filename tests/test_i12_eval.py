"""Offline I12 profile/batch/business-audit checks; no paid model calls."""
import asyncio
from copy import deepcopy
import importlib
from pathlib import Path
import sys
from types import SimpleNamespace

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
from experiments.independent_entry_i12 import profile, runner, batch, audit
from experiments.independent_entry_i11.common import read, save, digest
from audit_n123_transport import rows


def test_offline_analysis_reuses_scorer_and_same_case_historical_inputs():
    from experiments.independent_entry_i12 import analysis
    plan = {"bundle": "frozen.json", "output": "new_output", "arms": profile.ARMS}
    command = analysis.score_command(plan, Path("fresh_result.json"))
    assert command.count("--run") == 2
    assert command.count("--historical") == 4
    assert command[command.index("--reference") + 1] == "I11_SHARED_GUARDS"
    assert "--paid-authorized" not in command
    assert any("V696_best_20260828=" in arg for arg in command)


def test_offline_statistics_refuses_dropped_invalid_attempt_and_budget_mismatch(monkeypatch):
    from experiments.independent_entry_i12 import analysis
    plan = {"arms": {"a": "i11"}, "ledger": "budget.json", "case_ids": ["one", "failed"]}
    monkeypatch.setattr(analysis.recorded, "audit_arm", lambda *a: {"transport": {"physical_requests": 2, "reported_total_tokens": 10}})
    monkeypatch.setattr(analysis, "read", lambda *a: {"physical_requests": 2, "reported_total_tokens": 10})
    with pytest.raises(ValueError, match="dropped_attempt"):
        analysis.statistics(plan, {"runs": {"a": {"missing_cases": ["failed"], "all_submissions": {"submissions": 1}}}})
    monkeypatch.setattr(analysis, "read", lambda *a: {"physical_requests": 3, "reported_total_tokens": 10})
    with pytest.raises(ValueError, match="ledger_disagree"):
        analysis.statistics(plan, {})


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    async def forbidden(*args, **kwargs):
        raise AssertionError("offline_no_real_provider_calls")
    monkeypatch.setattr(httpx.AsyncClient, "send", forbidden)


def test_heldout_keeps_original_cases_contracts_clocks_and_eight_messages():
    full = read(profile.FULL)
    subset = profile.heldout_bundle()
    assert len(subset["case_ids"]) == 5
    assert sum(len(case["messages"]) for case in subset["cases"].values()) == 8
    assert not set(subset["case_ids"]) & set(read(profile.BUNDLE)["case_ids"])
    for cid in subset["case_ids"]:
        for field in ("cases", "contracts", "clocks"):
            assert subset[field][cid] == full[field][cid]
    assert "NOT globally never-seen" in subset["retained_holdout_provenance"]["selection"]


def test_batch_derivation_explicit_alias_and_no_reused_golden_contract():
    cases = profile.batch_cases()
    assert len(cases) == 2
    assert [len(case["messages"]) for case in cases] == [2, 3]
    assert all(case["initial_runtime_state"] == {} for case in cases)
    assert all("NOT reuse" in case["derivation"]["gold_contract"] for case in cases)
    writer = next(member for member in cases[0]["group_members"] if member.get("id") == "agent-content-writer")
    assert writer["aliases"] == writer["metadata"]["aliases"] == ["小文"]


@pytest.mark.parametrize("suite,count,budget", [("main19", 38, (450, 3500000)), ("heldout5", 10, (100, 800000)), ("batch2", 4, (40, 300000))])
def test_profiles_register_distinct_ledgers_and_flags(tmp_path, monkeypatch, suite, count, budget):
    monkeypatch.setattr(profile, "source_manifest", lambda _: {"head": "frozen", "status": ""})
    monkeypatch.setattr(profile, "registration_sources", lambda: {})
    monkeypatch.setattr(profile.common, "runtime_delta", lambda: {"parent": profile.common.PARENT})
    monkeypatch.setattr(profile.old_plan, "check_short_paths", lambda _: None)
    value = profile.prepare(tmp_path / "plan.json", tmp_path / "out", suite)
    assert len(value["schedule"]) == count
    assert (value["maximum_posts"], value["maximum_tokens"]) == budget
    assert set(value["arms"].values()) == {"i11"}
    assert set(value["lifecycle_versions"].values()) == {"legacy", "i12"}
    assert value["runtime_delta"]["parent"] == "19e2cdcc"


def test_lifecycle_flag_is_audited_in_addition_to_inherited_receipt(tmp_path, monkeypatch):
    plan = {"lifecycle_versions": {"I12_PC1": "i12"}}
    row = {"output": str(tmp_path), "arm": "I12_PC1"}
    monkeypatch.setattr(runner, "_INSPECT", lambda *_: {"conversation_complete": True})
    save(tmp_path / "preflight.json", {"common_configuration": {"GM_AGENT_LIFECYCLE_CONTRACT_VERSION": "legacy"}})
    with pytest.raises(ValueError, match="actual_lifecycle_contract_flag_mismatch"):
        runner.inspect_attempt(plan, row)
    save(tmp_path / "preflight.json", {"common_configuration": {"GM_AGENT_LIFECYCLE_CONTRACT_VERSION": "i12"}})
    assert runner.inspect_attempt(plan, row)["lifecycle_contract_version"] == "i12"


@pytest.fixture
def offline_batch(tmp_path, monkeypatch):
    runtime = {"head": "frozen", "status": "", "files": {}, "sha256": digest({})}
    case = profile.batch_cases()[0]
    plan = {"sha256": "plan", "diagnostic_cases": [case], "suite": "batch2", "arms": {"I12_PC1": "i11"},
        "lifecycle_versions": {"I12_PC1": "i12"}, "runtime": runtime,
        "ledger": str(tmp_path / "budget.json"), "maximum_posts": 40, "maximum_tokens": 300000}
    row = {"case_id": case["id"], "arm": "I12_PC1", "output": str(tmp_path / "c01")}
    args = SimpleNamespace(plan=tmp_path / "plan.json", env_file=tmp_path / "unused", paid_authorized=True, dry_run=False)
    monkeypatch.setattr(batch, "validate", lambda _: plan)
    monkeypatch.setattr(batch, "source_manifest", lambda _: runtime)
    sys.path.insert(0, str(profile.common.SOURCE / "scripts"))
    configuration = {"GM_AGENT_LIFECYCLE_CONTRACT_VERSION": "i12", "GM_AGENT_INDEPENDENT_ENTRY_VERSION": "i11",
                     "GM_AGENT_PROTOCOL_COMPAT_ENABLED": "1", "GM_AGENT_ONESHOT_ENTRY_VERSION": "legacy"}
    monkeypatch.setattr(importlib.import_module("calibration_run"), "configure", lambda *_: configuration)
    engine_module = importlib.import_module("gmagent.engine")
    wire_module = importlib.import_module("gmagent.intent_v65.wire_version")
    monkeypatch.setattr(engine_module, "active_intent_pipeline_version", lambda: "6.5")
    monkeypatch.setattr(wire_module, "semantic_wire_version", lambda: "6.9")
    monkeypatch.setattr(wire_module, "action_wire_version", lambda: "6.9")
    return args, plan, row, engine_module


def test_real_batch_entry_called_once_and_nested_posts_all_counted(offline_batch, monkeypatch):
    args, plan, row, engine_module = offline_batch
    received, transport = [], []

    async def fake_send(client, request, **kwargs):
        transport.append(request)
        return httpx.Response(200, request=request, json={"usage": {"prompt_tokens": 8, "completion_tokens": 2, "total_tokens": 10}})

    monkeypatch.setattr(httpx.AsyncClient, "send", fake_send)

    class FakeEngine:
        def __init__(self, **kwargs):
            self.messages = []

        def set_model(self, model):
            assert model == "deepseek:deepseek-v4-flash"

        def snapshot(self):
            return {"messages": deepcopy(self.messages), "llm_calls": []}

        async def ingest_message(self, *args, **kwargs):
            pytest.fail("harness_must_not_fake_batch_as_serial")

        async def ingest_message_batch(self, messages, **kwargs):
            received.append(messages)
            async with httpx.AsyncClient() as client:
                for _ in range(3):  # Simulated provider + nested re-understanding.
                    await client.post("https://api.deepseek.com/beta/chat/completions", json={
                        "model": "deepseek-v4-flash", "thinking": {"type": "disabled"}, "temperature": 0, "max_tokens": 2304})
            self.messages = deepcopy(messages)
            return {"items": [{"messageId": message["id"], "analysis": {}} for message in messages]}

    monkeypatch.setattr(engine_module, "GMAgentEngine", FakeEngine)
    assert asyncio.run(batch.run_case(args, plan, row)) == 0
    assert len(received) == 1 and len(received[0]) == 2 and len(transport) == 3
    result = batch.verify(plan, row)
    assert result["audit"]["conversation_complete"]
    assert result["audit"]["physical_requests"] == 3
    assert read(plan["ledger"])["reported_total_tokens"] == 30


def test_batch_schema_failure_is_archived_without_pass_or_replay(offline_batch, monkeypatch):
    args, plan, row, engine_module = offline_batch
    StructuredOutputError = type("StructuredOutputError", (Exception,), {})

    class FailedEngine:
        def __init__(self, **kwargs):
            pass

        def set_model(self, model):
            pass

        def snapshot(self):
            return {"messages": [], "llm_calls": []}

        async def ingest_message_batch(self, *args, **kwargs):
            raise StructuredOutputError("synthetic rejected output")

    monkeypatch.setattr(engine_module, "GMAgentEngine", FailedEngine)
    assert asyncio.run(batch.run_case(args, plan, row)) == 1
    archived = batch.verify(plan, row)["audit"]
    assert not archived["conversation_complete"] and not archived["model_run_valid"]
    assert archived["unprocessed_messages"] == 2
    assert read(plan["ledger"])["stop_reason"] is None
    with pytest.raises(ValueError, match="fresh_batch_output_required"):
        asyncio.run(batch.run_case(args, plan, row))


@pytest.mark.parametrize("folder,missing_check", [("c01", "visible_followup_response"), ("c06", "prior_constraints_exactly_retained"), ("c08", "visible_retry_response")])
def test_old_i11_known_business_gaps_are_not_hidden_by_green_gold(folder, missing_check):
    source = ROOT / "eval_i11_20260916/paired/I11_PC1" / folder
    result = audit.checks_for(read(source / "input.json")["case"], rows(source / "message_effects.jsonl"), rows(source / "transport_raw_io.jsonl"))
    assert not result["machine_checks"][missing_check]
    assert not result["machine_pass"]
    assert result["semantic_review_status"].startswith("pending")


def test_acceptance_claim_requires_semantic_review_even_when_structure_passes():
    source = ROOT / "eval_i11_20260916/paired/I11_PC1/c04"
    result = audit.checks_for(read(source / "input.json")["case"], rows(source / "message_effects.jsonl"), rows(source / "transport_raw_io.jsonl"))
    assert result["semantic_review_status"].startswith("pending")
    assert result["evidence"]["acceptance_criteria_are_requirements"] == ["负责人确认交付物可用"]
    assert "Machine checks do not prove" in result["text_review"][0]


def test_batch_report_projects_semantics_without_recursive_provider_traces():
    record = {"batch_return": {"items": [{"messageId": "m1", "sequence": 1,
        "analysis": {"action_decision": {"proposals": {"interaction": {"message": "原回复"}}},
                     "model": {"provider_trace": "must_not_publish"}},
        "after": {"tasks": [{"id": "t1", "constraints": ["不外发"], "history": ["large"]}],
                  "decisions": [{"message_id": "m1", "message_draft": "原回复", "should_speak": True}]}}]}}
    before = deepcopy(record)
    result = audit.batch_projection(record)
    assert result[0]["decision"] == record["batch_return"]["items"][0]["analysis"]["action_decision"]
    assert result[0]["state_after"]["tasks"] == [{"id": "t1", "constraints": ["不外发"]}]
    assert result[0]["public_decisions"][0]["message_draft"] == "原回复"
    assert "must_not_publish" not in str(result)
    assert record == before
