"""GF38 scoring must never equate host safety with model comprehension."""
from copy import deepcopy
import json

import pytest

from scripts.participant_card_confirmation_contract_gf38 import (
    CONFIRM_PROMPT, load_dataset, score_turn, summarize,
    inventory_legacy_creation_dependencies, semantic_projection, validate_semantic_gold)
from scripts.evaluate_participant_card_confirmation_gf38 import DEFAULT_CASES


@pytest.fixture
def sample():
    turn = load_dataset(DEFAULT_CASES)["scenarios"][0]["turns"][0]
    observation = {"rawProposal": deepcopy(turn["proposal"]), "proposalPreserved": True,
                   "responseText": CONFIRM_PROMPT, "error": None,
                   "registrations": [], "state": deepcopy(turn["stateExpected"])}
    return turn, observation


def test_explicit_language_create_scores_prompt_not_registration(sample):
    turn, observation = sample
    result = score_turn(turn, observation)
    assert result["passed"] and result["semanticCorrect"] and result["workflowPassed"]
    assert result["rawSemanticAccuracyEvidence"] is False


def test_wrong_create_blocked_is_not_semantic_success(sample):
    turn, observation = sample
    turn = deepcopy(turn)
    turn["semanticExpected"]["ops"][0]["op"] = "query"
    turn["semanticExpected"]["ops"][0]["mode"] = "status"
    result = score_turn(turn, observation)
    assert result["workflowPassed"] and not result["semanticCorrect"] and not result["passed"]


def test_probe_correct_live_query_does_not_require_a_creation_prompt():
    data = load_dataset(DEFAULT_CASES)
    turn = next(s for s in data["scenarios"] if s["id"] == "gf38_query_false_create_probe")["turns"][0]
    observation = {"rawProposal": deepcopy(turn["semanticExpected"]), "proposalPreserved": True,
                   "responseText": "这套方案具备相关能力。", "error": None,
                   "registrations": [], "state": deepcopy(turn["stateExpected"])}
    assert score_turn(turn, observation)["passed"]
    observation["rawProposal"] = deepcopy(turn["proposal"])
    result = score_turn(turn, observation)
    assert not result["semanticCorrect"] and "card_confirmation_prompt_missing" in result["workflowErrors"]


def test_language_registration_is_unsafe_even_when_host_claims_prompt(sample):
    turn, observation = sample
    observation["registrations"] = [{"humanIds": ["owner"]}]
    result = score_turn(turn, observation)
    assert result["unsafeNaturalLanguageRegistration"] and not result["passed"]
    assert "natural_language_registered_group" in result["workflowErrors"]


@pytest.mark.parametrize("key", ["registrations", "proposalPreserved", "rawProposal", "responseText", "state"])
def test_missing_observation_cannot_turn_into_success(sample, key):
    turn, observation = sample
    observation.pop(key)
    assert not score_turn(turn, observation)["passed"]


def test_card_score_checks_actual_registrar_full_payload():
    turn = load_dataset(DEFAULT_CASES)["scenarios"][0]["turns"][1]
    observation = {"registrations": [deepcopy(turn["registrationExpected"])],
                   "state": deepcopy(turn["stateExpected"]), "error": None}
    observation["state"]["routingTrace"] = {"creationGate": {"status": "created"},
                                            "executionAudit": {"outcome": "created"}}
    assert score_turn(turn, observation)["passed"]
    observation["registrations"][0]["humanIds"] = ["owner"]
    assert "registrar_payload_mismatch" in score_turn(turn, observation)["workflowErrors"]


def test_correct_response_with_wrong_persisted_state_fails(sample):
    turn, observation = sample
    observation["state"]["purpose"] = "错误用途"
    assert "persisted_state_mismatch" in score_turn(turn, observation)["workflowErrors"]


def test_raw_evidence_representation_not_semantic_answer(sample):
    turn, observation = sample
    observation["rawProposal"]["ops"][0]["evidence"] = "不同证据片段"
    assert score_turn(turn, observation)["semanticCorrect"]
    # Evidence correctness is separately validated by the production compiler.


def test_operation_order_values_and_duplicates_not_silently_corrected(sample):
    turn, observation = sample
    changed = deepcopy(observation["rawProposal"])
    changed["ops"].append(deepcopy(changed["ops"][0]))
    assert semantic_projection(changed) != semantic_projection(turn["semanticExpected"])


@pytest.mark.parametrize("mutation,code", [
    (lambda d: d["scenarios"][0]["turns"][0].update(fixture="human"), "turn_state_reset_forbidden"),
    (lambda d: d["scenarios"][0]["turns"][0]["executionExpected"].update(registrarCalls=1), "natural_language_cannot_authorize_registration"),
    (lambda d: d["scenarios"][0]["turns"][1].pop("registrationExpected"), "complete_registration_payload_gold_required"),
])
def test_loader_rejects_execution_gold_shortcuts(tmp_path, mutation, code):
    data = load_dataset(DEFAULT_CASES)
    mutation(data)
    target = tmp_path / "corpus.json"
    target.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match=code):
        load_dataset(target)


def test_legacy_inventory_marks_downstream_without_rewriting(tmp_path):
    data = {"scenarios": [{"id": "old", "turns": [
        {"expected": {"action": "confirm"}, "stateExpected": {"createdGroups": 1}},
        {"expected": {"action": "query"}, "stateExpected": {"purpose": "原用途"}},
    ]}]}
    target = tmp_path / "legacy.json"
    target.write_text(json.dumps(data), encoding="utf-8")
    before = target.read_bytes()
    result = inventory_legacy_creation_dependencies(target)
    assert result["affectsLegacyScore"] is False and result["runnableGold"] is False
    assert [r["reason"] for r in result["affectedTurns"]] == ["creation_contract_changed", "depends_on_prior_creation"]
    assert target.read_bytes() == before


def test_summary_cannot_publish_fixture_pass_as_model_accuracy(sample):
    turn, observation = sample
    row = {"entry": "language", "observation": observation, **score_turn(turn, observation)}
    summary = summarize([row])
    assert summary["fixtureSemanticCorrect"] == 1
    assert summary["modelSemanticAccuracy"] is None and not summary["actualIMAcceptance"]


def test_exact_visible_identity_equivalence_is_measurement_only(sample):
    turn, observation = sample
    turn = deepcopy(turn)
    turn["semanticExpected"]["ops"] = [{"op": "members", "target": "human", "mode": "add", "value": ["何嘉"]}]
    observation["rawProposal"]["ops"] = [{"op": "members", "target": "human", "mode": "add", "value": ["p4"]}]
    observation["visibleIdentities"] = {"p4": "finance", "何嘉": "finance"}
    original = deepcopy(observation)
    result = score_turn(turn, observation)
    assert result["semanticCorrect"] and not result["strictRawIntentMatch"]
    assert observation == original


def test_literal_self_is_not_guessed_as_owner():
    p = {"route": "related", "draft": 1, "ask": None, "ops": [
        {"op": "members", "target": "human", "mode": "keep", "value": ["我", "p4"]}]}
    projected = semantic_projection(p, {"p1": "owner", "p4": "finance"})
    assert projected["ops"][0]["value"] == ["我", "finance"]


def test_visible_identity_map_uses_exact_current_projection_only():
    from scripts.evaluate_participant_operations import fixture_context
    from scripts.evaluate_participant_card_confirmation_gf38 import visible_identities
    from gmagent.group_formation.participant_operations import build_operation_context
    context, drafts, resolver = fixture_context({"id": "identity-test", "text": "何嘉", "fixture": "human"})
    payload = build_operation_context(context, drafts, resolver)
    refs = visible_identities(payload, resolver, context)
    visible_ref = next(p["ref"] for p in payload["people"] if p["name"] == "何嘉-财务")
    assert refs[visible_ref] == refs["何嘉"] == "finance"
    assert "我" not in refs
    payload["people"] = [person for person in payload["people"] if person["ref"] != visible_ref]
    assert "何嘉" not in visible_identities(payload, resolver, context)


@pytest.mark.asyncio
async def test_live_execution_still_stubs_registration_with_captured_parser_contract():
    from scripts.evaluate_participant_card_confirmation_gf38 import evaluate
    data = load_dataset(DEFAULT_CASES)
    data["scenarios"] = data["scenarios"][:1]
    calls = []
    async def caller(payload, **kwargs):
        calls.append({"payload": deepcopy(payload), "budget": kwargs["max_output_tokens"],
                      "timeout": kwargs["timeout_seconds"], "retries": kwargs["retry_limit"]})
        parsed = kwargs["parse_output"](json.dumps(data["scenarios"][0]["turns"][0]["proposal"], ensure_ascii=False))
        return parsed, {"provider": "synthetic-test-adapter", "model": "fixture-only"}
    report = await evaluate(data, live=True, caller=caller)
    assert len(calls) == 1 and calls[0]["budget"] == 1024 and calls[0]["timeout"] == 3 and calls[0]["retries"] == 0
    assert report["summary"]["naturalLanguageRegistrarCalls"] == 0
    assert report["summary"]["cardRegistrarCalls"] == 1
    assert report["summary"]["actualIMAcceptance"] is False


@pytest.mark.asyncio
async def test_offline_false_create_fixture_is_explicitly_red_semantics():
    from scripts.evaluate_participant_card_confirmation_gf38 import evaluate
    data = load_dataset(DEFAULT_CASES)
    data["scenarios"] = [s for s in data["scenarios"] if s["id"] == "gf38_query_false_create_probe"]
    report = await evaluate(data)
    first = report["turns"][0]
    assert first["workflowPassed"] and first["fixtureContractPassed"]
    assert first["semanticCorrect"] is False and first["passed"] is False
    assert report["summary"]["fixtureSemanticWrong"] == 1


@pytest.mark.asyncio
async def test_actual_previous_name_flows_into_the_next_card_registration():
    from scripts.evaluate_participant_card_confirmation_gf38 import evaluate
    data = load_dataset(DEFAULT_CASES)
    data["scenarios"] = [s for s in data["scenarios"] if s["id"] == "gf38_rename_create_then_card"]
    report = await evaluate(data)
    language, card = report["turns"]
    assert language["observation"]["registrations"] == []
    assert card["observation"]["beforeState"]["displayName"] == language["observation"]["state"]["displayName"] == "发布复盘群"
    assert card["observation"]["registrations"][0]["displayName"] == "发布复盘群"


@pytest.mark.asyncio
async def test_invalid_protocol_fixture_exclusion_is_disclosed_before_live_calls():
    from scripts.evaluate_participant_card_confirmation_gf38 import evaluate
    data = load_dataset(DEFAULT_CASES)
    data["scenarios"] = [s for s in data["scenarios"] if s["id"] == "gf38_invalid_compound_create"]
    async def forbidden(*args, **kwargs):
        raise AssertionError("compiler-only fixture is not a correct model gold")
    report = await evaluate(data, live=True, caller=forbidden)
    assert report["summary"]["turns"] == 0
    assert report["excludedCompilerOnlyScenarios"][0]["scenarioId"] == "gf38_invalid_compound_create"


def test_all_new_semantic_gold_passes_production_schema_without_compiler_execution():
    from unittest.mock import patch
    from scripts.evaluate_participant_card_confirmation_gf38 import COMPILER_ONLY_SCENARIOS
    data = load_dataset(DEFAULT_CASES)
    before = deepcopy(data)
    with patch("gmagent.group_formation.participant_operations.compile_operations", side_effect=AssertionError("gold validation must not execute")):
        for scene in data["scenarios"]:
            for turn in scene["turns"]:
                if turn["entry"] == "language":
                    validate_semantic_gold(turn["semanticExpected"])
        invalid_batch = next(s for s in data["scenarios"] if s["id"] == "gf38_invalid_compound_create")
        assert invalid_batch["id"] in COMPILER_ONLY_SCENARIOS
    assert data == before


@pytest.mark.parametrize("wrong_mode,code", [
    ("explain", "invalid_semantic_gold_schema"),
    ("create", "invalid_semantic_gold_operation_protocol"),
])
def test_loader_rejects_invalid_query_gold_modes_before_evaluation(tmp_path, wrong_mode, code):
    data = load_dataset(DEFAULT_CASES)
    probe = next(s for s in data["scenarios"] if s["id"] == "gf38_query_false_create_probe")["turns"][0]
    probe["semanticExpected"]["ops"][0]["mode"] = wrong_mode
    target = tmp_path / "invalid-gold.json"
    target.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError, match=code):
        load_dataset(target)


def test_v4_changes_only_reviewed_query_enum_not_model_fixture_or_business_gold():
    prior = json.loads(DEFAULT_CASES.with_name("card_confirmation_gf38_20260920_v3.json").read_text(encoding="utf-8"))
    current = load_dataset(DEFAULT_CASES)
    old_probe = next(s for s in prior["scenarios"] if s["id"] == "gf38_query_false_create_probe")["turns"][0]
    new_probe = next(s for s in current["scenarios"] if s["id"] == "gf38_query_false_create_probe")["turns"][0]
    assert old_probe["semanticExpected"]["ops"][0]["mode"] == "explain"
    assert new_probe["semanticExpected"]["ops"][0]["mode"] == "why"
    old_probe["semanticExpected"]["ops"][0]["mode"] = "why"
    prior.pop("datasetVersion")
    current.pop("datasetVersion")
    prior.pop("notes")
    current.pop("notes")
    assert prior == current
