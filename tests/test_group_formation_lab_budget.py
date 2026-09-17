import pytest

from scripts.run_group_formation_im_benchmark import environment, snapshot_product
from scripts.summarize_group_formation_im_benchmark import summarize


def test_lab_does_not_pin_obsolete_budget_or_inherit_private_runtime(monkeypatch, tmp_path):
    monkeypatch.setenv("GM_PARTICIPANT_OPERATION_MAX_OUTPUT_TOKENS", "256")
    env = environment(tmp_path / "run", "test-key", "test-auth")
    assert "GM_PARTICIPANT_OPERATION_MAX_OUTPUT_TOKENS" not in env
    assert env["GM_AGENT_MOCK_LLM"] == "false"


def test_lab_explicit_budget_control(tmp_path):
    env = environment(tmp_path / "run", "test-key", "test-auth", max_output_tokens=256)
    assert env["GM_PARTICIPANT_OPERATION_MAX_OUTPUT_TOKENS"] == "256"


@pytest.mark.parametrize("budget", [127, 1025])
def test_lab_rejects_out_of_contract_budget_before_creating_evidence(tmp_path, budget):
    output = tmp_path / "run"
    with pytest.raises(ValueError):
        environment(output, "test-key", "test-auth", max_output_tokens=budget)
    assert not output.exists()


def test_stage_summary_does_not_attribute_original_call_to_replay(tmp_path):
    import json
    output = tmp_path / "new"
    output.mkdir()
    state = {"disposition": "unhandled", "receipt": {"result": {}}, "deliveries": []}
    rows = [{"case": "same-id", "state": state, "observedMs": 5, "acceptanceMs": 1,
             "duplicate": True, "startedUnix": 20, "completedUnix": 21}]
    traces = [{"traceId": "same-id", "stage": "provider", "parentStage": "participant_parse",
               "timestamp": 10, "elapsedMs": 1000, "status": 200, "usage": {"prompt_tokens": 3, "completion_tokens": 2}},
              {"traceId": "same-id", "stage": "participant_parse", "timestamp": 10, "elapsedMs": 1001}]
    (output / "results.json").write_text(json.dumps(rows), encoding="utf8")
    (output / "timings.jsonl").write_text("\n".join(json.dumps(r) for r in traces), encoding="utf8")
    report = summarize(tmp_path)
    assert report["cases"][0]["modelCalls"] == 0
    assert report["cases"][0]["providerStages"] == []
    assert report["cases"][0]["stageObservations"] == []


def test_product_snapshot_uses_committed_bytes_not_working_copy(monkeypatch, tmp_path):
    import io
    import zipfile
    from scripts import run_group_formation_im_benchmark as runner
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("gmagent/example.py", "committed = True\n")
    calls = []

    def git(args, **kwargs):
        calls.append(args)
        return "a" * 40 if args[1] == "rev-parse" else archive.getvalue()

    monkeypatch.setattr(runner.subprocess, "check_output", git)
    destination = tmp_path / "source"
    assert snapshot_product(destination) == "a" * 40
    assert (destination / "gmagent/example.py").read_text() == "committed = True\n"
    assert calls[1] == ["git", "archive", "--format=zip", "a" * 40, "gmagent"]
