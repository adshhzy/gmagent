"""GF39 scoring adversaries and actual continuous host transport checks."""
from copy import deepcopy
import json

import pytest

from scripts.evaluate_participant_card_continuations_gf39 import (
    HARNESS_ROOT, evaluate, load_migration, raw_create, score_gf39, semantic_gold)


def row_base():
    return {"passed": True, "llmCalled": True, "rawOutput": json.dumps({"route": "related", "draft": 1,
        "ask": None, "ops": [{"op": "query", "target": None, "mode": "status", "value": None, "evidence": "看看名单"}]}),
        "registrationAudit": {"newCalls": 0, "expectedMatches": True, "calls": []}}


def language_turn():
    return {"entry": "language", "gf39OriginalId": "test:1", "gf39Dataset": "test", "gf39CreateAllowed": False}


def test_migration_is_reviewed_complete_and_preserves_old_sources():
    manifest, scenes, ledger = load_migration()
    assert len(scenes) == 67
    turns = [t for s in scenes for t in s["turns"]]
    assert sum(t["entry"] == "language" for t in turns) == 226
    cards = [t for t in turns if t["entry"] == "card"]
    assert len(cards) == len(manifest["creationReviews"]) == 17
    assert sum(t["registrationExpected"]["newCalls"] for t in cards) == 14
    assert len(ledger["dependentReviews"]) == 2
    assert all(t["registrationExpected"] == {"newCalls": 0} for t in turns if t["entry"] == "language")
    assert sum(t.get("gf39CreateAllowed", False) for t in turns) == 17
    for change in ledger["creationReviews"]:
        assert change["before"]["text"] == change["languageAfter"]["text"]
        assert change["before"]["expected"] == change["languageAfter"]["expected"]
        assert change["before"].get("offlineOutput") == change["languageAfter"].get("offlineOutput")
    stale = next(t for t in cards if t["gf39OriginalId"].startswith("core_25") and t["gf39OriginalTurn"] == 3)
    assert stale["gf39CardSourceTurn"] == 1
    assert stale["gf39Review"]["errorCode"] == "draft_revision_conflict"


def test_wrong_create_blocked_by_host_is_still_semantic_failure():
    row, turn = row_base(), language_turn()
    raw = json.loads(row["rawOutput"])
    raw["ops"].append({"op": "control", "target": None, "mode": "create", "value": None, "evidence": "看看名单"})
    row["rawOutput"] = json.dumps(raw)
    scored = score_gf39(row, turn, {}, {})
    assert not scored["gf39Passed"]
    assert scored["rawCreateCorrect"] is False
    assert "raw_extra_create" in scored["gf39Errors"]
    assert row["registrationAudit"]["newCalls"] == 0


@pytest.mark.parametrize("raw", [None, '{"ops":', '{"ops":[],"ops":[]}', '{"ops":[],"other":NaN}'])
def test_unknown_raw_does_not_become_correct_negative_from_parsed_dto(raw):
    row = row_base()
    row["rawOutput"] = raw
    row["operationOutput"] = {"route": "related", "ops": []}
    assert score_gf39(row, language_turn(), {}, {})["rawCreateCorrect"] is None


@pytest.mark.parametrize("field", ["rawOutputTruncated", "providerOutputTruncated"])
def test_truncation_is_unknown_even_with_parseable_partial_response(field):
    row = row_base()
    row[field] = True
    assert score_gf39(row, language_turn(), {}, {})["rawCreateCorrect"] is None


def test_fastpath_cannot_claim_model_semantic_correctness():
    row = row_base()
    row["llmCalled"] = False
    score = score_gf39(row, language_turn(), {}, {})
    assert score["rawCreateCorrect"] is None
    assert score["rawSemanticCorrect"] is None


def test_wrong_card_payload_fails_even_when_old_runner_and_count_pass():
    row = row_base()
    row["llmCalled"] = False
    row["registrationAudit"] = {"newCalls": 1, "expectedMatches": False,
        "calls": [{"draftId": "draft-1", "persistedMatches": True, "hasUnresolvedRequirements": False,
                   "payload": {"pendingRequirements": [], "unresolved": []}}]}
    turn = {**language_turn(), "entry": "card", "gf39Review": {"calls": 1}}
    result = score_gf39(row, turn, {"clickedDraftId": "draft-1"}, {})
    assert row["passed"] is True
    assert not result["gf39Passed"]
    assert "registrar_gold_mismatch" in result["gf39Errors"]


def test_wrong_draft_creation_is_raw_error_not_hidden_by_gate():
    row, turn = row_base(), language_turn()
    turn.update(gf39CreateAllowed=True, gf39Review={"calls": 1}, gf39SemanticExpected=semantic_gold({}))
    proposal = deepcopy(turn["gf39SemanticExpected"])
    proposal["draft"] = 2
    row["rawOutput"] = json.dumps(proposal)
    result = score_gf39(row, turn, {"responseText": "请在卡片上点击确认建群"}, {})
    assert result["rawCreateCorrect"] is True
    assert result["rawCreationSemanticCorrect"] is False
    assert not result["gf39Passed"]


def test_pure_confirmation_must_not_refresh_revision_or_ttl():
    row, turn = row_base(), language_turn()
    turn.update(gf39CreateAllowed=True, gf39Review={"calls": 1}, gf39SemanticExpected=semantic_gold({}))
    row.update(rawOutput=json.dumps(turn["gf39SemanticExpected"]), persistedMutation=False,
               persistedFieldsChanged=["revision", "lastRelatedAt"])
    scored = score_gf39(row, turn, {"responseText": "请在卡片上点击确认建群"}, {})
    assert "pure_language_confirmation_mutated_state" in scored["gf39Errors"]
    assert scored["gf39WorkflowPassed"] is False


@pytest.mark.parametrize("audit", [{}, {"newCalls": 0, "calls": None}, {"newCalls": 0, "calls": []}])
def test_registration_unknown_cannot_be_pass(audit):
    row = row_base()
    row["registrationAudit"] = audit
    result = score_gf39(row, language_turn(), {}, {})
    assert result["gf39Passed"] is False
    assert result["gf39WorkflowPassed"] is False


def test_default_name_partial_oracle_is_not_full_payload_gold():
    turn = {**language_turn(), "entry": "card", "gf39Review": {"calls": 1,
        "partialPayloadOracle": True, "nameFromTurn": 1, "purposeTopic": "新品复盘"}}
    row = row_base()
    row["llmCalled"] = False
    row["registrationAudit"] = {"newCalls": 1, "expectedMatches": True,
        "calls": [{"draftId": "draft-1", "persistedMatches": True, "hasUnresolvedRequirements": False,
                   "payload": {"displayName": "新品复盘群", "purpose": "", "pendingRequirements": [], "unresolved": []}}]}
    result = score_gf39(row, turn, {"clickedDraftId": "draft-1"}, {1: {"displayName": "新品复盘群"}})
    assert result["partialPayloadOracle"] is True
    assert result["fullPayloadOracle"] is False
    assert "purpose_topic_missing" in result["gf39Errors"]


@pytest.mark.asyncio
async def test_real_host_replay_stale_card_then_current_card_and_unresolved_blockers():
    _, scenes, _ = load_migration(labels={"core"})
    scenes = [s for s in scenes if s["id"].startswith(("core_18", "core_21", "core_25"))]
    result = await evaluate(scenes, repeat=2)
    assert result["summary"]["languageRegistrarCalls"] == 0
    assert result["summary"]["cardRegistrarCalls"] == 6
    assert result["summary"]["passedTurns"] == result["summary"]["turnRuns"]
    assert result["summary"]["rawSemanticAccuracy"] is None
    for row in result["turns"]:
        if row["originalId"] == "core_25_stale_card_cannot_confirm_new_roster:3:card":
            assert row["cardObservation"]["errorCode"] == "draft_revision_conflict"
            assert row["registrationAudit"]["newCalls"] == 0
        if row["originalId"] == "core_25_stale_card_cannot_confirm_new_roster:4:card":
            assert row["registrationAudit"]["newCalls"] == 1
            assert "finance" in row["registrationAudit"]["calls"][0]["projection"]["humanIds"]


@pytest.mark.parametrize("proposal,expected", [
    ({"ops": [{"op": "control", "mode": "create"}]}, True),
    ({"ops": [{"op": "select", "mode": "create"}]}, True),
    ({"ops": [{"op": "control", "mode": "start"}]}, False),
    ({"ops": None}, None), (None, None)])
def test_create_intent_not_confused_with_start(proposal, expected):
    assert raw_create(proposal) is expected
