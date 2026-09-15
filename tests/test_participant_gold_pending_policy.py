"""Reviewed oracle policy only; offline temporary state, no network or IM."""
from __future__ import annotations

import asyncio
import copy
import json

import pytest

from scripts.evaluate_participant_conversations import (
    _reviewed_pending_append_allowed, evaluate_conversations, load_scenarios,
)


def reviewed_turn():
    return {
        "text": "再增加一个Agent",
        "expected": {"action": "clarify", "fields": {}, "mutationAllowed": False},
        "routeExpected": "clarify",
        "stateExpected": {"targetAgents": None, "maxAgents": 3,
                          "pendingRequirementCount": 1, "createdGroups": 0},
        "allowClarificationMetadata": True,
        "allowPendingRequirementAppend": True,
        "offlineOutput": {"route": "related", "draft": 1, "ask": None, "ops": [
            {"op": "count", "target": "agent", "mode": "delta", "value": 1,
             "evidence": "再增加一个Agent"}]},
    }


def scenario(*turns):
    return {"id": "reviewed-pending-contract", "fixture": "agent", "turns": list(turns)}


def snapshots():
    before = {"draft": {"pendingRequirements": [
        {"text": "拉王工", "reason": "identity", "messageId": "old", "references": ["王工"]}]}}
    after = copy.deepcopy(before)
    after["draft"]["pendingRequirements"].append({
        "text": "再增加一个Agent", "reason": "count_base", "messageId": "current",
        "quantityTargets": ["agent"],
    })
    return before, after


def allowed(turn=None, *, actual=None, changes=None, business=None, before=None, after=None):
    old, new = snapshots()
    return _reviewed_pending_append_allowed(
        turn or reviewed_turn(), actual or {"action": "clarify"},
        changes or {"pendingRequirements", "revision"}, business or set(),
        before=old if before is None else before, after=new if after is None else after,
        message_id="current")


def test_reviewed_append_keeps_original_strict_score_and_creation_blocker():
    first = reviewed_turn()
    confirm = {"text": "确认建群", "expected": {"action": "confirm", "fields": {}, "mutationAllowed": True},
               "routeExpected": "handled", "stateExpected": {"createdGroups": 0, "pendingRequirementCount": 1,
                                                               "status": "needs_input"}}
    report = asyncio.run(evaluate_conversations([scenario(first, confirm)]))
    row = report["turns"][0]
    assert row["passed"] and row["reviewedPendingRequirementAppendAllowed"], row
    assert row["legacyStrictPassed"] is False
    assert row["legacyStrictFalseMutation"] is True
    assert row["legacyStrictErrors"] == ["false_mutation"]
    assert row["errors"] == [] and row["falseMutation"] is False
    assert row["blockAppendCompatibilityPassed"] is True
    assert row["clarificationMetadataChanged"] is False  # not a seven-field metadata exception
    assert report["turns"][1]["passed"], report["turns"][1]
    assert report["turns"][1]["stateActual"]["createdGroups"] == 0
    assert report["summary"]["legacyStrictPassedTurns"] == 1
    assert report["summary"]["passedTurns"] == 2


def test_unreviewed_default_still_fails_strict_even_with_metadata_optin():
    request = reviewed_turn()
    request.pop("allowPendingRequirementAppend")
    report = asyncio.run(evaluate_conversations([scenario(request)]))
    row = report["turns"][0]
    assert row["passed"] is row["legacyStrictPassed"] is False
    assert row["errors"] == row["legacyStrictErrors"] == ["false_mutation"]
    assert row["blockAppendCompatibilityPassed"] is True


def test_reviewed_append_count_is_asserted_not_inferred_from_observed_state():
    request = reviewed_turn()
    request["stateExpected"]["pendingRequirementCount"] = 2
    report = asyncio.run(evaluate_conversations([scenario(request)]))
    row = report["turns"][0]
    assert row["passed"] is False
    assert "state_mismatch" in row["errors"] and "state_mismatch" in row["legacyStrictErrors"]
    assert row["stateActual"]["pendingRequirementCount"] == 1


@pytest.mark.parametrize("problem", [
    "business", "old_rewrite", "wrong_message", "wrong_source", "query", "false_optin",
    "mutation_gold", "ttl", "other_draft", "field_constraint", "executable_field",
])
def test_reviewed_append_does_not_relax_provenance_scope_business_or_action(problem):
    request, before, after = reviewed_turn(), *snapshots()
    actual, changes, business = {"action": "clarify"}, {"pendingRequirements", "revision"}, set()
    if problem == "business":
        business.add("purpose")
    elif problem == "old_rewrite":
        after["draft"]["pendingRequirements"][0]["references"] = []
    elif problem == "wrong_message":
        after["draft"]["pendingRequirements"][-1]["messageId"] = "other"
    elif problem == "wrong_source":
        after["draft"]["pendingRequirements"][-1]["text"] = "再增加两个Agent"
    elif problem == "query":
        actual["action"] = "query"
    elif problem == "false_optin":
        request["allowPendingRequirementAppend"] = False
    elif problem == "mutation_gold":
        request["expected"]["mutationAllowed"] = True
    elif problem == "ttl":
        changes.add("lastRelatedAt")
    elif problem == "other_draft":
        after["another-draft"] = {"pendingRequirements": []}
    elif problem == "field_constraint":
        after["draft"]["pendingRequirements"][-1]["reason"] = "field_constraint"
    elif problem == "executable_field":
        after["draft"]["pendingRequirements"][-1]["selectedAgentIds"] = ["unexpected"]
    assert not allowed(request, actual=actual, changes=changes, business=business, before=before, after=after)


def test_reviewed_permission_does_not_hide_actual_model_operation_or_business_overedit():
    request = reviewed_turn()
    request["text"] = "群名改为审计组"
    request["offlineOutput"]["ops"] = [
        {"op": "set", "target": "name", "mode": None, "value": "审计组", "evidence": request["text"]}]
    report = asyncio.run(evaluate_conversations([scenario(request)]))
    row = report["turns"][0]
    assert not row["passed"] and not row["legacyStrictPassed"]
    assert row["falseMutationAttempt"] and row["falseMutation"] and row["overEdit"]
    assert "operation_mismatch" in row["errors"] and "over_edit" in row["errors"]
    assert not row["reviewedPendingRequirementAppendAllowed"]


@pytest.mark.parametrize("problem", ["type", "metadata", "mutable", "query", "route", "count_missing", "count_zero", "count_bool"])
def test_loader_rejects_incomplete_or_unsafe_reviewed_pending_policy(tmp_path, problem):
    request = reviewed_turn()
    if problem == "type":
        request["allowPendingRequirementAppend"] = "yes"
    elif problem == "metadata":
        request["allowClarificationMetadata"] = False
    elif problem == "mutable":
        request["expected"]["mutationAllowed"] = True
    elif problem == "query":
        request["expected"]["action"] = "query"
    elif problem == "route":
        request["routeExpected"] = "handled"
    elif problem == "count_missing":
        request["stateExpected"].pop("pendingRequirementCount")
    elif problem == "count_zero":
        request["stateExpected"]["pendingRequirementCount"] = 0
    elif problem == "count_bool":
        request["stateExpected"]["pendingRequirementCount"] = True
    payload = {"schemaVersion": "participant-conversations-eval/1", "split": "development",
               "provenance": "synthetic_gold_policy_test", "scenarios": [scenario(request)]}
    path = tmp_path / "review-policy.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError, match="pending|allowPendingRequirementAppend"):
        load_scenarios(path)
