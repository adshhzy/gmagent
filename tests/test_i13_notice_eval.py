"""Prompt-only notice experiment: no real provider calls, no frozen gold edits."""
import asyncio
from copy import deepcopy
from datetime import datetime
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from experiments.independent_entry_i13_notice import profile, runner
from experiments.independent_entry_i13.factorial import seed_request, variants
from experiments.independent_entry_i11.common import save


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    async def forbidden(*args, **kwargs):
        raise AssertionError("offline_only")
    monkeypatch.setattr(httpx.AsyncClient, "send", forbidden)


@pytest.fixture(autouse=True)
def frozen_experiment_runtime():
    # This preregistered experiment ran on aa65f702/0df3aa77, before B was
    # integrated. Preserve its A/B contract; production integration is tested
    # independently in test_i13_lifecycle_contract, without this fixture.
    from gmagent.lifecycle_contract import prompt_v13
    with patch.dict(prompt_v13._PHASE_GUIDANCE, profile.old_guidance(), clear=True):
        yield


def test_gold_boundaries_unchanged_and_diagnostic_continuity_declared():
    old = profile.checked(profile.BUNDLE)
    new = profile.bundle()
    for cid in profile.IDS[1:]:
        for field in ("cases", "contracts", "clocks"):
            assert new[field][cid] == old[field][cid]
    case = new["cases"][profile.DERIVED]
    original = old["cases"]["post_dispatch_running_additive_supplement"]
    assert case["initial_runtime_state"] == original["initial_runtime_state"]
    assert case["group_members"] == original["group_members"]
    assert case["runtime_events"] == []
    assert len(case["messages"]) == 3
    dates = [datetime.fromisoformat(message["timestamp"]) for message in case["messages"]]
    assert dates[0] < dates[1] < dates[2]
    assert case["messages"][0]["text"] == original["messages"][0]["text"]
    assert new["contracts"][profile.DERIVED]["diagnostic_only_no_golden_score_claim"]
    assert new["notice_derivation"]["old_gold_case_ids"] == profile.IDS[1:]


def test_full_bundle_contract_validates_offline(tmp_path):
    data = profile.bundle()
    save(tmp_path / "bundle.json", data)
    assert profile.common.focus.validate_bundle(tmp_path / "bundle.json") == data


def test_phase_string_is_exact_frozen_a_and_only_running_differs():
    from gmagent.lifecycle_contract import prompt_v13
    original = profile.old_guidance()
    assert prompt_v13._PHASE_GUIDANCE == original
    with patch.dict(prompt_v13._PHASE_GUIDANCE, {"running": profile.NEW_RUNNING}):
        assert {key for key in original if original[key] != prompt_v13._PHASE_GUIDANCE[key]} == {"running"}
    assert prompt_v13._PHASE_GUIDANCE == original
    assert "已获准告知不等于IM送达" in profile.NEW_RUNNING


@pytest.mark.parametrize("short,turn,changed", [("c01", 1, False), ("c06", 0, True)])
def test_compiled_queued_identical_running_only_exact_overlay(short, turn, changed):
    from gmagent.lifecycle_contract import prompt_v13
    request, observation, _, _ = seed_request(ROOT / "eval_i12_20260916/main19/I12_PC1" / short, turn)
    a = variants(request, observation)["F13_P13"]
    with patch.dict(prompt_v13._PHASE_GUIDANCE, {"running": profile.NEW_RUNNING}):
        b = variants(request, observation)["F13_P13"]
    if not changed:
        assert a == b
    else:
        prompt_a, prompt_b = a["messages"][0]["content"], b["messages"][0]["content"]
        assert prompt_a.count(profile.old_guidance()["running"]) == 1
        assert prompt_b == prompt_a.replace(profile.old_guidance()["running"], profile.NEW_RUNNING)
        b["messages"][0]["content"] = prompt_a
        assert a == b  # Full schema, facts, Observer observation and request caps unchanged.


def test_profile_6attempts12messages_and_fixed_budget(tmp_path, monkeypatch):
    measured = profile.checked(profile.FROZEN)["runtime"]
    monkeypatch.setattr(profile, "source_manifest", lambda _: measured)
    monkeypatch.setattr(profile, "sources", lambda: {})
    monkeypatch.setattr(profile.common, "runtime_delta", lambda: {"parent": profile.common.PARENT})
    monkeypatch.setattr(profile, "check_short_paths", lambda _: None)
    plan = profile.prepare(tmp_path / "plan.json", tmp_path / "out")
    assert len(plan["schedule"]) == 6
    assert sum(len(profile.bundle()["cases"][cid]["messages"]) for cid in plan["case_ids"]) == 6
    assert (plan["maximum_posts"], plan["maximum_tokens"]) == (60, 400000)
    assert set(plan["lifecycle_versions"].values()) == {"i13"}
    assert plan["running_prompt_overlays"]["I13B_NOTICE"] == profile.NEW_RUNNING


@pytest.mark.parametrize("status,external_id", [("ready_to_dispatch", None), ("ready_to_plan", "known-id"),
    ("completed", "known-id"), ("failed", "known-id"), ("cancelled", "known-id")])
def test_all_non_running_compiled_prompts_unchanged(status, external_id):
    import json
    from gmagent.lifecycle_contract import prompt_v13
    from gmagent.lifecycle_contract.prompt import lifecycle_instructions
    from gmagent.intent_v65.action_arbiter_prompt_v65 import ACTION_ARBITER_V69_INSTRUCTIONS
    from gmagent.intent_v65.contracts import SemanticObservation
    request, raw_observation, _, _ = seed_request(ROOT / "eval_i12_20260916/main19/I12_PC1/c01", 1)
    observation = SemanticObservation.model_validate(raw_observation)
    payload = json.loads(request["messages"][-1]["content"])
    for envelope in payload["trusted_action_facts"]["execution_envelopes"]:
        envelope["status"] = status
        if external_id:
            envelope["execution_id"] = external_id
        else:
            envelope.pop("execution_id", None)
    with patch.dict(os.environ, {"GM_AGENT_LIFECYCLE_CONTRACT_VERSION": "i13"}):
        before = lifecycle_instructions(ACTION_ARBITER_V69_INSTRUCTIONS, observation, payload)
        with patch.dict(prompt_v13._PHASE_GUIDANCE, {"running": profile.NEW_RUNNING}):
            after = lifecycle_instructions(ACTION_ARBITER_V69_INSTRUCTIONS, observation, payload)
    assert before == after


def test_case_overlay_restored_and_configuration_auditable(tmp_path, monkeypatch):
    from gmagent.lifecycle_contract import prompt_v13
    import importlib
    sys.path.insert(0, str(runner.SOURCE / "scripts"))
    configure_module = importlib.import_module("calibration_run")
    monkeypatch.setattr(configure_module, "configure", lambda *_: {})
    plan = {"old_all_phase_guidance": profile.old_guidance(),
        "running_prompt_overlays": {"I13B_NOTICE": profile.NEW_RUNNING}}
    monkeypatch.setattr(runner, "validate", lambda _: plan)
    async def fake(args):
        assert prompt_v13._PHASE_GUIDANCE["running"] == profile.NEW_RUNNING
        policy = configure_module.configure(tmp_path / "unused", "OFF")
        assert policy["GM_AGENT_EVAL_RUNNING_PROMPT_VARIANT"] == "I13B_NOTICE"
        assert policy["GM_AGENT_EVAL_RUNNING_PROMPT_SHA256"] == profile.digest(profile.NEW_RUNNING)
        return 0
    monkeypatch.setattr(runner.inherited, "run_case", fake)
    args = SimpleNamespace(plan=tmp_path / "plan", arm="I13B_NOTICE")
    assert asyncio.run(runner.run_case(args)) == 0
    assert prompt_v13._PHASE_GUIDANCE == profile.old_guidance()


def test_resume_receipt_checks_actual_overlay_and_avoids_recursive_adapter(tmp_path, monkeypatch):
    plan = {"running_prompt_overlays": {"I13B_NOTICE": profile.NEW_RUNNING}}
    row = {"arm": "I13B_NOTICE", "output": str(tmp_path)}
    monkeypatch.setattr(runner, "_INSPECT", lambda *_: {"conversation_complete": True})
    save(tmp_path / "preflight.json", {"common_configuration": {}})
    with pytest.raises(ValueError, match="not_registered"):
        runner.inspect(plan, row)
    save(tmp_path / "preflight.json", {"common_configuration": {
        "GM_AGENT_EVAL_RUNNING_PROMPT_VARIANT": row["arm"],
        "GM_AGENT_EVAL_RUNNING_PROMPT_SHA256": profile.digest(profile.NEW_RUNNING)}})
    monkeypatch.setattr(runner, "_VERIFY", lambda p, r: runner.receipts.inspect_attempt(p, r))
    with patch.object(runner.inherited, "verify_row", runner.verify):
        assert runner.verify(plan, row)["conversation_complete"] is True
