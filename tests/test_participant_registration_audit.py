"""Append-only Mock registrar evidence; no historical scoring changes or IM."""
from __future__ import annotations

import asyncio
from copy import deepcopy
import json

import pytest

from scripts.evaluate_participant_conversations import (
    _registration_audit, evaluate_conversations, load_scenarios, summarize_registration_audits,
)


def payload(*humans, **extra):
    return {"id": "draft-1", "displayName": "合成测试群", "purpose": "项目讨论",
            "participants": [{"kind": "human", "directoryId": identifier} for identifier in humans],
            "pendingRequirements": [], "unresolved": [], **extra}


def audit(sink, *, saved=None, expected=None, explicit=None, calls_before=0, calls=None):
    return _registration_audit(calls if calls is not None else [
        {"call": 1, "repeatedDraftCall": False, "payload": sink}],
        calls_before=calls_before, persisted={} if saved is False else {"draft-1": saved or sink},
        state_expected=expected or {}, registration_expected=explicit)


def test_registration_roster_detects_missing_person_even_when_creation_allowed():
    actual = payload("owner", "cha")
    result = audit(actual, expected={"createdGroups": 1, "humanIds": ["owner", "cha", "shilei"]})
    assert result["calls"][0]["payload"]["participants"] == actual["participants"]
    assert result["calls"][0]["persistedMatches"] is True
    assert result["expectedMatches"] is False
    assert result["expectedMismatches"] == [{"call": 1, "field": "humanIds",
        "expected": ["owner", "cha", "shilei"], "actual": ["cha", "owner"]}]
    assert result["affectsLegacyScore"] is False


def test_registration_sink_is_not_replaced_with_later_persisted_draft():
    sink, later = payload("owner", "cha"), payload("owner", "cha", "shilei")
    result = audit(sink, saved=later, expected={"humanIds": ["owner", "cha", "shilei"]})
    assert result["calls"][0]["projection"]["humanIds"] == ["cha", "owner"]
    assert result["calls"][0]["persistedMatches"] is False
    assert result["expectedMatches"] is False


def test_registration_projects_agent_ids_and_pending_requirements_independently():
    sink = payload("owner", pendingRequirements=[{"text": "把合成成员加上"}])
    sink["participants"].append({"kind": "agent", "directoryId": "research"})
    result = audit(sink, explicit={"newCalls": 1, "agentIds": ["research"], "pendingRequirementCount": 0})
    assert result["expectedMatches"] is False
    assert result["calls"][0]["projection"]["agentIds"] == ["research"]
    assert result["calls"][0]["hasUnresolvedRequirements"] is True
    summary = summarize_registration_audits([{"registrationAudit": result}])
    assert summary["actualRegistrarCalls"] == summary["callsWithUnresolvedRequirements"] == 1
    assert summary["expectedMismatchTurns"] == summary["expectedMismatchCalls"] == 1


def test_registration_has_real_call_counts_not_unique_id_counts():
    original, second = payload("owner"), payload("owner", "cha")
    calls = [{"call": 1, "repeatedDraftCall": False, "payload": original},
             {"call": 2, "repeatedDraftCall": True, "payload": second}]
    saved = deepcopy(calls)
    result = audit(second, calls=calls, calls_before=1, explicit={"newCalls": 0})
    assert result["newCalls"] == 1 and result["totalCalls"] == 2
    assert result["repeatedDraftCalls"] == 1
    assert result["calls"][0]["call"] == 2
    assert result["expectedMatches"] is False
    assert calls == saved


def test_absent_registration_is_unknown_unless_explicit_new_call_oracle():
    assert audit(None, calls=[]) ["expectedMatches"] is None
    assert audit(None, calls=[], explicit={"newCalls": 0})["expectedMatches"] is True
    assert audit(None, calls=[], explicit={"newCalls": 1})["expectedMatches"] is False
    assert audit(payload("owner"), saved=False)["calls"][0]["persistedMatches"] is None


def test_extra_runtime_metadata_is_not_exported():
    result = audit(payload("owner", providerConfiguration={"private": "synthetic-marker"}, updatedAt=123))
    assert "providerConfiguration" not in result["calls"][0]["payload"]
    assert "updatedAt" not in result["calls"][0]["payload"]


def scenario(*, wrong_audit=False):
    return {"id": "registration-audit-confirm", "fixture": "human", "turns": [
        {"text": "确认建群", "expected": {"action": "confirm", "fields": {}, "mutationAllowed": True},
         "stateExpected": {"createdGroups": 1, "humanIds": ["owner", "huang", "cha"]},
         "routeExpected": "handled", "registrationExpected": {"newCalls": 1,
         "humanIds": ["owner", "huang", "cha", "shilei"] if wrong_audit else ["owner", "huang", "cha"]}},
        {"text": "今天中午吃什么", "expected": {"action": "ignore", "fields": {}, "mutationAllowed": False},
         "stateExpected": {"createdGroups": 1}, "registrationExpected": {"newCalls": 0}}]}


def test_actual_replay_exports_first_call_payload_and_later_noncreation_turn():
    report = asyncio.run(evaluate_conversations([scenario()], live=False))
    first, second = report["turns"]
    assert first["passed"], first
    assert first["registrationAudit"]["newCalls"] == 1
    assert first["registrationAudit"]["calls"][0]["projection"]["humanIds"] == ["cha", "huang", "owner"]
    assert first["registrationAudit"]["calls"][0]["payload"]["status"] == "created"
    assert first["registrationAudit"]["calls"][0]["persistedMatches"] is True
    assert second["registrationAudit"]["newCalls"] == 0
    assert second["registrationAudit"]["totalCalls"] == 1
    assert report["summary"]["registrationAudit"]["actualRegistrarCalls"] == 1


def test_registration_diagnostics_never_mutate_primary_scoring():
    report = asyncio.run(evaluate_conversations([scenario(wrong_audit=True)], live=False))
    row = report["turns"][0]
    assert row["registrationAudit"]["expectedMatches"] is False
    assert row["passed"] is True and row["errors"] == []
    assert row["unexpectedCreation"] is False
    assert report["summary"]["registrationAudit"]["expectedMismatchTurns"] == 1


@pytest.mark.parametrize("invalid", [None, {}, {"status": "created"}, {"newCalls": True},
    {"newCalls": -1}, {"humanIds": "owner"}, {"agentIds": [1]}, {"purpose": 1}])
def test_registration_expected_loader_rejects_invalid_diagnostics(tmp_path, invalid):
    data = {"schemaVersion": "participant-conversations-eval/1", "split": "development",
            "provenance": "synthetic_tests", "scenarios": [scenario()]}
    data["scenarios"][0]["turns"][0]["registrationExpected"] = invalid
    path = tmp_path / "synthetic.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="registrationExpected"):
        load_scenarios(path)


def test_isolated_mode_does_not_claim_sink_evidence():
    report = asyncio.run(evaluate_conversations([scenario()], mode="isolated", live=False))
    assert all("registrationAudit" not in row for row in report["turns"])
    assert report["summary"]["registrationAudit"]["actualRegistrarCalls"] == 0
    assert report["summary"]["registrationAudit"]["measuredReplayTurns"] == 0
