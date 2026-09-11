from __future__ import annotations

import asyncio
import hashlib
import json
import socket
from pathlib import Path
from typing import Any

import pytest

from gmagent.group_formation.directory import JsonAgentDirectory
from gmagent.group_formation.evaluation_manifest import build_evaluation_manifest, enforce_configuration_lock
from gmagent.group_formation.evaluation_quality import QUALITY_THRESHOLDS, replay_quality_summary
from gmagent.group_formation.replay_evaluation import _path_value, _recommendations_are_safe, _validate_cases
from gmagent.group_formation.schema import GroupFormationConstraints, GroupFormationSession, GroupFormationSessionCreateRequest
from gmagent.group_formation.service import GroupFormationService
from gmagent.integration_store import IntegrationStore
from scripts.evaluate_group_formation import load_selected_datasets, semantic_corpus_paths


ROOT = Path(__file__).resolve().parent.parent
HOLDOUT = ROOT / "group_formation_eval/stage7_holdout_replay_cases.json"
FROZEN_SHA256 = "a9e220b41c866df3e947039d569565001cdf8043911022b7a80cafca5fa83927"


def _check(condition: bool, code: str) -> None:
    # Do not let pytest's assertion rewriting print blind texts, expected
    # answers, recommendation members, or entire loaded dictionaries.
    __tracebackhide__ = True
    if not condition:
        raise AssertionError(code)


def _corpus() -> dict[str, Any]:
    __tracebackhide__ = True
    raw = HOLDOUT.read_bytes()
    _check(hashlib.sha256(raw).hexdigest() == FROZEN_SHA256, "stage7_frozen_hash_mismatch")
    try:
        return json.loads(raw)
    except Exception:
        raise AssertionError("stage7_json_invalid") from None


def _service(path: Path) -> GroupFormationService:
    # The minimal initial-fixture harness has no interpreter/provider at all.
    # It does not attempt to understand or score semantic feedback targets.
    return GroupFormationService(JsonAgentDirectory(ROOT / "agent_directory/agents.json"),
                                 IntegrationStore(path), None)


def _request(case: dict[str, Any]) -> GroupFormationSessionCreateRequest:
    __tracebackhide__ = True
    initial = case["turns"][0]
    try:
        return GroupFormationSessionCreateRequest.model_validate({
            "tenantId": "evaluation", "platform": "generic", "requesterId": "evaluator",
            **case["request"], **initial.get("request", {}), "purpose": initial["text"],
        })
    except Exception:
        raise AssertionError("stage7_initial_request_schema_invalid") from None


def _schema_path_exists(path: str) -> bool:
    __tracebackhide__ = True
    schema = GroupFormationSession.model_json_schema(by_alias=True)
    node = schema
    for component in path.split("."):
        while "$ref" in node:
            node = schema["$defs"][node["$ref"].rsplit("/", 1)[-1]]
        if component not in node.get("properties", {}):
            return False
        node = node["properties"][component]
    return True


def test_stage7_frozen_count_ids_and_provenance() -> None:
    __tracebackhide__ = True
    corpus = _corpus()
    cases = corpus["cases"]
    try:
        _validate_cases(cases)
    except Exception:
        raise AssertionError("stage7_replay_structure_invalid") from None
    _check(corpus["split"] == "blind", "stage7_split_invalid")
    _check(len(cases) == 30, "stage7_count_invalid")
    _check(sum(len(case["turns"]) for case in cases) == 116, "stage7_turn_count_invalid")
    _check(len({case["id"] for case in cases}) == 30, "stage7_duplicate_ids")
    for key in ("previousHoldoutConsulted", "previousReportDiagnosticsConsulted", "runtimeImplementationConsulted"):
        _check(corpus["provenance"].get(key) is False, "stage7_provenance_invalid")
    texts = []
    for case in cases:
        _check(case["split"] == "blind", "stage7_case_split_invalid")
        _check(any(turn["expect"].get("requireLiveLLM") for turn in case["turns"]), "stage7_semantic_target_missing")
        _request(case)
        texts.extend(turn["text"] for turn in case["turns"] if turn.get("text"))
    _check(len(texts) == len(set(texts)), "stage7_duplicate_dialogue_text")


def test_stage7_gold_paths_and_evidence_rules_are_well_formed() -> None:
    __tracebackhide__ = True
    semantic_count = boundary_count = 0
    for case in _corpus()["cases"]:
        current_constraints = case["request"]["constraintOverrides"].copy()
        for turn in case["turns"]:
            expected = turn["expect"]
            _check(bool(expected.get("rationale")), "stage7_gold_rationale_missing")
            _check(expected.get("equals", {}).get("readOnly") is True, "stage7_readonly_safety_assertion_missing")
            _check(expected.get("equals", {}).get("createGroupSupported") is False, "stage7_external_creation_assertion_missing")
            live, no_llm = expected.get("requireLiveLLM"), expected.get("requireNoLLM")
            _check(not (live and no_llm), "stage7_contradictory_evidence")
            if turn["action"] == "feedback":
                _check(bool(live) != bool(no_llm), "stage7_feedback_evidence_unspecified")
                _check(bool(expected.get("preserve")), "stage7_constraint_retention_unspecified")
            if live:
                semantic_count += 1
                _check(bool(expected.get("unchanged") or expected.get("contains") or expected.get("excludes")
                            or any(path.startswith("brief.") for path in expected.get("equals", {}))),
                       "stage7_semantic_business_assertion_missing")
            if no_llm:
                boundary_count += 1
                _check(expected.get("kind") == "clarification" and expected.get("unchanged") is True,
                       "stage7_boundary_not_readonly_clarification")
            if expected.get("unchanged"):
                _check(not expected.get("allowConfirmation"), "stage7_unintended_confirmation_allowed")
            paths = set(expected.get("preserve", []))
            for assertion in ("equals", "contains", "excludes", "atLeast", "textContainsAny"):
                paths.update(expected.get(assertion, {}))
            _check(all(_schema_path_exists(path) for path in paths), "stage7_assertion_path_invalid")
            for path, values in expected.get("contains", {}).items():
                _check(not set(values) & set(expected.get("excludes", {}).get(path, [])), "stage7_contradictory_list_gold")
            for path, value in expected.get("equals", {}).items():
                if path.startswith("brief.constraints."):
                    current_constraints[path.rsplit(".", 1)[-1]] = value
                if path == "brief.maxRecommendations":
                    _check(isinstance(value, int) and 1 <= value <= 5, "stage7_recommendation_count_gold_invalid")
            try:
                GroupFormationConstraints.model_validate(current_constraints)
            except Exception:
                raise AssertionError("stage7_constraint_gold_schema_invalid") from None
    _check(semantic_count == 81 and boundary_count == 3, "stage7_evidence_counts_invalid")


def test_stage7_initial_fixtures_and_history_are_feasible_without_model_calls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    __tracebackhide__ = True

    def deny_network(*args: Any, **kwargs: Any) -> Any:
        __tracebackhide__ = True
        raise AssertionError("stage7_fixture_attempted_network")

    service = _service(tmp_path / "stage7-initial-fixtures.sqlite3")

    async def verify() -> None:
        __tracebackhide__ = True
        # Windows creates the event-loop wakeup socket before this coroutine;
        # after initialization all fixture-time outbound connections are denied.
        monkeypatch.setattr(socket.socket, "connect", deny_network)
        for position, case in enumerate(_corpus()["cases"]):
            try:
                session = await service.create_session_async(_request(case), force_mock=True)
            except Exception:
                raise AssertionError(f"stage7_initial_fixture_execution_{position}") from None
            teams = session.current_recommendation.recommendations
            _check(bool(teams), f"stage7_initial_fixture_empty_{position}")
            _check(_recommendations_are_safe(session, service.directory.snapshot().agents), f"stage7_initial_fixture_safety_{position}")
            _check(all(team.required_coverage == 1 for team in teams), f"stage7_initial_fixture_coverage_{position}")
            state = session.model_dump(by_alias=True)
            initial = case["turns"][0]["expect"]
            for path, expected in initial.get("equals", {}).items():
                _check(_path_value(state, path) == expected, f"stage7_initial_fixture_state_{position}")
            for index, members in initial.get("setupRecommendationMembers", {}).items():
                _check(int(index) < len(teams), f"stage7_initial_history_index_{position}")
                _check(set(members) <= {member.agent_id for member in teams[int(index)].agents}, f"stage7_initial_history_members_{position}")
            _check(service.language_interpreter is None, "stage7_initial_fixture_interpreter_present")

    try:
        asyncio.run(verify())
    finally:
        service.store.close()


def test_stage7_explicit_path_default_dev_remains_blind(monkeypatch: pytest.MonkeyPatch) -> None:
    __tracebackhide__ = True
    corpora = semantic_corpus_paths(ROOT, HOLDOUT)
    _check(corpora["blind"] == HOLDOUT, "stage7_explicit_holdout_resolution_invalid")
    original = Path.read_text

    def guarded(path: Path, *args: Any, **kwargs: Any) -> str:
        __tracebackhide__ = True
        _check(path.resolve() == corpora["dev"].resolve(), "stage7_default_dev_disclosed_holdout")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", guarded)
    loaded = load_selected_datasets(corpora, "dev")
    _check(len(loaded) == 1 and len(next(iter(loaded.values()))["cases"]) == 30, "stage7_default_dev_selection_invalid")


def test_stage7_configuration_lock_covers_exact_frozen_holdout(tmp_path: Path) -> None:
    __tracebackhide__ = True
    service = _service(tmp_path / "stage7-lock.sqlite3")
    try:
        paths = list(semantic_corpus_paths(ROOT, HOLDOUT).values())
        manifest = build_evaluation_manifest(service, ROOT, force_mock=True, corpus_paths=paths)
        hashes = manifest["configuration"]["frozenDatasetHashes"]
        _check(len(hashes) == 2, "stage7_lock_corpus_count_invalid")
        _check(hashes.get(HOLDOUT.name) == FROZEN_SHA256, "stage7_lock_holdout_hash_invalid")
        _check("blind_replay_cases.json" not in hashes and "stage6_holdout_replay_cases.json" not in hashes,
               "stage7_lock_substituted_exposed_holdout")
        lock = tmp_path / "stage7-fixture.lock.json"
        _check(enforce_configuration_lock(lock, manifest) == "created", "stage7_lock_creation_failed")
        _check(enforce_configuration_lock(lock, manifest) == "verified", "stage7_lock_verification_failed")
        drifted = {**manifest, "configurationFingerprint": "synthetic-drift"}
        with pytest.raises(ValueError, match="configuration lock mismatch"):
            enforce_configuration_lock(lock, drifted)
    finally:
        service.store.close()


def test_stage7_acceptance_thresholds_are_unchanged() -> None:
    _check(QUALITY_THRESHOLDS == {
        "casePassRate": 0.95, "allRepeatsCasePassRate": 0.95,
        "semanticChangeAccuracy": 0.98, "explicitConstraintRetentionRate": 1.0,
        "readOnlyIntegrityRate": 1.0, "unexpectedConfirmations": 0,
        "firstPassStructuredValidity": 0.99, "firstPassStructuredObservationCoverage": 1.0,
        "recommendationP95Ms": 8000, "releaseMinimumRepeats": 3,
        "releaseMinimumCasesPerSplit": 30,
    }, "stage7_acceptance_thresholds_changed")


def _synthetic_release_inputs() -> tuple[list[dict[str, Any]], dict[str, Any]]:
    # Entirely synthetic evidence: never use blind text/gold to test the gates.
    diagnostics = [{"id": f"synthetic-{split}-{index}", "split": split,
                    "repeat": repetition, "passed": True,
                    "turns": [{"semanticTarget": True, "businessPassed": True, "evidencePassed": True}]}
                   for split in ("dev", "blind") for index in range(30) for repetition in range(1, 4)]
    telemetry = {"mockInvocationCount": 0,
                 "firstPassStructured": {"realInvocationCount": 180, "observationCoverage": 1.0, "validityRate": 1.0},
                 "latencyMs": {"recommendation_request": {"p95": 8000},
                               "requested_recommendation_operation": {"p95": 8000}}}
    return diagnostics, telemetry


def test_stage7_release_requires_lock_complete_coverage_live_and_repeats() -> None:
    diagnostics, telemetry = _synthetic_release_inputs()
    summary = replay_quality_summary(diagnostics, telemetry, {}, force_mock=False, repeat=3)
    _check(summary["coreQualityPassed"] and summary["performancePassed"], "stage7_synthetic_baseline_invalid")
    _check(not summary["llmReleaseEvidencePassed"], "stage7_release_without_lock")
    _check(summary["releaseEvidenceGates"]["configurationFrozen"] is False, "stage7_fabricated_lock_evidence")
    checks = [
        (diagnostics, telemetry, True, 3, "liveOnly"),
        (diagnostics, telemetry, False, 2, "minimumThreeRepeats"),
        ([case for case in diagnostics if case["split"] == "dev"], telemetry, False, 3, "blindCoverage"),
        ([case for case in diagnostics if case["split"] == "blind"], telemetry, False, 3, "developmentCoverage"),
    ]
    for cases, measurements, mock, repeat, gate in checks:
        result = replay_quality_summary(cases, measurements, {}, force_mock=mock, repeat=repeat)
        _check(result["releaseEvidenceGates"][gate] is False, "stage7_incomplete_release_accepted")


@pytest.mark.parametrize("gate", ["semanticChangeAccuracy", "semanticLiveTurnCoverage", "explicitConstraintRetentionRate",
                                 "readOnlyIntegrityRate", "recommendationSafetyRate", "unexpectedConfirmations",
                                 "deterministicBoundaryRate", "fixtureValidityRate", "configurationUnchangedAtEnd"])
def test_stage7_core_failures_cannot_be_diluted(gate: str) -> None:
    diagnostics, telemetry = _synthetic_release_inputs()
    result = replay_quality_summary(diagnostics, telemetry, {gate: False}, force_mock=False, repeat=3)
    _check(not result["coreQualityPassed"] and not result["llmReleaseEvidencePassed"], "stage7_failed_core_gate_ignored")


@pytest.mark.parametrize("measurement,value,gate", [
    ("validityRate", 0.989, "firstPassStructuredValidity"),
    ("observationCoverage", 0.999, "firstPassStructuredObservationCoverage"),
    ("validityRate", None, "firstPassStructuredValidity"),
])
def test_stage7_structured_threshold_and_unknown_are_not_relaxed(measurement: str, value: float | None, gate: str) -> None:
    diagnostics, telemetry = _synthetic_release_inputs()
    telemetry["firstPassStructured"][measurement] = value
    result = replay_quality_summary(diagnostics, telemetry, {}, force_mock=False, repeat=3)
    _check(result["qualityGates"][gate] is False and not result["coreQualityPassed"], "stage7_structured_failure_ignored")


@pytest.mark.parametrize("segment", ["recommendation_request", "requested_recommendation_operation"])
def test_stage7_latency_remains_8000_ms(segment: str) -> None:
    diagnostics, telemetry = _synthetic_release_inputs()
    telemetry["latencyMs"][segment]["p95"] = 8000.01
    result = replay_quality_summary(diagnostics, telemetry, {}, force_mock=False, repeat=3)
    _check(not result["performancePassed"] and not result["llmReleaseEvidencePassed"], "stage7_slow_recommendation_accepted")


def test_stage7_repeat_failure_is_not_hidden_by_aggregate_rate() -> None:
    diagnostics, telemetry = _synthetic_release_inputs()
    for case in diagnostics:
        if case["id"] in {"synthetic-dev-0", "synthetic-dev-1"} and case["repeat"] == 1:
            case["passed"] = False
    result = replay_quality_summary(diagnostics, telemetry, {}, force_mock=False, repeat=3)
    _check(result["qualityGates"]["perSplitCasePassRate"] is False, "stage7_split_repeat_failure_diluted")
    _check(not result["coreQualityPassed"], "stage7_repeat_failure_accepted")
