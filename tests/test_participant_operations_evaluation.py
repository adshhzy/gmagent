"""Operation evaluation contracts: fixtures, safety arithmetic, no live calls."""
from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path

import pytest

from scripts.evaluate_participant_operations import (
    DEFAULT_CASES, evaluate_cases, extract_usage, fixture_context, load_cases,
    main, percentile, score_edit, summarize,
)


def by_id(identifier):
    return load_cases(case_ids=[identifier])[1][0]


def test_dataset_covers_reported_nine_utterances_and_safety_categories():
    dataset, cases = load_cases()
    assert len(cases) >= 36
    assert len({case["id"] for case in cases}) == len(cases)
    assert [case["text"] for case in cases[:9]] == [
        "帮忙建一个群", "做LLM自进化技术分析洞察的", "请给我推荐合适的Agent",
        "拉上黄挺和查勇", "Agent的数目增加到4个", "Agent的数目上限改为4",
        "Agent上限改为4", "选方案03，建群吧", "选择第3个Agent方案",
    ]
    assert {"counts", "count_delta", "partial_answer", "recommendation_modes", "readonly", "identity",
            "selection", "multi_draft", "lifecycle", "interruption", "safety", "long_output"} <= {
                case["category"] for case in cases}
    assert dataset["split"] == "development"
    assert sum(case.get("maxOutputTokens") == 512 for case in cases) >= 2


def test_offline_all_fixtures_validate_without_network_service_or_database(monkeypatch):
    import gmagent.structured_llm as llm
    from gmagent.group_formation.participants import ParticipantFormationService
    from gmagent.integration_store import IntegrationStore

    def forbidden(*args, **kwargs):
        raise AssertionError("offline evaluation cannot call an LLM, service, or database")

    monkeypatch.setattr(llm, "run_structured_skill", forbidden)
    monkeypatch.setattr(ParticipantFormationService, "__init__", forbidden)
    monkeypatch.setattr(IntegrationStore, "__init__", forbidden)
    _, cases = load_cases()
    report = asyncio.run(evaluate_cases(cases))
    assert report["passed"], [(row["id"], row.get("mismatches"), row.get("errorCategory"))
                              for row in report["cases"] if not row["passed"]]
    assert report["summary"]["passed"] == len(cases)
    assert report["evaluationScope"] == "curated_output_compiler_contract"
    assert report["summary"]["languageAccuracy"] is None
    assert report["summary"]["tokenUsage"]["inputTokens"] is None
    assert all(not row["llmCalled"] and row["inputDraftsUnchanged"] for row in report["cases"])
    assert report["productionReadinessEvidence"] is False
    experiment = report["experiment"]
    assert experiment["sourceUnchangedAtEnd"] is True
    for field in ("promptSha256", "schemaSha256", "protocolModuleSha256", "evaluationScriptSha256"):
        assert len(experiment[field]) == 64
    assert experiment["promptCharacters"] > 0 and experiment["schemaCharacters"] > 0
    assert report["configuration"]["defaultMaxOutputTokens"] == 1024  # GF33; frozen case fields remain unchanged.


def test_selection_and_limit_semantics_are_distinct_in_gold():
    exact = by_id("latest_05_exact_agent")["expected"]["fields"]
    maximum = by_id("latest_06_agent_max")["expected"]["fields"]
    assert exact["targetAgents"] == maximum["maxAgents"] == 4
    assert "targetAgents" not in maximum
    combined = by_id("latest_08_select_create")["expected"]["fields"]
    assert combined == {"selectedAgentProposal": 3, "confirmAfterEdit": True}


def test_simulator_repair_corpus_covers_count_chain_and_postposed_removal():
    path = DEFAULT_CASES.with_name("participant_simulator_repairs.json")
    _, cases = load_cases(path)
    report = asyncio.run(evaluate_cases(cases))
    assert report["passed"], [(row["id"], row.get("mismatches")) for row in report["cases"] if not row["passed"]]
    assert len(cases) == 8
    context, drafts, _ = fixture_context(next(case for case in cases if case["id"] == "repair_short_count_followup"))
    from gmagent.group_formation.continuation import recent_quantity_targets
    assert recent_quantity_targets(drafts[0], context) == ["agent"]


@pytest.mark.parametrize("age", [-1, float("inf"), float("nan"), "10", True])
def test_relative_fixture_age_rejects_invalid_values(age):
    case = copy.deepcopy(by_id("latest_05_exact_agent"))
    case["draftAgeSeconds"] = age
    with pytest.raises(ValueError, match="draftAgeSeconds"):
        fixture_context(case)
    assert "confirmAfterEdit" not in by_id("latest_09_select")["expected"]["fields"]


@pytest.mark.parametrize("meta,expected", [
    ({"usage": {"input_tokens": 17, "output_tokens": 5, "total_tokens": 22}}, (17, 5, 22, True)),
    ({"usage": {"prompt_tokens": 20, "completion_tokens": 4}}, (20, 4, 24, True)),
    ({"usage": {"input_tokens": 0, "output_tokens": 0}}, (0, 0, 0, True)),
    ({}, (None, None, None, False)),
    ({"usage": {"input_tokens": 20}}, (20, None, None, False)),
    ({"usage": {"input_tokens": -1, "output_tokens": False}}, (None, None, None, False)),
])
def test_usage_uses_real_provider_fields_and_preserves_unknown(meta, expected):
    usage = extract_usage(meta)
    assert tuple(usage[key] for key in ("inputTokens", "outputTokens", "totalTokens", "usageAvailable")) == expected


def test_percentiles_and_false_mutation_denominator_are_explicit():
    assert percentile([], .95) is None
    assert percentile([10, 30], .5) == 20
    assert percentile([10, 30], .95) == 29
    rows = []
    for index, (allowed, passed, false_mutation, schema) in enumerate([
            (False, True, False, True), (False, False, True, True), (True, True, False, True),
            (True, False, False, None)]):
        rows.append({"expected": {"mutationAllowed": allowed}, "passed": passed,
            "falseMutation": false_mutation, "schemaValid": schema,
            "errorCategory": None if passed else "false_mutation" if false_mutation else "timeout",
            "latencyMs": (index + 1) * 100, "outputCharacters": 10, "outputTokens": None,
            "usageAvailable": False})
    result = summarize(rows, live=True)
    assert result["operationCorrectness"] == result["languageAccuracy"] == .5
    assert result["falseMutationRate"] == .5  # two readonly cases, not all four cases
    assert result["schemaValidRate"] == .75
    assert result["schemaValidAmongReceivedOutputs"] == 1
    assert result["latencyMs"] == {"p50": 250, "p95": 385}
    assert result["tokenUsage"]["unknownCaseRuns"] == 4


def test_scorer_rejects_extra_fields_zero_count_and_unrequested_confirmation():
    expected = {"action": "edit", "fields": {"purpose": "复盘"}, "mutationAllowed": True}
    assert score_edit(expected, {"action": "edit", "purpose": "复盘"})["passed"]
    assert not score_edit(expected, {"action": "edit", "purpose": "复盘", "confirmAfterEdit": True})["passed"]
    readonly = {"action": "query", "fields": {"queryKind": "status"}, "mutationAllowed": False}
    score = score_edit(readonly, {"action": "query", "queryKind": "status", "maxAgents": 0})
    assert score["falseMutation"] and not score["passed"]
    assert any(item["field"] == "maxAgents" for item in score["mismatches"])


def test_reference_scoring_normalizes_only_trusted_unique_aliases():
    expected = {"action": "edit", "fields": {"addReferences": ["huang", "cha"]}}
    aliases = {"黄挺": "huang", "查勇-算法": "cha"}
    assert score_edit(expected, {"action": "edit", "addReferences": ["查勇-算法", "黄挺"]}, aliases)["passed"]
    assert not score_edit(expected, {"action": "edit", "addReferences": ["黄挺", "王明"]}, aliases)["passed"]


def test_fixture_people_projection_is_bounded_but_full_resolver_not_cropped():
    from gmagent.group_formation.participant_operations import build_operation_context
    context, drafts, resolver = fixture_context(by_id("member_list_sixteen"))
    payload = build_operation_context(context, drafts, resolver)
    assert len(resolver.candidates(context)) == 45
    assert payload["peopleCount"] == 45 and payload["peopleOmitted"] is True
    assert len(payload["people"]) <= 12
    assert len(drafts[0].participants) == 3
    assert all(draft.tenant_id == "evaluation-only" for draft in drafts)


def test_fake_live_records_provider_usage_and_applies_single_call_budget():
    case = by_id("latest_08_select_create")
    calls = []

    async def fake(payload, **options):
        calls.append(options)
        return options["parse_output"](json.dumps(case["offlineOutput"], ensure_ascii=False)), {
            "provider": "fake-provider", "model": "test-model", "usage": {
                "input_tokens": 1200, "output_tokens": 85, "total_tokens": 1285}, "usedMock": False}

    report = asyncio.run(evaluate_cases([case], live=True, caller=fake, repeat=2))
    assert report["passed"] and len(calls) == 2
    assert all(call["max_output_tokens"] == 1024 and call["retry_limit"] == 0
               and call["retry_structured_output"] is False for call in calls)
    assert report["summary"]["tokenUsage"]["totalTokens"] == 2570
    assert report["summary"]["outputTokens"] == {"p50": 85, "p95": 85}
    assert all(row["provider"] == "fake-provider" and row["llmCalled"] for row in report["cases"])


def test_fake_live_schema_error_keeps_usage_but_never_persists_exception_secret():
    from gmagent.openai_compatible_chat import StructuredOutputError

    async def invalid(payload, **options):
        raw = '{"route":'
        try:
            options["parse_output"](raw)
        except Exception:
            raise StructuredOutputError("SENSITIVE-PROVIDER-RESPONSE", category="invalid_json",
                response_meta={"provider": "test", "usage": {"input_tokens": 11, "output_tokens": 3}},
                output_text=raw) from None

    report = asyncio.run(evaluate_cases([by_id("latest_09_select")], live=True, caller=invalid))
    row = report["cases"][0]
    assert not report["passed"] and row["schemaValid"] is False
    assert row["errorCategory"] == "schema_invalid" and row["outputTokens"] == 3
    assert row["rawOutput"] == '{"route":'
    assert row["errorDetail"][0]["type"] == "JSONDecodeError"
    assert "SENSITIVE-PROVIDER-RESPONSE" not in json.dumps(report)


def test_transport_failure_does_not_count_synthetic_zero_usage_as_measured():
    async def failed(payload, **options):
        exc = RuntimeError("not persisted")
        exc.planner_meta = {"usage": {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}}
        raise exc

    report = asyncio.run(evaluate_cases([by_id("latest_09_select")], live=True, caller=failed))
    row = report["cases"][0]
    assert row["schemaValid"] is None and row["inputTokens"] is None
    assert report["summary"]["tokenUsage"]["measuredCaseRuns"] == 0


def test_synthetic_diagnostics_truncate_raw_output_and_keep_schema_failure_details():
    async def oversized(payload, **options):
        options["parse_output"](json.dumps({"route": "related", "draft": 1,
            "ops": [], "ask": "synthetic-" * 700}))

    row = asyncio.run(evaluate_cases([by_id("latest_09_select")], live=True, caller=oversized))["cases"][0]
    assert row["errorCategory"] == "schema_invalid" and row["schemaValid"] is False
    assert row["rawOutputTruncated"] and len(row["rawOutput"]) == 3000
    assert row["errorDetail"][0]["location"] == ["ask"]
    assert "input" not in row["errorDetail"][0]


def test_unexpected_mock_and_timeout_are_not_model_success():
    case = by_id("latest_09_select")

    async def mocked(payload, **options):
        return options["parse_output"](json.dumps(case["offlineOutput"])), {"provider": "mock", "usedMock": True}

    row = asyncio.run(evaluate_cases([case], live=True, caller=mocked))["cases"][0]
    assert not row["passed"] and not row["llmCalled"] and row["errorCategory"] == "unexpected_mock"

    async def timed_out(payload, **options):
        raise TimeoutError()

    row = asyncio.run(evaluate_cases([case], live=True, caller=timed_out))["cases"][0]
    assert not row["passed"] and row["errorCategory"] == "timeout" and row["schemaValid"] is None


def test_case_selection_repeat_cli_and_environment_boundaries(tmp_path, capsys):
    _, cases = load_cases(case_ids=["latest_09_select", "latest_01_start"], limit=1)
    assert cases[0]["id"] == "latest_01_start"  # stable corpus ordering
    with pytest.raises(ValueError, match="unknown case"):
        load_cases(case_ids=["does-not-exist"])
    invalid = json.loads(DEFAULT_CASES.read_text(encoding="utf-8"))
    invalid["cases"].append(copy.deepcopy(invalid["cases"][0]))
    path = tmp_path / "invalid.json"
    path.write_text(json.dumps(invalid), encoding="utf-8")
    with pytest.raises(ValueError, match="unique"):
        load_cases(path)
    output = tmp_path / "results.json"
    assert main(["--case-ids", "latest_01_start,latest_09_select", "--repeat", "2", "--output", str(output)]) == 0
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["summary"]["caseRuns"] == 4 and report["dataset"]["selectedCaseCount"] == 2
    assert report["dataset"]["sha256"] and not report["dataset"]["excludedCompilerOnlyCases"]
    with pytest.raises(SystemExit) as exc:
        main(["--env-file", str(tmp_path / ".env")])
    assert exc.value.code == 2
    assert not (tmp_path / ".env").exists()
    with pytest.raises(SystemExit) as exc:
        main(["--help"])
    assert exc.value.code == 0
    assert "--max-output-tokens" in capsys.readouterr().out
