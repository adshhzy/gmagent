"""No-model scheduling and fail-closed provenance tests for the paired audit."""
from __future__ import annotations

from collections import Counter
import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import run_participant_quantity_scope_comparison as runner
from scripts.run_participant_reviewed_snapshot import DIAGNOSTIC_FILE, HARNESS_FILES


@pytest.fixture
def corpus(tmp_path):
    root = tmp_path / "delivery"
    data = root / "group_formation_eval"
    data.mkdir(parents=True)
    for filename in (*runner.REVIEWED_FILES, runner.SCOPE_FILE):
        if filename.startswith("participant_"):
            payload = {"schemaVersion": "participant-operations-eval/1", "cases": [{"id": "case", "text": "原句"}]}
        else:
            payload = {"schemaVersion": "participant-conversations-eval/1", "scenarios": [
                {"id": "scenario", "turns": [{"text": "原句"}]}]}
        (data / filename).write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return root


def test_offline_default_is_all_fourteen_corpora_once_per_version_legacy(corpus):
    plan = runner.make_plan(corpus)
    assert len(plan) == 28
    assert len({job["file"] for job in plan}) == 14
    assert {job["protocol"] for job in plan} == {"legacy"}
    assert {job["phase"] for job in plan} == {"offline"}
    for filename in (*runner.REVIEWED_FILES, runner.SCOPE_FILE):
        selected = [job for job in plan if job["file"] == filename]
        assert Counter(job["label"] for job in selected) == {"baseline": 1, "current": 1}
        assert {job["repetition"] for job in selected} == {1}
    assert [job["label"] for job in plan[:4]] == ["baseline", "current", "current", "baseline"]


def test_live_plan_keeps_three_primary_repeats_and_single_protocol_checks_separate(corpus):
    plan = runner.make_plan(corpus, live=True)
    assert len(plan) == 18
    assert Counter(job["phase"] for job in plan) == {"primary": 12, "extended": 4, "default_protocol": 2}
    for label in ("baseline", "current"):
        for suite in runner.PRIMARY:
            selected = [job for job in plan if job["label"] == label and job["suite"] == suite
                        and job["phase"] == "primary"]
            assert [job["repetition"] for job in selected] == [1, 2, 3]
            assert {job["protocol"] for job in selected} == {"typed_repair"}
        scope = [job for job in plan if job["label"] == label and job["suite"] == "quantity_scope"]
        assert {job["protocol"] for job in scope} == {"legacy", "typed_repair"}
        assert {job["repetition"] for job in scope} == {1}
    assert len({(j["suite"], j["label"], j["protocol"], j["repetition"]) for j in plan}) == 18
    assert [job["label"] for job in plan[:6]] == ["baseline", "current", "current", "baseline", "current", "baseline"]


def test_missing_required_corpus_is_not_silently_skipped(corpus):
    (corpus / "group_formation_eval" / runner.SCOPE_FILE).unlink()
    with pytest.raises(ValueError, match="required corpus"):
        runner.make_plan(corpus)


def test_unrelated_new_or_frozen_corpora_do_not_change_fixed_matrix(corpus):
    first = runner.make_plan(corpus)
    (corpus / "group_formation_eval" / "surprise_20260915_reviewed_v1.json").write_text("{}")
    (corpus / "group_formation_eval" / "conversations_core_v1.json").write_text("{}")
    assert runner.make_plan(corpus) == first


@pytest.fixture
def execution(corpus, monkeypatch):
    root = corpus
    monkeypatch.setattr(runner, "ROOT", root)
    parent = root / ".tmp" / "paired"
    scripts = [*HARNESS_FILES, "scripts/run_participant_quantity_scope_comparison.py",
               "scripts/run_participant_reviewed_matrix.py", "scripts/run_participant_reviewed_snapshot.py",
               "scripts/analyze_participant_reviewed_matrix.py", DIAGNOSTIC_FILE]
    for relative in scripts:
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# shared synthetic harness\n", encoding="utf-8")
    sources = {"gmagent/__init__.py": "# package\n", "gmagent/group_formation/participants.py": "# business\n",
               "gmagent/resource.json": "{}"}
    for label in ("baseline", "current"):
        for relative, value in sources.items():
            path = parent / label / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(value, encoding="utf-8")
        for relative in HARNESS_FILES:
            path = parent / label / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes((root / relative).read_bytes())
    state = {"calls": [], "failure": None, "product_failure": True}

    def verify_export(location, snapshot, revision):
        assert location == root
        hashes = {relative: runner.digest(snapshot / relative) for relative in sources}
        return {"commit": revision.ljust(40, "0"), "sourceHashes": hashes,
                "businessFilesVerified": len(hashes), "lineEndingOnlyFiles": []}

    def child(command, **kwargs):
        state["calls"].append(command)
        assert kwargs == {"cwd": root, "capture_output": True, "text": True, "encoding": "utf-8"}
        value = lambda name: command[command.index(name) + 1]
        assert value("--timeout") == "3" and value("--repeat") == "1" and value("--concurrency") == "2"
        snapshot = Path(value("--snapshot-root"))
        cases, output = Path(value("--cases")), Path(value("--output"))
        live = "--live" in command
        layout = runner.dataset_layout(cases, live=live)
        conversation = bool(layout["scenarios"])
        hashes = {relative: runner.digest(snapshot / relative) for relative in sources}
        harness_hashes = {relative: runner.digest(root / relative) for relative in (*HARNESS_FILES, DIAGNOSTIC_FILE)}
        dataset = {"sha256": runner.digest(cases)}
        if conversation:
            dataset.update(fullScenarioCount=1, selectedScenarioCount=1)
        else:
            dataset.update(selectedCaseCount=1, excludedCompilerOnlyCases=[])
        good = not state["product_failure"]
        row = {"id": "scenario:1" if conversation else "case", "text": "原句", "repeat": 1, "passed": good}
        if conversation:
            row.update(scenarioId="scenario", turn=1)
        report = {"passed": good, "summary": {"passed": good}, "dataset": dataset,
            "configuration": {"timeoutSeconds": 3, "repeat": 1, "retryLimit": 0,
                "model": runner.MODEL if live or conversation else None,
                "concurrency": 2, "parserProtocol": value("--parser-protocol"),
                "maxOutputTokens": 256, "maxOutputTokensOverride": 256},
            "providerMode": "live" if live else "offline", "mode": "live" if live else "offline",
            "experiment": {"sourceUnchangedAtEnd": True},
            "snapshotComparison": {"declaredSnapshotCommit": value("--snapshot-commit"),
                "businessSourceHashes": {key: digest for key, digest in hashes.items() if key.endswith(".py")},
                "businessSourcesUnchanged": True, "changedBusinessFiles": [], "businessSourceFilesWritten": False,
                "harnessHashes": harness_hashes, "evaluationLayer": layout["layer"],
                "actualConcurrency": 2 if conversation else 1, "freshStatefulReplay": conversation,
                "actualPriorTurnStateConsumed": conversation},
            "turns" if conversation else "cases": [row]}
        failure = state["failure"]
        if failure == "wrong_hash": report["dataset"]["sha256"] = "bad"
        elif failure == "wrong_protocol": report["configuration"]["parserProtocol"] = "typed"
        elif failure == "missing_rows": report["turns"] = []
        elif failure == "bad_pass": row["passed"] = "true"
        elif failure == "extra_repeat": row["repeat"] = 2
        elif failure == "wrong_source": report["snapshotComparison"]["businessSourceHashes"] = {}
        elif failure == "changed_business": (snapshot / "gmagent/resource.json").write_text('{"changed": true}')
        elif failure == "changed_harness": (root / HARNESS_FILES[0]).write_text("# changed")
        elif failure == "changed_gold": cases.write_text("{}")
        if failure != "no_report":
            output.write_text("{" if failure == "invalid_json" else json.dumps(report, ensure_ascii=False), encoding="utf-8")
        code = 2 if failure == "bad_exit" else 0 if good else 1
        if failure == "exit_disagrees": code = 0 if not good else 1
        return SimpleNamespace(returncode=code, stdout="not-persisted-sensitive-stdout", stderr="not-persisted-sensitive-stderr")

    monkeypatch.setattr(runner, "verify_export", verify_export)
    monkeypatch.setattr(runner.subprocess, "run", child)
    args = ["--candidate-commit", "abcdef12", "--snapshot-parent", str(parent), "--prefix", "test_pair"]
    return root, parent, state, args


def test_offline_runner_continues_complete_failed_reports_without_model_or_env(execution):
    root, _, state, args = execution
    assert runner.main(args) == 0
    assert len(state["calls"]) == 28
    assert all("--live" not in cmd and "--env-file" not in cmd for cmd in state["calls"])
    summary = json.loads((root / "reports/test_pair_completed.json").read_text())
    assert summary["allJobsMeasured"] and summary["productFailedJobs"] == 28
    assert summary["productAcceptance"] is False
    plan = json.loads((root / "reports/test_pair_plan.json").read_text())
    assert plan["schemaVersion"] == "participant-reviewed-matrix-plan/1"
    assert set(plan["sourceVersions"]) == {"baseline", "current"}
    assert plan["live"] is False and len(plan["plan"]) == 28
    assert all(event["status"] == "measured" for event in summary["completed"])
    for path in (root / "reports").iterdir():
        assert "not-persisted-sensitive" not in path.read_text(encoding="utf-8")


@pytest.mark.parametrize("live_args", [["--live"], ["--mode", "live"]])
def test_explicit_live_mode_uses_paired_primary_plan_and_passes_env_path_only(execution, live_args):
    root, _, state, args = execution
    env = root / "test.env"
    env.write_text("TEST_SECRET=do-not-persist-this-value")
    assert runner.main(args + live_args + ["--env-file", str(env)]) == 0
    assert len(state["calls"]) == 18
    assert all("--live" in cmd and "--env-file" in cmd for cmd in state["calls"])
    for path in (root / "reports").iterdir():
        assert "do-not-persist-this-value" not in path.read_text(encoding="utf-8")


@pytest.mark.parametrize("problem", ["no_report", "invalid_json", "wrong_hash", "wrong_protocol", "missing_rows",
                                     "bad_pass", "extra_repeat", "wrong_source", "changed_business", "changed_harness",
                                     "changed_gold", "bad_exit", "exit_disagrees"])
def test_harness_errors_are_recorded_and_stop_without_false_completion(execution, problem):
    root, _, state, args = execution
    state["failure"] = problem
    with pytest.raises((ValueError, RuntimeError)):
        runner.main(args)
    assert len(state["calls"]) == 1
    assert not (root / "reports/test_pair_completed.json").exists()
    events = [json.loads(line) for line in (root / "reports/test_pair_events.jsonl").read_text().splitlines()]
    assert len(events) == 1 and events[0]["harnessError"] is True
    assert events[0]["status"] == "harness_error" and events[0]["usageIfReportUnavailable"] == "unknown"


@pytest.mark.parametrize("suffix", ["_plan.json", "_events.jsonl", "_completed.json", "_core_r1_baseline_legacy.json"])
def test_existing_evidence_is_never_replaced(execution, suffix):
    root, _, state, args = execution
    path = root / "reports" / ("test_pair" + suffix)
    path.parent.mkdir()
    path.write_text("preserve history")
    with pytest.raises(SystemExit):
        runner.main(args)
    assert path.read_text() == "preserve history" and not state["calls"]


@pytest.mark.parametrize("extra", [["--live", "--mode", "offline"], ["--env-file", "some.env"],
                                    ["--prefix", "../escape"], ["--candidate-commit", "--unsafe"],
                                    ["--baseline-commit", "main"], ["--snapshot-parent", "C:/outside"]])
def test_invalid_scope_or_implicit_live_configuration_fails_before_execution(execution, extra):
    _, _, state, args = execution
    with pytest.raises(SystemExit):
        runner.main(args + extra)
    assert not state["calls"]


def test_no_harness_or_business_files_are_modified_by_successful_audit(execution):
    root, parent, _, args = execution
    tracked = [path for path in root.rglob("*") if path.is_file()]
    before = {path: path.read_bytes() for path in tracked}
    assert runner.main(args) == 0
    assert {path: path.read_bytes() for path in tracked} == before
    assert {path for path in root.rglob("*") if path.is_file() and path not in before} <= set((root / "reports").iterdir())


def test_manifest_business_check_detects_extra_file_but_ignores_bytecode(execution):
    _, parent, _, _ = execution
    snapshot = parent / "baseline"
    expected = {path.relative_to(snapshot).as_posix(): runner.digest(path)
                for path in (snapshot / "gmagent").rglob("*") if path.is_file()}
    cache = snapshot / "gmagent/__pycache__"
    cache.mkdir()
    (cache / "runtime.pyc").write_bytes(b"bytecode")
    runner.check_business(snapshot, expected)
    (snapshot / "gmagent/extra.json").write_text("{}")
    with pytest.raises(RuntimeError, match="business export changed"):
        runner.check_business(snapshot, expected)


def test_declared_unsupported_scenarios_remain_unmeasured_not_failing_rows():
    layout = {"rows": {"s:1": {"text": "test", "scenarioId": "s", "turn": 1}}, "scenarios": {"s": ["s:1"]}}
    report = {"passed": False, "summary": {}, "turns": [], "skippedScenarios": [{"id": "s", "reason": "unsupported"}]}
    assert runner.report_rows(report, layout) == []
    report["turns"] = [{"id": "s:1", "text": "test", "scenarioId": "s", "turn": 1, "repeat": 1, "passed": True}]
    with pytest.raises(ValueError, match="executed skipped"):
        runner.report_rows(report, layout)
