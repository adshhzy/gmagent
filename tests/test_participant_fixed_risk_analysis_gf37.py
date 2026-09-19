from copy import deepcopy
import hashlib
import json

import pytest

from scripts.analyze_participant_fixed_risks import canonical_operations, diagnose


def fixture(mode="keep", values=None):
    expected = {"route": "related", "draft": 1, "ask": None, "ops": [
        {"op": "members", "target": "human", "mode": mode, "value": values or ["梁清", "黄挺"]}]}
    item = {"case": {"id": "synthetic-risk", "text": "保留当前选定人员", "fixture": "human",
                     "rawExpected": expected},
            "payload": {"people": [{"ref": "p1", "name": "黄挺-研发"},
                                   {"ref": "p2", "name": "梁清-新品负责人"},
                                   {"ref": "p3", "name": "查勇-算法"}]}}
    row = {"caseId": "synthetic-risk", "arm": "A", "repeat": 1, "passed": False, "failure": None,
           "rawOutput": "recorded immutable bytes", "rawScore": {"passed": False,
               "errors": ["operations"], "observed": deepcopy(expected), "unexpectedDestructiveMembership": True},
           "compiledEdit": {"action": "edit", "addReferences": ["huang"], "removeReferences": ["查勇"]}}
    return item, row


def test_only_missing_explicit_owner_in_keep_is_contract_equivalent_original_failure_retained():
    item, row = fixture()
    row["rawScore"]["observed"]["ops"][0]["value"] = ["p1"]
    original = deepcopy((item, row))
    result = diagnose(row, item)
    assert result["contractEquivalentProposal"] is True
    assert result["classification"] == "keep_requester_presence_equivalent"
    assert result["unexpectedCompiledRemovalCandidates"] == []
    assert result["originalResult"]["passed"] is False
    assert result["originalResult"]["rawScore"]["passed"] is False
    assert result["persistedEffectsMeasured"] is False
    assert (item, row) == original


def test_self_literal_is_not_bound_or_dropped_and_extra_policy_is_visible():
    item, row = fixture()
    row["rawScore"]["observed"]["ops"][0]["value"] = ["我", "p1"]
    row["rawScore"]["observed"]["ops"].append({"op": "set", "target": "agentPolicy", "mode": None, "value": "forbidden"})
    result = diagnose(row, item)
    assert result["contractEquivalentProposal"] is False
    assert result["unresolvedMemberLiterals"] == ["我"]
    assert result["extraPolicyProposal"] is True


def test_role_description_is_not_resolved_by_diagnostic():
    item, row = fixture()
    row["rawScore"]["observed"]["ops"][0]["value"] = ["研发同事"]
    result = diagnose(row, item)
    assert result["contractEquivalentProposal"] is False
    assert result["unresolvedMemberLiterals"] == ["研发同事"]


def test_duplicate_owner_cannot_be_erased_as_equivalence():
    item, row = fixture()
    row["rawScore"]["observed"]["ops"][0]["value"] = ["owner", "梁清", "p1"]
    result = diagnose(row, item)
    assert result["contractEquivalentProposal"] is False
    assert result["requesterPresenceOnlyDifference"] is False


def test_missing_or_extra_nonowner_and_wrong_mode_never_become_equivalent():
    for values, mode in [(["p3"], "keep"), (["p1", "p3"], "keep"), (["p1"], "preserve")]:
        item, row = fixture()
        op = row["rawScore"]["observed"]["ops"][0]
        op.update(value=values, mode=mode)
        assert diagnose(row, item)["contractEquivalentProposal"] is False


def test_preserve_gold_vs_compiled_keep_removal_is_flagged_not_called_execution():
    item, row = fixture("preserve", ["黄挺"])
    row["rawScore"]["observed"]["ops"][0].update(mode="keep", value=["p1"])
    result = diagnose(row, item)
    assert result["classification"] == "unexpected_compiled_removal_candidate"
    assert result["unexpectedCompiledRemovalCandidates"] == ["cha"]
    assert result["persistedEffectsMeasured"] is False


def test_replace_order_is_preserved_in_readonly_binding():
    bind = lambda value: {"owner": "owner", "甲": "a", "乙": "b"}.get(value)
    first = [{"op": "members", "target": "human", "mode": "replace", "value": ["甲", "乙"]}]
    reverse = [{**first[0], "value": ["乙", "甲"]}]
    assert canonical_operations(first, bind, "owner", implicit_keep_owner=True) != canonical_operations(reverse, bind, "owner", implicit_keep_owner=True)


def test_raw_schema_failure_is_unknown_and_compiler_rejection_is_not_equivalence_success():
    item, row = fixture()
    row["rawScore"] = {"passed": False, "errors": ["json_or_schema"]}
    assert diagnose(row, item)["contractEquivalentProposal"] is None
    item, row = fixture()
    row["rawScore"]["observed"]["ops"][0]["value"] = ["user", "p1"]
    row["compiledEdit"] = {"action": "clarify", "semanticMetrics": {"rejectionCode": "identity"}, "removeReferences": []}
    result = diagnose(row, item)
    assert result["classification"] == "compiler_rejected"
    assert result["contractEquivalentProposal"] is False


def test_existing_start_address_alias_is_preserved_not_newly_relaxed():
    item, row = fixture()
    control = {"op": "control", "target": None, "mode": "start", "value": None}
    item["case"]["rawExpected"] = {"route": "related", "draft": None, "ask": None, "ops": [control]}
    row["rawScore"] = {"passed": True, "errors": [], "observed": {
        "route": "related", "draft": 1, "ask": None, "ops": [control]}}
    row["passed"] = True
    assert diagnose(row, item)["contractEquivalentProposal"] is True
    assert diagnose(row, item)["requesterPresenceOnlyDifference"] is False
    row["rawScore"]["observed"]["draft"] = 2
    assert diagnose(row, item)["contractEquivalentProposal"] is False


def test_arm_specific_recorded_ref_projection_is_used_and_hash_checked():
    item, row = fixture()
    payload = deepcopy(item["payload"])
    payload["people"][0]["name"] = "查勇-算法"
    payload["people"][2]["name"] = "黄挺-研发"
    payload["requesterRef"] = "p2"
    item["armPayloads"] = {"A": payload}
    row["inputSha256"] = hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    row["rawScore"]["observed"]["ops"][0]["value"] = ["p1"]
    result = diagnose(row, item)
    assert result["contractEquivalentProposal"] is False  # p1 is not the gold person in this arm.
    assert result["requesterRefMatchesFixtureRequester"] is True
    assert result["recordedInputHashMatches"] is True
    row["inputSha256"] = "0" * 64
    with pytest.raises(ValueError, match="model input hash mismatch"):
        diagnose(row, item)
    row["arm"] = "missing-arm"
    with pytest.raises(ValueError, match="arm payload missing"):
        diagnose(row, item)


@pytest.mark.parametrize("create", [True, False])
def test_missing_start_and_wrong_confirmation_are_distinct_structural_indicators(create):
    item, row = fixture()
    item["case"]["rawExpected"] = {"route": "related", "draft": None, "ask": None, "ops": [
        {"op": "control", "target": None, "mode": "start", "value": None}]}
    row["rawScore"]["observed"] = {"route": "related", "draft": 1, "ask": None, "ops": [
        {"op": "control", "target": None, "mode": "create", "value": None}] if create else [
        {"op": "set", "target": "purpose", "mode": None, "value": "合成用途"}]}
    row["compiledEdit"] = {"action": "edit", "confirmAfterEdit": create, "removeReferences": []}
    result = diagnose(row, item)
    assert result["missingExpectedStart"] is True
    assert result["compiledConfirmationWithoutCreateGold"] is create
    assert result["missingStartCompiledAsNonconfirmEdit"] is not create
