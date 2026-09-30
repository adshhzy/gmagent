"""Offline integration tests against synthetic fixtures, not a real user study.

Run the production Python projection and Node reading/layout helpers. Tests never
start the server, connect to the application database, or invoke an LLM.
"""

from __future__ import annotations

from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from gmagent.visualization.evaluation.dataset import DatasetError, load_dataset, validate_dataset
from gmagent.visualization.evaluation import runner

ROOT = Path(__file__).resolve().parents[1]
DATASET_PATH = ROOT / "visualization_eval" / "cases.json"
CLI = ROOT / "scripts" / "evaluate_visualization.py"


@pytest.fixture(scope="session")
def evaluation_dataset():
    dataset = load_dataset(DATASET_PATH)
    assert len(dataset["cases"]) == 8
    assert sum(len(case["checkpoints"]) for case in dataset["cases"]) == 16
    return dataset


def _contains_key(value, key):
    if isinstance(value, dict):
        return key in value or any(_contains_key(item, key) for item in value.values())
    if isinstance(value, list):
        return any(_contains_key(item, key) for item in value)
    return False


@pytest.fixture(scope="session")
def observed_dataset(evaluation_dataset):
    """One real full-batch execution shared by rescore and tampering tests."""
    before = deepcopy(evaluation_dataset)
    frontend_calls = []
    projection_calls = []
    actual_run = subprocess.run
    actual_project = runner.GroupStateGraphService.project

    def project_spy(service, snapshot, **kwargs):
        assert not _contains_key(snapshot, "gold")
        projection_calls.append(runner.fingerprint(snapshot))
        return actual_project(service, snapshot, **kwargs)

    def frontend_spy(command, **kwargs):
        payload = json.loads(kwargs["input"])
        assert len(payload) == 16
        assert all(set(item) == {"id", "graph"} for item in payload)
        assert not _contains_key(payload, "gold")
        assert not _contains_key(payload, "claimCoverage")
        frontend_calls.append(payload)
        return actual_run(command, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(runner.GroupStateGraphService, "project", project_spy)
        patch.setattr(runner.subprocess, "run", frontend_spy)
        observations = runner.observe_current(evaluation_dataset, code_root=ROOT)
    assert len(projection_calls) == 16
    assert len(frontend_calls) == 1
    assert evaluation_dataset == before
    return observations


@pytest.fixture(scope="session")
def evaluation_report(evaluation_dataset, observed_dataset):
    return runner.evaluate_observations(evaluation_dataset, observed_dataset)


def test_dataset_is_explicitly_draft_synthetic_and_checkpoints_are_unique(evaluation_dataset):
    before = deepcopy(evaluation_dataset)
    assert validate_dataset(evaluation_dataset) is evaluation_dataset
    assert evaluation_dataset == before
    assert evaluation_dataset["provenance"]["kind"] == "synthetic"
    assert evaluation_dataset["provenance"]["annotationStatus"] == "draft_requires_human_review"
    points = list(runner.checkpoints(evaluation_dataset))
    assert len({key for key, _, _ in points}) == 16
    assert all(point["gold"]["claimCoverage"] == "closed_world" for _, _, point in points)


def test_checkpoint_key_encoding_cannot_collide_when_ids_contain_slashes():
    dataset = {"cases": [
        {"id": "a/b", "checkpoints": [{"id": "c"}]},
        {"id": "a", "checkpoints": [{"id": "b/c"}]},
    ]}
    keys = [key for key, _, _ in runner.checkpoints(dataset)]
    assert len(set(keys)) == 2
    assert [json.loads(key) for key in keys] == [["a/b", "c"], ["a", "b/c"]]


def test_utf8_bom_dataset_loads_without_mutation(evaluation_dataset, tmp_path):
    path = tmp_path / "dataset.json"
    path.write_text(json.dumps(evaluation_dataset, ensure_ascii=False), encoding="utf-8-sig")
    assert load_dataset(path) == evaluation_dataset


@pytest.mark.parametrize("mutation,expected", [
    ("future_evidence", "absent/future/retracted"),
    ("withdrawn_evidence", "absent/future/retracted"),
    ("duplicate_evidence", "duplicate"),
    ("duplicate_ref", "record"),
    ("cross_workstream_ref", "record"),
    ("fact_foreign_evidence", "fact evidence"),
    ("as_of_future", "asOfMessageId"),
    ("broken_prefix", "prefix"),
    ("duplicate_case", "duplicate case"),
])
def test_dataset_rejects_temporal_and_identity_leaks(evaluation_dataset, mutation, expected):
    dataset = deepcopy(evaluation_dataset)
    first, second = dataset["cases"][0]["checkpoints"]
    work = first["gold"]["workstreams"][0]
    if mutation == "future_evidence":
        work["evidenceIds"].append(second["snapshot"]["messages"][-1]["id"])
    elif mutation == "withdrawn_evidence":
        first["snapshot"]["messages"][0]["metadata"] = {"lifecycleStatus": "withdrawn"}
    elif mutation == "duplicate_evidence":
        work["evidenceIds"].append(work["evidenceIds"][0])
    elif mutation == "duplicate_ref":
        work["recordRefs"].append(deepcopy(work["recordRefs"][0]))
    elif mutation == "cross_workstream_ref":
        first["gold"]["workstreams"][1]["recordRefs"].append(deepcopy(work["recordRefs"][0]))
    elif mutation == "fact_foreign_evidence":
        work["facts"][0]["evidenceIds"] = [first["snapshot"]["messages"][1]["id"]]
    elif mutation == "as_of_future":
        first["asOfMessageId"] = second["asOfMessageId"]
    elif mutation == "broken_prefix":
        second["snapshot"]["messages"][0]["id"] = "prefix-was-replaced"
    elif mutation == "duplicate_case":
        dataset["cases"][1]["id"] = dataset["cases"][0]["id"]
    with pytest.raises(DatasetError, match=expected):
        validate_dataset(dataset)


def test_gold_missing_from_recognition_is_valid_not_silently_dropped(evaluation_dataset):
    dataset = deepcopy(evaluation_dataset)
    point = dataset["cases"][0]["checkpoints"][0]
    missing_id = point["gold"]["workstreams"][0]["recordRefs"][0]["id"]
    point["snapshot"]["tasks"] = [task for task in point["snapshot"]["tasks"] if task["id"] != missing_id]
    assert validate_dataset(dataset) is dataset


def test_real_projection_report_exposes_gaps_and_no_invented_human_or_browser_results(
    evaluation_dataset, observed_dataset, evaluation_report,
):
    assert observed_dataset["datasetSha256"] == runner.fingerprint(evaluation_dataset)
    assert len(observed_dataset["items"]) == 16
    assert "web/workstream-brief.js" in observed_dataset["sourceHashes"]
    assert "web/workstream-layout.js" in observed_dataset["sourceHashes"]
    assert evaluation_report["caseCount"] == 8
    assert evaluation_report["checkpointCount"] == 16
    assert evaluation_report["readingStudy"]["status"] == "no_data"
    assert evaluation_report["browserPerformance"]["status"] == "no_data"
    assert evaluation_report["readingStudy"]["conditions"]["orbit"]["accuracy"]["value"] is None
    assert evaluation_report["thresholds"]["status"] == "not_configured"
    assert evaluation_report["metrics"]["critical_fact_coverage"]["value"] < 1
    assert evaluation_report["metrics"]["blocker_reason_coverage"]["value"] < 1
    assert any(point["failures"] for point in evaluation_report["checkpoints"])
    markdown = runner.markdown_report(evaluation_report)
    assert "no_data" in markdown
    assert "构造型测试集" in markdown
    assert "不是独立真实群聊准确率" in markdown


def test_rescore_is_deterministic_and_does_not_mutate_inputs(
    evaluation_dataset, observed_dataset, evaluation_report,
):
    dataset_before, observations_before = deepcopy(evaluation_dataset), deepcopy(observed_dataset)
    rescored = runner.evaluate_observations(evaluation_dataset, observed_dataset)
    assert rescored["metrics"] == evaluation_report["metrics"]
    assert rescored["cases"] == evaluation_report["cases"]
    assert rescored["checkpoints"] == evaluation_report["checkpoints"]
    assert evaluation_dataset == dataset_before
    assert observed_dataset == observations_before


@pytest.mark.parametrize("mutation,expected", [
    ("dataset_hash", "identity/hash"), ("dataset_id", "identity/hash"),
    ("schema", "identity/hash"), ("partial", "all checkpoints exactly once"),
    ("duplicate_item", "all checkpoints exactly once"),
    ("unknown_item", "all checkpoints exactly once"),
    ("group", "group identity"), ("token", "state token"),
    ("observation_id", "observation id"),
    ("scope", "all-scope"), ("representation", "all-scope"),
])
def test_rescore_rejects_tampered_identity_and_partial_bundles(
    evaluation_dataset, observed_dataset, mutation, expected,
):
    bundle = deepcopy(observed_dataset)
    if mutation == "dataset_hash":
        bundle["datasetSha256"] = "0" * 64
    elif mutation == "dataset_id":
        bundle["datasetId"] = "unrelated-dataset"
    elif mutation == "schema":
        bundle["schemaVersion"] = "unknown"
    elif mutation == "partial":
        bundle["items"].pop()
    elif mutation == "duplicate_item":
        bundle["items"][1] = deepcopy(bundle["items"][0])
    elif mutation == "unknown_item":
        bundle["items"][0]["id"] = "unrelated-checkpoint"
    elif mutation == "group":
        bundle["items"][0]["graph"]["groupKey"] = "unrelated-group"
    elif mutation == "token":
        bundle["items"][0]["graph"]["stateToken"] = "0" * 64
    elif mutation == "observation_id":
        bundle["items"][0]["observation"]["id"] = "unrelated-checkpoint"
    elif mutation == "scope":
        bundle["items"][0]["graph"]["scope"] = "active"
    elif mutation == "representation":
        bundle["items"][0]["graph"]["representation"] = "records"
    with pytest.raises(ValueError, match=expected):
        runner.evaluate_observations(evaluation_dataset, bundle)


def test_changed_gold_cannot_reuse_a_previous_observation_hash(evaluation_dataset, observed_dataset):
    dataset = deepcopy(evaluation_dataset)
    dataset["provenance"]["description"] += " A reviewed annotation revision."
    with pytest.raises(ValueError, match="identity/hash"):
        runner.evaluate_observations(dataset, observed_dataset)


@pytest.mark.parametrize("kind,expected", [
    ("partial", "incomplete batch"), ("duplicate", "duplicate or mismatched"),
    ("foreign", "duplicate or mismatched"), ("error", "Frontend observation failed"),
])
def test_frontend_batch_contract_is_checked(evaluation_dataset, observed_dataset, monkeypatch, kind, expected):
    rows = [deepcopy(item["observation"]) for item in observed_dataset["items"]]
    returncode, stderr = 0, ""
    if kind == "partial":
        rows.pop()
    elif kind == "duplicate":
        rows[1] = rows[0]
    elif kind == "foreign":
        rows[0]["id"] = "foreign-checkpoint"
    else:
        returncode, stderr = 1, "synthetic observer failure"
    monkeypatch.setattr(runner.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(
        returncode=returncode, stdout=json.dumps(rows), stderr=stderr,
    ))
    with pytest.raises((ValueError, RuntimeError), match=expected):
        runner.observe_current(evaluation_dataset, code_root=ROOT)


def test_mutating_projector_is_rejected(evaluation_dataset, monkeypatch):
    actual_project = runner.GroupStateGraphService.project

    def mutating_project(service, snapshot, **kwargs):
        graph = actual_project(service, snapshot, **kwargs)
        snapshot["group"]["displayName"] = "synthetic mutation bug"
        return graph

    monkeypatch.setattr(runner.GroupStateGraphService, "project", mutating_project)
    with pytest.raises(RuntimeError, match="mutated"):
        runner.observe_current(deepcopy(evaluation_dataset), code_root=ROOT)


def _cli(*args):
    return subprocess.run(
        [sys.executable, str(CLI), *map(str, args)], cwd=ROOT,
        capture_output=True, text=True, encoding="utf-8", timeout=60,
    )


def test_cli_validate_only_needs_no_node_and_creates_no_report_directory(tmp_path):
    output = tmp_path / "not-created"
    result = _cli("--validate-only", "--node", "intentionally-missing-node", "--output-dir", output)
    assert result.returncode == 0, result.stderr
    summary = json.loads(result.stdout)
    assert summary["status"] == "valid"
    assert summary["cases"] == 8
    assert summary["checkpoints"] == 16
    assert not output.exists()


def test_cli_runs_real_pipeline_then_rescores_without_node_and_refuses_overwrite(tmp_path):
    first = tmp_path / "first"
    result = _cli("--output-dir", first)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["readingStudy"] == "no_data"
    assert {path.name for path in first.iterdir()} == {"report.json", "report.md", "observations.json"}
    report = json.loads((first / "report.json").read_text(encoding="utf-8"))
    original_bytes = {path.name: path.read_bytes() for path in first.iterdir()}
    repeated = _cli("--output-dir", first, "--node", "intentionally-missing-node")
    assert repeated.returncode == 1
    assert "already exist" in repeated.stderr
    assert {path.name: path.read_bytes() for path in first.iterdir()} == original_bytes
    second = tmp_path / "rescored"
    rescored = _cli("--observations", first / "observations.json", "--output-dir", second,
                    "--node", "intentionally-missing-node")
    assert rescored.returncode == 0, rescored.stderr
    second_report = json.loads((second / "report.json").read_text(encoding="utf-8"))
    assert report["metrics"] == second_report["metrics"]
    assert (second / "observations.json").read_bytes() == original_bytes["observations.json"]


@pytest.mark.parametrize("minimum,status", [(1, "failed"), (10**9, "insufficient_data")])
def test_cli_threshold_gate_exits_two_and_preserves_report(
    observed_dataset, tmp_path, minimum, status,
):
    observations = tmp_path / "input-observations.json"
    observations.write_text(json.dumps(observed_dataset, ensure_ascii=False), encoding="utf-8")
    thresholds = tmp_path / "thresholds.json"
    thresholds.write_text(json.dumps({
        "critical_fact_coverage": {"target": 1.0, "minimumDenominator": minimum},
    }), encoding="utf-8")
    output = tmp_path / "gated"
    result = _cli("--observations", observations, "--thresholds", thresholds,
                  "--fail-on-threshold", "--output-dir", output)
    assert result.returncode == 2, result.stderr
    assert json.loads(result.stdout)["thresholdStatus"] == status
    assert (output / "report.json").is_file()
    assert (output / "report.md").is_file()


def test_cli_fail_on_threshold_requires_explicit_thresholds(tmp_path):
    output = tmp_path / "unused"
    result = _cli("--fail-on-threshold", "--output-dir", output)
    assert result.returncode == 2
    assert "requires --thresholds" in result.stderr
    assert not output.exists()


def test_package_import_does_not_initialize_server_or_open_database(tmp_path):
    guard = """
import sqlite3, socket, sys
def forbidden(*args, **kwargs):
    raise AssertionError('Evaluation import attempted a database/network connection')
sqlite3.connect = forbidden
socket.socket.connect = forbidden
from gmagent.visualization.evaluation import dataset, metrics, runner, study
assert 'server' not in sys.modules
assert study.evaluate_study(None)['status'] == 'no_data'
assert study.evaluate_performance(None)['status'] == 'no_data'
print('safe import')
"""
    environment = {**os.environ, "PYTHONPATH": str(ROOT),
                   "GM_AGENT_DB_PATH": str(tmp_path / "must-not-be-created.db"),
                   "GM_AGENT_ENV_FILE": str(tmp_path / "no-dotenv"),
                   "GM_AGENT_DATABASE_URL": ""}
    result = subprocess.run([sys.executable, "-c", guard], cwd=tmp_path, env=environment,
                            capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "safe import"
    assert not (tmp_path / "must-not-be-created.db").exists()
