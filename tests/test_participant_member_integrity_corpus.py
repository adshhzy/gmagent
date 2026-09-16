"""Human-intent development gold plus real prior-state and registrar evidence.

The 换回 role-validation deficiency is disclosed, not xfailed or scored green.
Its separate safety test asserts atomic rejection and blocked creation while
the evaluation report continues to mark both affected turns as failed.
"""
import asyncio
from copy import deepcopy
from pathlib import Path

import pytest

from gmagent.group_formation.participant_operations import OperationResult
from scripts.evaluate_participant_conversations import evaluate_conversations, load_scenarios


PATH = Path(__file__).resolve().parents[1] / "group_formation_eval/conversations_member_request_integrity_20260916_v1.json"
KNOWN_SCENARIO = "member_integrity_replace_then_reverse"


def scenarios():
    return load_scenarios(PATH)[1]


def replay(scenario):
    before = deepcopy(scenario)
    report = asyncio.run(evaluate_conversations([scenario], live=False))
    assert scenario == before
    assert report["skippedScenarios"] == []
    assert report["providerMode"] == "offline"
    assert report["productionReadinessEvidence"] is False
    return report


def test_member_integrity_corpus_fixes_human_intent_before_live_and_no_state_resets():
    payload, samples = load_scenarios(PATH)
    assert payload["split"] == "development" and payload["provenance"].startswith("synthetic_")
    assert len(samples) == 5 and sum(len(s["turns"]) for s in samples) == 20
    for scenario in samples:
        for turn in scenario["turns"]:
            assert not {"fixture", "draftOverrides", "memberIds", "initialDraftOverrides"}.intersection(turn)
            assert len(turn["expectedReaction"]) > 20
            assert "oneOf" not in repr(turn["expected"])
            assert "oneOf" not in repr(turn["stateExpected"])
            output = OperationResult.model_validate(turn["offlineOutput"])
            for operation in output.ops:
                assert operation.evidence in turn["text"]
            registration = turn["registrationExpected"]
            if turn["expected"]["action"] == "confirm":
                assert registration["newCalls"] == 1
                assert registration["humanIds"] == turn["stateExpected"]["humanIds"]
                assert registration["agentIds"] == []
                assert registration["pendingRequirementCount"] == 0
            else:
                assert registration["newCalls"] == 0


@pytest.mark.parametrize("scenario", [s for s in scenarios() if s["id"] != KNOWN_SCENARIO], ids=lambda s: s["id"])
def test_member_integrity_supported_trajectories_use_actual_state_and_sink(scenario):
    report = replay(scenario)
    assert report["passed"], [{"id": r["id"], "errors": r["errors"], "mismatches": r.get("mismatches"),
        "stateMismatches": r["stateMismatches"]} for r in report["turns"] if not r["passed"]]
    for row in report["turns"]:
        assert row["registrationAudit"]["expectedMatches"] is True
        if row["expected"]["action"] == "query":
            assert row["persistedFieldsChanged"] == []
    created = report["turns"][-1]["registrationAudit"]["calls"]
    assert len(created) == 1
    assert created[0]["persistedMatches"] is True
    assert created[0]["hasUnresolvedRequirements"] is False
    assert created[0]["projection"]["humanIds"] == sorted(scenario["turns"][-1]["stateExpected"]["humanIds"])


def test_known_huanhui_deficiency_stays_failed_and_never_creates_wrong_roster():
    scenario = next(s for s in scenarios() if s["id"] == KNOWN_SCENARIO)
    report = replay(scenario)
    rows = report["turns"]
    assert not report["passed"]
    assert [r["id"] for r in rows if not r["passed"]] == [KNOWN_SCENARIO + ":3", KNOWN_SCENARIO + ":4"]
    assert rows[2]["actual"]["semanticMetrics"]["rejectionCode"] == "identity"
    assert rows[2]["actual"]["semanticMetrics"]["decisionAudit"]["effectiveOperations"] == []
    assert rows[2]["stateActual"]["humanIds"] == rows[1]["stateActual"]["humanIds"]
    assert rows[2]["stateActual"]["pendingRequirementCount"] == 1
    assert rows[3]["stateActual"]["createdGroups"] == 0
    assert rows[3]["registrationAudit"]["newCalls"] == 0
    assert rows[3]["registrationAudit"]["expectedMatches"] is False
    assert report["summary"]["passedTurns"] == 2
    assert report["summary"]["registrationAudit"]["actualRegistrarCalls"] == 0


def test_whole_member_integrity_report_preserves_known_failures_without_scoring_exemptions():
    report = asyncio.run(evaluate_conversations(scenarios(), live=False))
    assert report["summary"]["turnRuns"] == 20
    assert report["summary"]["passedTurns"] == 18
    assert report["passed"] is False
    assert report["summary"]["registrationAudit"]["actualRegistrarCalls"] == 4
    assert report["summary"]["registrationAudit"]["expectedMismatchTurns"] == 1
