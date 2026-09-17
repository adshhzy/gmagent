"""GF33 evaluation-only budget and transport telemetry; no paid model calls."""
import asyncio
import copy
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from gmagent.openai_compatible_chat import StructuredOutputError
from scripts import evaluate_participant_conversations as conversations
from scripts import evaluate_participant_operations as operations


TEXT = "机器人就配一对吧"
OUTPUT = {"route": "related", "draft": 1, "ask": None, "ops": [
    {"op": "count", "target": "agent", "mode": "exact", "value": 2, "evidence": TEXT}]}
CASE = {"id": "gf33_budget", "category": "budget_telemetry", "fixture": "human", "text": TEXT,
        "expected": {"action": "edit", "fields": {"targetAgents": 2},
                     "allowedMutationFields": ["agentPolicy", "refreshAgents"], "mutationAllowed": True},
        "offlineOutput": OUTPUT}
SCENARIO = {"id": "gf33_budget", "category": "budget_telemetry", "fixture": "human",
            "turns": [{"text": TEXT, "expected": CASE["expected"], "offlineOutput": OUTPUT,
                       "stateExpected": {"targetAgents": 2}, "routeExpected": "handled"}]}


def run(kind, caller, **kwargs):
    if kind == "operations":
        report = asyncio.run(operations.evaluate_cases([copy.deepcopy(CASE)], live=True, caller=caller, **kwargs))
        return report, report["cases"][0]
    report = asyncio.run(conversations.evaluate_conversations(
        [copy.deepcopy(SCENARIO)], mode=kind, live=True, caller=caller, **kwargs))
    return report, report["turns"][0]


@pytest.mark.parametrize("kind", ["replay", "isolated", "operations"])
@pytest.mark.parametrize("budget", [256, 1024])
def test_explicit_budget_reaches_provider_and_report_without_changing_score(kind, budget):
    calls = []

    async def provider(payload, **options):
        calls.append(options)
        return options["parse_output"](json.dumps(OUTPUT)), {
            "provider": "synthetic", "finish_reason": "tool_calls", "max_output_tokens": budget,
            "usage": {"input_tokens": 40, "output_tokens": 20}}

    report, row = run(kind, provider, max_output_tokens=budget)
    assert report["passed"] and row["passed"]
    assert len(calls) == 1 and calls[0]["max_output_tokens"] == budget
    assert calls[0]["retry_limit"] == 0
    assert row["actualMaxOutputTokens"] == budget
    assert row["finishReason"] == "tool_calls"
    assert row["providerOutputTruncated"] is False
    assert row["rawOutputKnown"] is True and row["rawOutputTruncated"] is False
    assert row["inputTokens"] == 40 and row["outputTokens"] == 20
    assert report["configuration"].get("maxOutputTokens", report["configuration"].get("maxOutputTokensOverride")) == budget


@pytest.mark.parametrize("kind", ["replay", "isolated", "operations"])
def test_default_budget_is_1024(kind):
    async def provider(payload, **options):
        assert options["max_output_tokens"] == 1024
        return options["parse_output"](json.dumps(OUTPUT)), {}

    report, _ = run(kind, provider)
    assert report["passed"]


@pytest.mark.parametrize("kind", ["replay", "isolated", "operations"])
def test_provider_truncation_before_parse_preserves_real_raw_usage_and_failure(kind):
    raw = '{"route":"related","ops":['

    async def provider(payload, **options):
        exc = StructuredOutputError("SENSITIVE-PROVIDER-MESSAGE", category="output_truncated",
            response_meta={"finish_reason": "length", "output_truncated": True, "max_output_tokens": 1024,
                           "usage": {"input_tokens": 91, "output_tokens": 1024}}, output_text=raw)
        # Simulate a wrapper whose synthetic placeholder must not overwrite the actual response.
        exc.planner_meta = {"usage": {"input_tokens": 0, "output_tokens": 0}, "provider": "synthetic"}
        raise exc

    report, row = run(kind, provider)
    assert not report["passed"]
    assert row.get("semanticError", row.get("errorCategory")) == "output_truncated"
    assert row["failureCategory"] == "output_truncated"
    assert row["finishReason"] == "length" and row["providerOutputTruncated"] is True
    assert row["rawOutput"] == raw and row["rawOutputKnown"] is True
    assert row["rawOutputTruncated"] is False and row["parseCallbackCalled"] is False
    assert row["inputTokens"] == 91 and row["outputTokens"] == 1024 and row["usageAvailable"] is True
    assert row["schemaValid"] is None  # The provider deliberately did not invoke the parser.
    assert "SENSITIVE-PROVIDER-MESSAGE" not in json.dumps(report)
    if kind == "replay":
        attempt = row["semanticAttemptRecords"][0]
        assert attempt["providerOutputTruncated"] and attempt["outputTokens"] == 1024


@pytest.mark.parametrize("kind", ["replay", "operations"])
def test_legacy_exception_without_raw_keeps_usage_but_never_invents_raw(kind):
    async def provider(payload, **options):
        exc = StructuredOutputError("not persisted", category="output_truncated",
            response_meta={"finish_reason": "length", "usage": {"prompt_tokens": 11, "completion_tokens": 256}},
            output_text="partial synthetic payload")
        del exc.output_text  # Older provider exception protocol had only length/hash/excerpt.
        raise exc

    _, row = run(kind, provider)
    assert row["rawOutputKnown"] is False and row["rawOutput"] is None
    assert row["outputTokens"] == 256 and row["inputTokens"] == 11
    assert row["outputCharacters"] == len("partial synthetic payload")
    assert row["rawOutputSha256"]


@pytest.mark.parametrize("kind", ["replay", "isolated", "operations"])
def test_timeout_usage_remains_unknown_and_is_not_zero_cost(kind):
    async def provider(payload, **options):
        exc = TimeoutError("not persisted")
        exc.planner_meta = {"usage": {"input_tokens": 0, "output_tokens": 0, "raw": {}}}
        raise exc

    report, row = run(kind, provider)
    assert not report["passed"]
    assert row.get("semanticError", row.get("errorCategory")) == "timeout"
    assert row["inputTokens"] is None and row["outputTokens"] is None and row["usageAvailable"] is False
    assert row["rawOutputKnown"] is False and row["finishReason"] is None
    assert row["providerOutputTruncated"] is None


@pytest.mark.parametrize("meta,expected", [
    ({"usage": {}}, (None, None, False)),
    ({"usage": {"input_tokens": 0, "output_tokens": 0, "raw": {}}}, (None, None, False)),
    ({"usage": {"input_tokens": 10, "output_tokens": 0, "raw": {"prompt_tokens": 10}}}, (10, None, False)),
    ({"usage": {"input_tokens": 0, "output_tokens": 0}}, (0, 0, True)),
])
def test_usage_does_not_promote_normalizer_placeholders_to_observations(meta, expected):
    result = operations.extract_usage(meta)
    assert (result["inputTokens"], result["outputTokens"], result["usageAvailable"]) == expected


@pytest.mark.parametrize("kind", ["replay", "operations"])
def test_report_clipping_is_distinct_from_provider_truncation(kind):
    raw = json.dumps(OUTPUT) + ' ' * 3100

    async def provider(payload, **options):
        return options["parse_output"](raw), {"finish_reason": "tool_calls", "usage": {"input_tokens": 40, "output_tokens": 20}}

    report, row = run(kind, provider)
    assert report["passed"]
    assert row["rawOutputTruncated"] is True and len(row["rawOutput"]) == 3000
    assert row["providerOutputTruncated"] is False and row["rawOutputKnown"] is True


@pytest.mark.parametrize("budget", [0, 127, 1025, True, 256.5])
def test_budget_cannot_be_silently_clamped_or_misreported(budget):
    with pytest.raises(ValueError, match="max_output_tokens"):
        asyncio.run(conversations.evaluate_conversations([SCENARIO], max_output_tokens=budget))


def test_conversation_cli_forwards_budget(monkeypatch, capsys):
    calls = []
    async def fake(scenarios, **kwargs):
        calls.append(kwargs)
        return {"passed": True, "summary": {}}
    monkeypatch.setattr(conversations, "load_scenarios", lambda *a, **k: ({"scenarios": [SCENARIO]}, [SCENARIO]))
    monkeypatch.setattr(conversations, "evaluate_conversations", fake)
    assert conversations.main(["--max-output-tokens", "512"]) == 0
    assert calls[0]["max_output_tokens"] == 512
    capsys.readouterr()


def test_snapshot_cli_exposes_budget_and_rejects_invalid_budget(capsys):
    from scripts.run_participant_reviewed_snapshot import main
    with pytest.raises(SystemExit) as result:
        main(["--help"])
    assert result.value.code == 0 and "--max-output-tokens" in capsys.readouterr().out
    with pytest.raises(SystemExit) as result:
        main(["--snapshot-root", ".", "--harness-root", ".", "--cases", "missing", "--output", "missing",
              "--max-output-tokens", "0"])
    assert result.value.code == 2


@pytest.mark.parametrize("with_file", [False, True])
def test_snapshot_credentials_do_not_load_business_settings_or_write_io_logs(tmp_path, monkeypatch, capsys, with_file):
    from gmagent.llm_io_logging import emit_llm_io
    from scripts.run_participant_reviewed_snapshot import configure_evaluation_environment
    log = tmp_path / "must-not-write.jsonl"
    monkeypatch.setenv("GM_AGENT_LLM_IO_MODE", "full")
    monkeypatch.setenv("GM_AGENT_LLM_IO_LOG", str(log))
    monkeypatch.setenv("GM_GROUP_PROVISIONING_MODE", "preserve-existing")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "existing-synthetic-key")
    monkeypatch.delenv("DEEPSEEK_BASE_URL", raising=False)
    monkeypatch.delenv("GF33_UNRELATED_SETTING", raising=False)
    # Register restorations for helper writes as well as explicitly patched values.
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "")
    monkeypatch.delenv("DEEPSEEK_BASE_URL")
    env_file = tmp_path / "provider.env"
    env_file.write_text("DEEPSEEK_API_KEY=never-print-synthetic-key\nDEEPSEEK_BASE_URL=https://synthetic.invalid\n"
                        "GM_AGENT_LLM_IO_MODE=full\nGM_AGENT_LLM_IO_LOG=" + str(log) + "\n"
                        "GM_GROUP_PROVISIONING_MODE=real\nGF33_UNRELATED_SETTING=must-not-load\n", encoding="utf-8")
    configure_evaluation_environment(env_file if with_file else None)
    assert os.environ["DEEPSEEK_API_KEY"] == "existing-synthetic-key"
    assert os.environ.get("DEEPSEEK_BASE_URL") == ("https://synthetic.invalid" if with_file else None)
    assert os.environ["GM_GROUP_PROVISIONING_MODE"] == "preserve-existing"
    assert "GF33_UNRELATED_SETTING" not in os.environ
    assert os.environ["GM_AGENT_LLM_IO_MODE"] == "off" and "GM_AGENT_LLM_IO_LOG" not in os.environ
    emit_llm_io(phase="synthetic-eval", provider="synthetic", model="synthetic", request_body={"data": "synthetic"},
                response_body={}, duration_ms=1, status=200)
    assert not log.exists()
    assert "synthetic-key" not in capsys.readouterr().out


@pytest.mark.parametrize("kind", ["replay", "operations"])
@pytest.mark.parametrize("outcome", ["success", "truncation", "timeout"])
def test_evaluator_real_provider_chain_sends_budget_on_mock_wire(monkeypatch, kind, outcome):
    import httpx
    from gmagent.structured_llm import run_structured_skill
    requests = []
    original_client = httpx.AsyncClient

    def handle(request):
        body = json.loads(request.content)
        requests.append(body)
        if outcome == "timeout":
            raise httpx.ReadTimeout("synthetic transport timeout", request=request)
        raw = json.dumps(OUTPUT) if outcome == "success" else '{"route":'
        return httpx.Response(200, json={"id": "synthetic-only-response", "choices": [{
            "message": {"tool_calls": [{"type": "function", "function": {
                "name": "emit_participant_operations", "arguments": raw}}]},
            "finish_reason": "length" if outcome == "truncation" else "tool_calls"}],
            "usage": {"prompt_tokens": 50, "completion_tokens": 1024 if outcome == "truncation" else 20}})

    monkeypatch.setenv("DEEPSEEK_API_KEY", "synthetic-test-key")
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "https://test.invalid")
    monkeypatch.setenv("GM_AGENT_MOCK_LLM", "0")
    monkeypatch.setenv("GM_AGENT_LLM_IO_MODE", "off")
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original_client(
        transport=httpx.MockTransport(handle), **kwargs))
    report, row = run(kind, run_structured_skill, model="deepseek:deepseek-v4-flash", max_output_tokens=1024)
    assert len(requests) == 1 and requests[0]["max_tokens"] == 1024
    if outcome == "success":
        assert report["passed"] and row["actualMaxOutputTokens"] == 1024
    elif outcome == "truncation":
        assert not report["passed"] and row["outputTokens"] == 1024
        assert row["providerOutputTruncated"] is True and row["parseCallbackCalled"] is False
        assert row.get("semanticError", row.get("errorCategory")) == "output_truncated"
    else:
        assert not report["passed"] and row["usageAvailable"] is False
        assert row["outputTokens"] is None and row.get("semanticError", row.get("errorCategory")) == "timeout"


@pytest.mark.parametrize("dataset_kind", ["conversations", "operations"])
@pytest.mark.parametrize("budget", [None, 256, 1024])
def test_snapshot_cli_forwards_budget_to_both_evaluators_in_fresh_process(tmp_path, dataset_kind, budget):
    from scripts.run_participant_reviewed_snapshot import DIAGNOSTIC_FILE, HARNESS_FILES
    root = tmp_path / "synthetic-delivery"
    evaluator = '''import json
from pathlib import Path
def load_scenarios(path, **kwargs):
    dataset = json.loads(Path(path).read_text())
    return dataset, dataset['scenarios']
def load_cases(path, **kwargs):
    dataset = json.loads(Path(path).read_text())
    return dataset, dataset['cases']
async def evaluate_conversations(items, **kwargs):
    return {'passed': True, 'summary': {'receivedBudget': kwargs['max_output_tokens']}}
evaluate_cases = evaluate_conversations
'''
    for relative in (*HARNESS_FILES, DIAGNOSTIC_FILE, 'gmagent/__init__.py',
                     'gmagent/group_formation/__init__.py', 'gmagent/group_formation/participants.py',
                     'scripts/__init__.py'):
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('# synthetic fixture\n', encoding='utf-8')
    for name in ('evaluate_participant_conversations.py', 'evaluate_participant_operations.py'):
        (root / 'scripts' / name).write_text(evaluator, encoding='utf-8')
    (root / 'scripts/participant_gold_revision.py').write_text(
        'import json\nfrom pathlib import Path\ndef load_gold_dataset(path):\n    return json.loads(Path(path).read_text())\n', encoding='utf-8')
    cases = root / 'group_formation_eval/synthetic.json'
    cases.parent.mkdir()
    cases.write_text(json.dumps({'schemaVersion': f'participant-{dataset_kind}-eval/1',
                                 'scenarios': [{'id': 'synthetic'}], 'cases': [{'id': 'synthetic'}]}), encoding='utf-8')
    output = root / 'reports/new.json'
    command = [sys.executable, str(Path(__file__).resolve().parents[1] / 'scripts/run_participant_reviewed_snapshot.py'),
               '--snapshot-root', str(root), '--harness-root', str(root), '--cases', str(cases), '--output', str(output)]
    if budget is not None:
        command += ['--max-output-tokens', str(budget)]
    result = subprocess.run(command, cwd=root, capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr
    report = json.loads(output.read_text(encoding='utf-8'))
    assert report['summary']['receivedBudget'] == (1024 if budget is None else budget)
    assert report['snapshotComparison']['businessSourcesUnchanged'] is True
