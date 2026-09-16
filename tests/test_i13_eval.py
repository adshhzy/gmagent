"""No real provider calls: frozen cohorts, flags, transport and factorial scope."""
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
from experiments.independent_entry_i13 import profile, runner, factorial, analysis


@pytest.fixture(autouse=True)
def forbid_network(monkeypatch):
    async def forbidden(*args, **kwargs):
        raise AssertionError("offline_only")
    monkeypatch.setattr(httpx.AsyncClient, "send", forbidden)


@pytest.mark.parametrize("suite,count", [("main19", 38), ("heldout5", 10), ("batch2", 4)])
def test_profile_reuses_exact_cohorts_and_versions(tmp_path, monkeypatch, suite, count):
    monkeypatch.setattr(profile.previous, "source_manifest", lambda _: {"head": "frozen", "status": ""})
    monkeypatch.setattr(profile, "sources", lambda: {})
    monkeypatch.setattr(profile.previous.common, "runtime_delta", lambda: {"parent": profile.previous.common.PARENT})
    monkeypatch.setattr(profile.previous.old_plan, "check_short_paths", lambda _: None)
    result = profile.prepare(tmp_path / "plan.json", tmp_path / "out", suite)
    assert len(result["schedule"]) == count
    assert result["schema"] == "independent-entry-i13-evaluation.1"
    assert result["lifecycle_versions"] == {"I12_PC1": "i12", "I13_PC1": "i13"}
    assert set(result["arms"].values()) == {"i11"}
    assert result["runtime_delta"]["parent"] == "fdda1b96"
    if suite == "heldout5":
        assert profile.checked(Path(result["bundle"])) == profile.checked(profile.OLD_HELDOUT)
    elif suite == "batch2":
        assert result["diagnostic_cases"] == profile.read(profile.OLD_BATCH)["diagnostic_cases"]
    assert profile.previous.PARENT == "19e2cdcc"  # Context-scoped adaptation only.


def test_dry_run_uses_new_profile_without_paid_requests(monkeypatch, tmp_path):
    plan = {"schedule": [{"arm": "I13_PC1", "case_id": "one"}],
        "lifecycle_versions": {"I13_PC1": "i13"}, "suite": "main19"}
    monkeypatch.setattr(runner, "validate", lambda _: plan)
    monkeypatch.setattr(runner.previous.inherited, "hard_stop_check", lambda _: None)
    async def inherited(args):
        assert runner.previous.inherited.validate(args.plan) is plan
        return 0
    monkeypatch.setattr(runner.previous.inherited, "run_case", inherited)
    args = SimpleNamespace(plan=tmp_path / "plan", arm="I13_PC1", case_id="one", dry_run=True, paid_authorized=False)
    assert asyncio.run(runner.run_case(args)) == 0


@pytest.mark.parametrize("cid,short,turn", factorial.SEEDS)
def test_factorial_only_changes_fact_contract_and_prompt(cid, short, turn):
    directory = ROOT / "eval_i12_20260916/main19/I12_PC1" / short
    original, observation, _, _ = factorial.seed_request(directory, turn)
    values = factorial.variants(original, observation)
    assert values["F12_P12"] == original
    assert len(values) == 4
    baseline = json.loads(original["messages"][-1]["content"])
    for label, body in values.items():
        actual = deepcopy(body)
        payload = json.loads(actual["messages"][-1]["content"])
        payload["trusted_action_facts"].pop("lifecycle_contract")
        wanted = deepcopy(baseline)
        wanted["trusted_action_facts"].pop("lifecycle_contract")
        assert payload == wanted
        actual["messages"] = original["messages"]
        assert actual == original  # Same schema, cap, provider, thinking, sampling.
    assert values["F12_P13"]["messages"][0] == values["F13_P13"]["messages"][0]
    assert values["F13_P12"]["messages"][-1] == values["F13_P13"]["messages"][-1]


def test_analysis_uses_same_day_i12_reference_and_correct_holdout_history():
    plan = {"suite": "heldout5", "bundle": "frozen.json", "output": "new", "arms": profile.ARMS}
    command = analysis.score_command(plan, Path("result.json"))
    assert command[command.index("--reference") + 1] == "I12_PC1"
    assert command.count("--run") == 2
    assert any("prior_I12_PC1=" in value and "heldout5" in value for value in command)
    assert "--paid-authorized" not in command


def test_factorial_retains_invalid_response_and_continues_all_twelve(tmp_path, monkeypatch):
    import importlib
    body = {"model": "deepseek-v4-flash", "thinking": {"type": "disabled"}, "temperature": 0,
        "max_tokens": 50, "tools": [{"function": {"name": "one", "parameters": {"type": "object"}}}]}
    cases = [{"id": cid, "requests": {version: body for version in factorial.VARIANTS}}
             for cid, _, _ in factorial.SEEDS]
    plan = {"sha256": "frozen", "output": str(tmp_path / "result"), "maximum_posts": 16,
        "maximum_tokens": 200000, "cases": cases,
        "schedule": [{"case_id": c["id"], "variant": v} for c in cases for v in factorial.VARIANTS]}
    monkeypatch.setattr(factorial, "validate", lambda _: plan)
    monkeypatch.setattr(factorial, "source_manifest", lambda _: {"head": "frozen"})
    sys.path.insert(0, str(factorial.SOURCE / "scripts"))
    monkeypatch.setattr(importlib.import_module("calibration_run"), "configure", lambda *_: {})
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fake-offline-test-only")
    async def send(client, request, **kwargs):
        return httpx.Response(200, request=request, json={"choices": [], "usage": {
            "prompt_tokens": 8, "completion_tokens": 2, "total_tokens": 10}})
    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    args = SimpleNamespace(plan=tmp_path / "plan", env_file=tmp_path / "unused", paid_authorized=True)
    assert asyncio.run(factorial.run(args)) == 0
    result = profile.checked(tmp_path / "result/result.json")
    assert result["complete"] is True
    assert len(result["results"]) == 12
    assert all(item["raw_structure"] == "protocol" for item in result["results"])
    assert result["ledger"]["physical_requests"] == 12
    assert result["ledger"]["reported_total_tokens"] == 120
    assert result["ledger"]["stop_reason"] is None
