"""Resume keeps measured evidence immutable and incompatible jobs unmeasured."""
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import resume_participant_reviewed_matrix as resume


def report_for(job, plan):
    source = plan["sourceVersions"][job["label"]]
    report = {
        "schemaVersion": "participant-conversations-evaluation/1", "mode": "replay", "providerMode": "live",
        "configuration": {"model": plan["model"], "timeoutSeconds": plan["timeoutSeconds"],
            "maxOutputTokens": plan["maxOutputTokens"], "retryLimit": 0, "repeat": 1,
            "parserProtocol": job["protocol"], "concurrency": 2, "realRecommender": False},
        "dataset": {"sha256": job["goldSha256"]},
        "snapshotComparison": {
            "declaredSnapshotCommit": source["commit"],
            "businessSourceHashes": {k: v for k, v in source["sourceHashes"].items() if k.endswith(".py")},
            "businessSourcesUnchanged": True,
            "actualConcurrency": 2, "evaluationLayer": "continuous_stateful_replay",
            "freshStatefulReplay": True, "actualPriorTurnStateConsumed": True,
        },
        "experiment": {"sourceUnchangedAtEnd": True},
        "turns": [{"id": "synthetic-failure", "passed": False}],
        "passed": False,
    }
    if job["file"].startswith("participant_"):
        report.update(schemaVersion="participant-operations-evaluation/1", mode="live",
                      evaluationScope="isolated_operation_parser")
        report.pop("providerMode")
        report["configuration"] = {"model": plan["model"], "timeoutSeconds": plan["timeoutSeconds"],
            "maxOutputTokensOverride": plan["maxOutputTokens"], "retryLimit": 0, "repeat": 1,
            "defaultMaxOutputTokens": 256, "longCaseMaxOutputTokens": 512}
        report["snapshotComparison"].update(actualConcurrency=1, evaluationLayer="isolated_operation_compiler",
                                            freshStatefulReplay=False, actualPriorTurnStateConsumed=False)
        report["cases"] = report.pop("turns")
    return report


@pytest.fixture
def layout(tmp_path, monkeypatch):
    root = tmp_path / "delivery"
    for name in ("reports", "scripts", "group_formation_eval", ".tmp/snapshots/current"):
        (root / name).mkdir(parents=True)
    wrapper = root / "scripts/run_participant_reviewed_snapshot.py"
    wrapper.write_text("# pinned test-only wrapper\n", encoding="utf-8")
    golden = root / "group_formation_eval/reviewed.json"
    golden.write_text("{}", encoding="utf-8")
    jobs = [dict(sequence=i, label="current", suite=f"suite_{i}",
                 file="reviewed.json", output=f"job_{i}.json", protocol="legacy",
                 goldSha256=resume.digest(golden)) for i in (1, 2, 3)]
    plan = {
        "live": True, "wrapperSha256": resume.digest(wrapper),
        "model": "synthetic:test-no-network", "timeoutSeconds": 3, "maxOutputTokens": 256, "plan": jobs,
        "sourceVersions": {"current": {"commit": "f" * 40,
            "sourceHashes": {"gmagent/__init__.py": "a" * 64,
                             "gmagent/group_formation/participants.py": "b" * 64,
                             "gmagent/public.json": "c" * 64}}},
    }
    plan_path = root / "reports/audit_plan.json"
    plan_path.write_text(json.dumps(plan), encoding="utf-8")
    existing = root / "reports/job_1.json"
    existing.write_text(json.dumps(report_for(jobs[0], plan)), encoding="utf-8")
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        output = Path(command[command.index("--output") + 1])
        job = next(j for j in jobs if j["output"] == output.name)
        assert not output.exists(), "the resume must never rerun measured jobs"
        assert job["sequence"] != 2, "the incompatible job must stay unmeasured"
        output.write_text(json.dumps(report_for(job, plan)), encoding="utf-8")
        return SimpleNamespace(returncode=1)

    monkeypatch.setattr(resume, "ROOT", root)
    monkeypatch.setattr(resume, "verify_export", lambda *args: deepcopy(plan["sourceVersions"]["current"]))
    monkeypatch.setattr(resume.subprocess, "run", run)
    argv = ["--plan", str(plan_path), "--snapshot-parent", str(root / ".tmp/snapshots"),
            "--env-file", str(root / "test-unused.env"), "--live",
            "--unavailable-sequence", "2", "--unavailable-reason", "old fixture rejects new source field"]
    return SimpleNamespace(root=root, plan=plan, jobs=jobs, plan_path=plan_path,
                           existing=existing, calls=calls, argv=argv)


def test_completed_report_accepts_measured_failure_with_exact_provenance(layout):
    report = report_for(layout.jobs[0], layout.plan)
    assert report["passed"] is False
    assert resume.completed_report_matches(report, layout.jobs[0], layout.plan)


@pytest.mark.parametrize("field,value", [
    ("gold", "wrong-gold"), ("commit", "e" * 40),
    ("source", {"gmagent/__init__.py": "different"}),
    ("business_unchanged", False), ("harness_unchanged", False),
])
def test_completed_report_rejects_wrong_gold_commit_source_or_changed_execution(layout, field, value):
    report = report_for(layout.jobs[0], layout.plan)
    if field == "gold":
        report["dataset"]["sha256"] = value
    elif field == "commit":
        report["snapshotComparison"]["declaredSnapshotCommit"] = value
    elif field == "source":
        report["snapshotComparison"]["businessSourceHashes"] = value
    elif field == "business_unchanged":
        report["snapshotComparison"]["businessSourcesUnchanged"] = value
    else:
        report["experiment"]["sourceUnchangedAtEnd"] = value
    assert not resume.completed_report_matches(report, layout.jobs[0], layout.plan)


def test_completed_report_missing_provenance_is_not_success(layout):
    assert not resume.completed_report_matches({}, layout.jobs[0], layout.plan)
    report = report_for(layout.jobs[0], layout.plan)
    report["snapshotComparison"]["businessSourceHashes"]["gmagent/extra.py"] = "d" * 64
    assert not resume.completed_report_matches(report, layout.jobs[0], layout.plan)


def test_resume_preserves_existing_and_original_plan_skips_unknown_and_does_not_claim_acceptance(layout):
    before_report = layout.existing.read_bytes()
    before_plan = layout.plan_path.read_bytes()
    assert resume.main(layout.argv) == 0
    assert len(layout.calls) == 1
    assert layout.calls[0][layout.calls[0].index("--output") + 1].endswith("job_3.json")
    assert layout.existing.read_bytes() == before_report
    assert layout.plan_path.read_bytes() == before_plan
    assert not (layout.root / "reports/job_2.json").exists()
    record = json.loads((layout.root / "reports/audit_resume_plan.json").read_text())
    assert record["unavailableJobs"][0]["score"] is None
    assert record["unavailableJobs"][0]["status"] == "unmeasured_incompatible_fixture"
    assert "unknown" in record["unavailableJobs"][0]["originalAbortedJobUsage"]
    completion = json.loads((layout.root / "reports/audit_resumed_completion.json").read_text())
    assert completion["plannedJobs"] == 3
    assert completion["measuredJobs"] == 2
    assert completion["resumedJobs"] == 1
    assert completion["allMeasurableJobsFinished"] is True
    assert completion["allOriginalJobsMeasured"] is False
    assert completion["productAcceptance"] is False
    events = [json.loads(line) for line in (layout.root / "reports/audit_resume_events.jsonl").read_text().splitlines()]
    assert len(events) == 1 and events[0]["sequence"] == 3
    assert events[0]["passed"] == 0 and events[0]["returncode"] == 1


def test_cannot_label_already_measured_job_as_unavailable(layout):
    before = layout.existing.read_bytes()
    args = list(layout.argv)
    args[args.index("--unavailable-sequence") + 1] = "1"
    with pytest.raises(SystemExit) as error:
        resume.main(args)
    assert error.value.code == 2
    assert layout.calls == []
    assert layout.existing.read_bytes() == before
    assert not (layout.root / "reports/audit_resume_plan.json").exists()


@pytest.mark.parametrize("filename", ["audit_resume_plan.json", "audit_resume_events.jsonl", "audit_resumed_completion.json"])
def test_resume_refuses_to_overwrite_any_continuation_evidence(layout, filename):
    evidence = layout.root / "reports" / filename
    evidence.write_bytes(b"immutable evidence\n")
    with pytest.raises(SystemExit) as error:
        resume.main(layout.argv)
    assert error.value.code == 2
    assert evidence.read_bytes() == b"immutable evidence\n"
    assert layout.calls == []


def test_existing_result_with_wrong_gold_blocks_resume_without_replacing_it(layout):
    report = report_for(layout.jobs[0], layout.plan)
    report["dataset"]["sha256"] = "wrong"
    layout.existing.write_text(json.dumps(report), encoding="utf-8")
    before = layout.existing.read_bytes()
    with pytest.raises(SystemExit) as error:
        resume.main(layout.argv)
    assert error.value.code == 2
    assert layout.existing.read_bytes() == before
    assert layout.calls == []


def test_source_export_change_since_original_plan_blocks_resume(layout, monkeypatch):
    monkeypatch.setattr(resume, "verify_export", lambda *args: {"sourceHashes": {"changed.py": "x"}})
    with pytest.raises(SystemExit) as error:
        resume.main(layout.argv)
    assert error.value.code == 2
    assert layout.calls == []


def test_no_implicit_live_execution(layout):
    args = [value for value in layout.argv if value != "--live"]
    with pytest.raises(SystemExit) as error:
        resume.main(args)
    assert error.value.code == 2
    assert layout.calls == []


@pytest.mark.parametrize("operations", [False, True])
@pytest.mark.parametrize("key,value", [
    ("model", "wrong:model"), ("timeoutSeconds", 8), ("timeoutSeconds", True),
    ("repeat", 3), ("repeat", True), ("retryLimit", 1), ("retryLimit", False),
])
def test_rejects_mismatched_common_execution_configuration(layout, operations, key, value):
    job = {**layout.jobs[0], "file": "participant_operations.json" if operations else "conversations.json"}
    report = report_for(job, layout.plan)
    report["configuration"][key] = value
    assert not resume.completed_report_matches(report, job, layout.plan)


@pytest.mark.parametrize("protocol", ["legacy", "typed", "typed_repair"])
def test_conversation_accepts_only_the_scheduled_protocol(layout, protocol):
    job = {**layout.jobs[0], "protocol": protocol}
    report = report_for(job, layout.plan)
    assert resume.completed_report_matches(report, job, layout.plan)
    report["configuration"]["parserProtocol"] = "legacy" if protocol != "legacy" else "typed_repair"
    assert not resume.completed_report_matches(report, job, layout.plan)


@pytest.mark.parametrize("key,value", [
    ("maxOutputTokens", 512), ("concurrency", 1), ("concurrency", True), ("realRecommender", True),
])
def test_conversation_rejects_different_budget_concurrency_or_recommender(layout, key, value):
    report = report_for(layout.jobs[0], layout.plan)
    report["configuration"][key] = value
    assert not resume.completed_report_matches(report, layout.jobs[0], layout.plan)


def test_operations_require_legacy_serial_isolated_scope_with_explicit_token_override(layout):
    job = {**layout.jobs[0], "file": "participant_operations_cases_20260915_reviewed_v1.json", "protocol": "legacy"}
    report = report_for(job, layout.plan)
    assert resume.completed_report_matches(report, job, layout.plan)
    assert not resume.completed_report_matches(report, {**job, "protocol": "typed_repair"}, layout.plan)
    for key, value in (("maxOutputTokensOverride", 512), ("parserProtocol", "typed_repair")):
        wrong = deepcopy(report)
        wrong["configuration"][key] = value
        assert not resume.completed_report_matches(wrong, job, layout.plan)
    missing = deepcopy(report)
    missing["configuration"].pop("maxOutputTokensOverride")
    assert not resume.completed_report_matches(missing, job, layout.plan)


@pytest.mark.parametrize("operations", [False, True])
@pytest.mark.parametrize("key", ["actualConcurrency", "evaluationLayer", "freshStatefulReplay", "actualPriorTurnStateConsumed"])
def test_rejects_wrong_or_missing_execution_layer_evidence(layout, operations, key):
    job = {**layout.jobs[0], "file": "participant_operations.json" if operations else "conversations.json"}
    report = report_for(job, layout.plan)
    wrong = deepcopy(report)
    wrong["snapshotComparison"][key] = None
    assert not resume.completed_report_matches(wrong, job, layout.plan)
    if key == "actualConcurrency":
        report["snapshotComparison"][key] = 2 if operations else 1
        assert not resume.completed_report_matches(report, job, layout.plan)


@pytest.mark.parametrize("key", ["model", "timeoutSeconds", "maxOutputTokens"])
def test_missing_plan_budget_is_not_wildcard(layout, key):
    report = report_for(layout.jobs[0], layout.plan)
    plan = deepcopy(layout.plan)
    plan.pop(key)
    assert not resume.completed_report_matches(report, layout.jobs[0], plan)
