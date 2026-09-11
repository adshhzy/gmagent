"""Reporting changes are additive and never change acceptance thresholds."""
from __future__ import annotations

import asyncio
import io
import json
from pathlib import Path

import pytest

from gmagent.group_formation.directory import JsonAgentDirectory
from gmagent.group_formation.evaluation_quality import QUALITY_THRESHOLDS
from gmagent.group_formation.replay_evaluation import evaluate_group_formation_replays
from gmagent.group_formation.service import GroupFormationService
from gmagent.integration_store import IntegrationStore
from scripts.evaluate_group_formation import main, print_report


ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize("label", [None, "stage7"])
def test_cli_experiment_label_is_explicit_and_does_not_change_quality_policy(tmp_path, monkeypatch, capsys, label):
    output = tmp_path / "report.json"
    arguments = ["evaluate", "--multi-turn", "--force-mock", "--limit", "1", "--output", str(output)]
    if label:
        arguments.extend(["--experiment-version", label])
    monkeypatch.setattr("sys.argv", arguments)
    try:
        main()
    except SystemExit as error:
        assert error.code == 1  # Failed gates still write an honest report.
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["experiment"]["experimentVersion"] == (label or "stage6")
    assert report["thresholds"] == QUALITY_THRESHOLDS
    assert report["releaseEvidencePassed"] is False
    assert report["productionReadinessEvidence"] is False
    assert report["measurements"]["realLLMInvocationCount"] == 0
    capsys.readouterr()


def test_replay_includes_safe_service_reason_without_claiming_model_evidence(tmp_path):
    store = IntegrationStore(tmp_path / "replay.sqlite3")
    service = GroupFormationService(JsonAgentDirectory(ROOT / "agent_directory/agents.json"), store)
    cases = [{"id": "public-unbound", "category": "boundary", "turns": [
        {"action": "create", "text": "帮我建群分析经营数据", "expect": {}},
        {"action": "feedback", "text": "把他固定下来。", "expect": {
            "kind": "clarification", "unchanged": True, "requireNoLLM": True,
        }},
        {"action": "feedback", "text": "各自负责什么？", "expect": {
            "kind": "explanation", "unchanged": True,
        }},
    ]}]
    try:
        report = asyncio.run(evaluate_group_formation_replays(service, cases, force_mock=True))
    finally:
        store.close()
    turn = report["diagnostics"][0]["turns"][1]
    assert turn["passed"] is True
    assert turn["feedbackDecisionReason"] == "unbound_member_reference"
    assert turn["interpreterCalls"] == []
    assert report["productionReadinessEvidence"] is False


@pytest.mark.parametrize("encoding", ["gbk", "ascii", "utf-8"])
def test_console_encoding_cannot_lose_completed_report_or_corrupt_json(monkeypatch, encoding):
    result = {"passed": False, "amountSymbol": "¥", "unicode": "中文😀", "caseCount": 180}
    buffer = io.BytesIO()
    stream = io.TextIOWrapper(buffer, encoding=encoding, write_through=True)
    with monkeypatch.context() as patch:
        patch.setattr("sys.stdout", stream)
        print_report(result, json.dumps(result, ensure_ascii=False))
    assert json.loads(buffer.getvalue().decode(encoding)) == result
