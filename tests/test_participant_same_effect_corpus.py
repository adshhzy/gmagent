"""GF-28 corpus: human gold, actual prior state, and atomic negative proposals.

The synthetic replay exercises SQLite and the real compiler/router, not an LLM.
Both count-only and same-source count + first/null are legal representations;
the gold fixes business effects, not a model's choice of equivalent syntax.
"""
import asyncio
from copy import deepcopy
from pathlib import Path

import pytest

from gmagent.group_formation.participant_operations import OperationResult, compile_operations
from scripts.evaluate_participant_conversations import evaluate_conversations, load_scenarios
from scripts.evaluate_participant_operations import fixture_context


PATH = Path(__file__).resolve().parents[1] / "group_formation_eval/conversations_same_effect_recommendation_20260916_v1.json"


def scenarios():
    return load_scenarios(PATH)[1]


def test_same_effect_corpus_has_reviewable_human_gold_and_no_turn_resets():
    payload, rows = load_scenarios(PATH)
    assert payload["split"] == "development"
    assert payload["provenance"].startswith("synthetic_")
    assert len(rows) == 6 and sum(len(row["turns"]) for row in rows) == 24
    assert len({row["id"] for row in rows}) == len(rows)
    shared_turns = 0
    for scenario in rows:
        _, initial, _ = fixture_context({**scenario, "text": scenario["turns"][0]["text"]})
        assert len(initial) == 1
        for turn in scenario["turns"]:
            assert not {"fixture", "memberIds", "draftOverrides", "initialDraftOverrides"}.intersection(turn)
            assert len(turn["expectedReaction"]) >= 20
            assert turn["stateExpected"]["pendingRequirementCount"] == 0
            assert turn["stateExpected"]["createdGroups"] == 0
            assert "oneOf" not in repr(turn["expected"])
            assert "oneOf" not in repr(turn["stateExpected"])
            assert "agentRecommendation.brief.maxRecommendations" in turn["stateExpected"]
            assert "agentRecommendation.brief.recommendationPage" in turn["stateExpected"]
            assert "displayName" in turn["stateExpected"] and "purpose" in turn["stateExpected"]
            proposed = OperationResult.model_validate(turn["offlineOutput"])
            assert proposed.ask is None
            for operation in proposed.ops:
                assert operation.evidence in turn["text"]
            first = [op for op in proposed.ops if op.op == "recommend" and op.mode == "first"]
            if first:
                shared_turns += 1
                assert len(first) == 1 and first[0].value is None
                matching = [op for op in proposed.ops if op.op == "count"
                    and op.target == "agent" and op.mode in {"exact", "delta", "max"}
                    and op.evidence == first[0].evidence]
                assert len(matching) == 1
                # Human intent does not demand one model-specific syntax.
                assert "recommendationMode" not in turn["expected"]["fields"]
                assert turn["expected"]["allowedMutationFields"] == ["recommendationMode"]
    assert shared_turns == 13


def test_same_effect_gold_keeps_independent_dimensions_and_builds_five_plans_in_band():
    rows = {row["id"]: row for row in scenarios()}
    pure = rows["same_effect_pure_agent_exact_delta"]
    assert pure["memberIds"] == ["owner"]
    assert [t["stateExpected"]["targetAgents"] for t in pure["turns"]] == [2, 2, 3, 3]
    caps = rows["same_effect_cap_is_not_target"]["turns"]
    assert [t["stateExpected"]["targetAgents"] for t in caps] == [2, 2, 2, 3]
    assert [t["stateExpected"]["maxAgents"] for t in caps] == [4, 4, 3, 3]
    pages = rows["same_effect_five_plans_existing_page"]
    assert "agentRecommendation" not in pages["draftOverrides"]
    assert [t["stateExpected"]["proposalCounts"] for t in pages["turns"]] == [
        [1] * 5, [1] * 5, [2] * 5, [3] * 5]
    assert [t["stateExpected"]["agentRecommendation.brief.recommendationPage"]
            for t in pages["turns"]] == [0, 1, 1, 1]
    names = rows["same_effect_name_purpose_independence"]["turns"]
    assert [t["stateExpected"]["displayName"] for t in names] == [
        "采购协作群", "采购协作群", "采购协作群", "风险共创群"]
    assert [t["stateExpected"]["purpose"] for t in names] == [
        "LLM自进化技术分析洞察", "供应链风险复盘", "供应链风险复盘", "供应链风险复盘"]
    withdrawn = rows["same_effect_withdraw_quantity_boundaries"]["turns"]
    assert [t["stateExpected"]["targetAgents"] for t in withdrawn] == [2, None, None, None]
    assert [t["stateExpected"]["maxAgents"] for t in withdrawn] == [5, 5, 8, 8]


@pytest.mark.parametrize("include_first", [True, False], ids=["count-plus-first", "count-only"])
@pytest.mark.parametrize("scenario", scenarios(), ids=lambda row: row["id"])
def test_same_effect_corpus_replays_persisted_chain_without_oracle_reset(scenario, include_first):
    original = deepcopy(scenario)
    sample = deepcopy(scenario)
    if not include_first:
        for turn in sample["turns"]:
            turn["offlineOutput"]["ops"] = [op for op in turn["offlineOutput"]["ops"]
                if not (op["op"] == "recommend" and op.get("mode") == "first")]
    fixed_sample = deepcopy(sample)
    report = asyncio.run(evaluate_conversations([sample], mode="replay", live=False,
        parser_protocol="legacy", repeat=1, concurrency=1))
    assert scenario == original and sample == fixed_sample
    assert report["providerMode"] == "offline"
    assert report["productionReadinessEvidence"] is False
    assert report["skippedScenarios"] == []
    rows = report["turns"]
    assert len(rows) == 4
    failures = [{"id": row["id"], "errors": row["errors"],
        "mismatches": row.get("mismatches"), "stateMismatches": row["stateMismatches"]}
        for row in rows if not row["passed"]]
    for row, turn in zip(rows, sample["turns"]):
        expected_ops = OperationResult.model_validate(turn["offlineOutput"]).model_dump()["ops"]
        refreshing = any(op["op"] == "recommend" or
            (op["op"] == "count" and op["mode"] in {"exact", "delta", "max"})
            for op in expected_ops)
        assert row["recommendationStubCalls"] == int(refreshing), row["id"]
        assert row["stateActual"]["createdGroups"] == 0
        assert row["stateActual"]["pendingRequirements"] == []
        assert row["stateActual"]["selectedAgentIds"] == []
        assert row["stateActual"]["humanIds"] == sorted(sample.get("memberIds", ["owner", "huang", "cha"]))
        if refreshing:
            actual = row["actual"]
            audit = actual["semanticMetrics"]["decisionAudit"]
            assert actual["semanticOperations"] == expected_ops
            assert audit["proposedOperations"] == expected_ops
            assert audit["effectiveOperations"] == expected_ops
            assert audit["noEffectOperationIndices"] == []
            assert audit["outcome"] == "validated"
            assert row["stateActual"]["routingTrace"]["decisionAudit"] == audit
            first = [i for i, op in enumerate(expected_ops)
                if op["op"] == "recommend" and op["mode"] == "first"]
            effects = actual["semanticMetrics"].get("sharedRecommendationEffects", [])
            assert bool(effects) == bool(first)
            if first:
                assert effects[0]["recommendationOperationIndex"] == first[0]
                assert effects[0]["preservesProposalCountAndPage"] is True
        elif turn["expected"]["action"] in {"query", "ignore"}:
            assert not row["businessFieldsChanged"], row["id"]
            assert not row["persistedFieldsChanged"], row["id"]
    # Independent state/call/audit checks above are not skipped by this summary.
    assert not failures, failures


def count(mode, value, evidence, target="agent"):
    return dict(op="count", target=target, mode=mode, value=value, evidence=evidence)


def first(evidence):
    return dict(op="recommend", mode="first", value=None, evidence=evidence)


_NEGATIVE_PROPOSALS = [
    pytest.param("取消Agent目标人数限制", [
        count("clear_target", None, "取消Agent目标人数限制"), first("取消Agent目标人数限制")],
        id="target-withdrawal-is-not-recommendation"),
    pytest.param("可不可以取消Agent上限？", [
        count("clear_max", None, "可不可以取消Agent上限？"), first("可不可以取消Agent上限？")],
        id="cap-withdrawal-is-not-recommendation"),
    pytest.param("Agent人数保持不变", [
        count("keep", None, "Agent人数保持不变"), first("Agent人数保持不变")],
        id="keep-is-not-recommendation"),
    pytest.param("Agent总共三个", [first("Agent总共三个")],
        id="missing-count-is-not-invented"),
    pytest.param("Agent总共三个", [
        count("exact", 4, "Agent总共三个"), first("Agent总共三个")],
        id="wrong-number-is-not-repaired"),
    pytest.param("Agent总共三个", [
        count("exact", 3, "Agent总共三个", target="human"), first("Agent总共三个")],
        id="wrong-subject-is-not-swapped"),
    pytest.param("Agent总共三个", [
        count("exact", 3, "Agent总共三个"), first("Agent总共三个"),
        dict(op="control", mode="create", evidence="Agent总共三个")],
        id="illegal-sibling-is-not-dropped"),
    pytest.param("Agent现在几个？", [
        dict(op="query", mode="status", evidence="Agent现在几个"), first("Agent现在几个")],
        id="question-is-not-recommendation"),
]


@pytest.mark.parametrize("text,operations", _NEGATIVE_PROPOSALS)
@pytest.mark.parametrize("reverse", [False, True], ids=["original-order", "reversed-order"])
def test_invalid_same_effect_sibling_is_atomic_and_never_changes_model_decision(text, operations, reverse):
    context, drafts, resolver = fixture_context(dict(id="same-effect-negative", text=text,
        fixture="mixed", draftOverrides={"targetAgents": 2, "maxAgents": 5, "maxAgentsSource": "explicit"}))
    ops = deepcopy(operations[::-1] if reverse else operations)
    proposal = dict(route="related", draft=1, ask=None, ops=ops)
    original = deepcopy(proposal)
    before = drafts[0].model_dump()
    edit, _ = compile_operations(proposal, context, drafts, resolver)
    assert proposal == original and drafts[0].model_dump() == before
    assert edit.action == "clarify"
    assert not edit.semantic_operations and not edit.refresh_agents
    assert edit.target_agents is None and edit.max_agents is None
    assert not edit.add_references and not edit.remove_references
    assert not edit.clear_limits and not edit.confirm_after_edit
    audit = edit.semantic_metrics["decisionAudit"]
    assert audit["proposedOperations"] == original["ops"]
    assert audit["effectiveOperations"] == [] and audit["outcome"] == "rejected"
