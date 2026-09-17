"""Offline-only I1.3r1 population, integrity, dispatch and resume checks."""
import asyncio
from copy import deepcopy
from pathlib import Path
import sys
from types import SimpleNamespace

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from experiments.independent_entry_i13r1 import profile, runner


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    async def forbidden(*args, **kwargs):
        raise AssertionError("offline_only")
    monkeypatch.setattr(httpx.AsyncClient, "send", forbidden)


@pytest.fixture
def make_plan(tmp_path, monkeypatch):
    monkeypatch.setattr(profile.previous, "source_manifest", lambda _: {"head": "frozen", "status": ""})
    monkeypatch.setattr(profile, "sources", lambda: {})
    monkeypatch.setattr(profile.common, "runtime_delta", lambda: {"parent": profile.common.PARENT})
    monkeypatch.setattr(profile.common, "validate_sources", lambda _: None)
    monkeypatch.setattr(profile.previous.old_plan, "check_short_paths", lambda _: None)
    def make(suite):
        path = tmp_path / (suite + ".json")
        plan = profile.prepare(path, tmp_path / suite, suite)
        return path, plan
    return make


@pytest.mark.parametrize("suite", tuple(profile.LIMITS))
def test_single_arm_exact_population_and_budget(make_plan, suite):
    path, plan = make_plan(suite)
    assert profile.validate(path) == plan
    count, messages = profile.COUNTS[suite]
    assert len(plan["schedule"]) == count
    assert plan["expected_messages"] == messages
    assert plan["arms"] == {"I13R1_PC1": "i11"}
    assert plan["lifecycle_versions"] == {"I13R1_PC1": "i13"}
    assert (plan["maximum_posts"], plan["maximum_tokens"]) == profile.LIMITS[suite]
    assert plan["runtime_delta"]["parent"] == "383a25b5"
    assert "historical" in plan["comparison"] and "Candidate-only" in plan["comparison"]
    assert "running_prompt_overlays" not in plan
    assert profile.previous.PARENT == "19e2cdcc"
    assert profile.previous.ARMS != profile.ARMS


def test_notice_is_exact_sealed_three_turn_case_not_new_gold():
    selected = profile.notice_bundle()
    old = profile.checked(profile.NOTICE)
    assert selected["case_ids"] == [profile.NOTICE_ID]
    for field in ("cases", "contracts", "clocks"):
        assert selected[field][profile.NOTICE_ID] == old[field][profile.NOTICE_ID]
    assert selected["contracts"][profile.NOTICE_ID]["diagnostic_only_no_golden_score_claim"]
    assert all(layer["case_ids"] == [] for layer in selected["calibration"]["layers"].values())


def test_registration_freezes_new_runner_analysis_and_tests():
    sources = profile.sources()
    assert sources[str((ROOT / "tests/test_i13r1_eval.py").resolve())] == profile.file_hash(__file__)
    for path in profile.HERE.glob("*.py"):
        assert sources[str(path.resolve())] == profile.file_hash(path)


@pytest.mark.parametrize("mutation,error", [
    (lambda p: p.update(maximum_posts=999), "budget"),
    (lambda p: p.update(arms={"I13R1_PC1": "off"}), "profile"),
    (lambda p: p["configuration"].update(thinking="enabled"), "configuration"),
    (lambda p: p.update(running_prompt_overlays={}), "configuration"),
    (lambda p: p.update(expected_messages=2), "population"),
    (lambda p: p["schedule"].append(deepcopy(p["schedule"][0])), "schedule"),
    (lambda p: p.update(ledger="other_budget.json"), "ledger"),
])
def test_resealed_semantic_plan_tamper_rejected(make_plan, mutation, error):
    path, plan = make_plan("notice1")
    plan.pop("sha256")
    mutation(plan)
    profile.common.save(path, profile.sealed(plan))
    with pytest.raises(ValueError, match=error):
        profile.validate(path)


def test_plan_hash_and_source_guards_still_enforced(make_plan, monkeypatch):
    path, plan = make_plan("notice1")
    plan["maximum_posts"] = 999
    profile.common.save(path, plan)
    with pytest.raises(ValueError, match="hash"):
        profile.validate(path)
    def changed(_):
        raise ValueError("frozen_source_changed")
    monkeypatch.setattr(profile.common, "validate_sources", changed)
    profile.common.save(path, profile.sealed({k: v for k, v in plan.items() if k != "sha256"}))
    with pytest.raises(ValueError, match="source_changed"):
        profile.validate(path)


def test_candidate_run_case_reuses_actual_flags_without_prompt_overlay(tmp_path, monkeypatch):
    plan = {"schedule": [{"arm": "I13R1_PC1", "case_id": "one"}],
        "lifecycle_versions": {"I13R1_PC1": "i13"}, "suite": "main19"}
    monkeypatch.setattr(runner, "validate", lambda _: plan)
    old = runner.inherited.previous
    monkeypatch.setattr(old.inherited, "hard_stop_check", lambda _: None)
    async def run(args):
        assert old.inherited.validate(args.plan) is plan
        return 0
    monkeypatch.setattr(old.inherited, "run_case", run)
    args = SimpleNamespace(plan=tmp_path / "plan", arm="I13R1_PC1", case_id="one", dry_run=True, paid_authorized=False)
    assert asyncio.run(runner.run_case(args)) == 0


def test_cli_prepare_uses_candidate_adapter_without_recursive_patching(make_plan, monkeypatch):
    captured = []
    monkeypatch.setattr(runner, "prepare", lambda *a: captured.append(a) or {"sha256": "offline"})
    monkeypatch.setattr(sys, "argv", ["runner", "prepare", "--plan", "p.json", "--output", "out", "--suite", "notice1"])
    runner.main()
    assert captured == [(Path("p.json"), Path("out"), "notice1")]


def test_scheduler_preserves_failed_first_attempt_and_continues(tmp_path, monkeypatch):
    output = tmp_path / "out"
    plan = {"output": str(output), "schedule": [
        {"arm": "I13R1_PC1", "case_id": str(i), "output": str(output / f"c{i}")} for i in range(3)]}
    monkeypatch.setattr(runner, "validate", lambda _: plan)
    monkeypatch.setattr(runner.inherited.previous.inherited, "hard_stop_check", lambda _: None)
    commands, verified = [], []
    monkeypatch.setattr(runner.inherited.subprocess, "call", lambda cmd, **kw: commands.append(cmd) or (1 if len(commands) == 1 else 0))
    monkeypatch.setattr(runner.inherited, "verify_row", lambda p, r: verified.append(r["case_id"]))
    args = SimpleNamespace(plan=tmp_path / "plan", env_file=tmp_path / "unused", paid_authorized=True)
    assert runner.run_all(args) == 0
    assert len(commands) == 3 and verified == ["0", "1", "2"]
    assert all("experiments.independent_entry_i13r1.runner" in cmd for cmd in commands)
    assert not (output / "scheduler.lock").exists()


def test_resume_checks_receipt_before_retaining_or_calling(tmp_path, monkeypatch):
    output = tmp_path / "out"
    case = output / "c01"
    case.mkdir(parents=True)
    (case / "pending_request.jsonl").touch()
    plan = {"output": str(output), "schedule": [{"arm": "I13R1_PC1", "case_id": "one", "output": str(case)}]}
    monkeypatch.setattr(runner, "validate", lambda _: plan)
    monkeypatch.setattr(runner.inherited.previous.inherited, "hard_stop_check", lambda _: None)
    def reject(*_):
        raise ValueError("uncertain_attempt_requires_review")
    monkeypatch.setattr(runner.inherited, "verify_row", reject)
    monkeypatch.setattr(runner.inherited.subprocess, "call", lambda *a, **k: pytest.fail("must_not_repeat"))
    args = SimpleNamespace(plan=tmp_path / "plan", env_file=tmp_path / "unused", paid_authorized=True)
    with pytest.raises(ValueError, match="uncertain"):
        runner.run_all(args)
    assert not (output / "scheduler.lock").exists()
