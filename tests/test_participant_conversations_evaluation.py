"""Evaluator contracts; synthetic fixtures only, no network or user database."""
from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path

import pytest

from scripts.evaluate_participant_conversations import (
    _block_append_compatibility_allowed, _clarification_metadata_allowed,
    evaluate_conversations, load_scenarios, score_state,
)


def operation(text, op="count", target="agent", mode="exact", value=4, *, draft=1):
    return {"route": "related", "draft": draft, "ops": [
        {"op": op, "target": target, "mode": mode, "value": value, "evidence": text}], "ask": None}


def turn(text, *, action="edit", fields=None, allowed=(), mutation=True, output=None, state=None, route="handled", **kwargs):
    result = {"text": text, "expected": {"action": action, "fields": fields or {},
        "allowedMutationFields": list(allowed), "mutationAllowed": mutation},
        "stateExpected": state or {}, "routeExpected": route, **kwargs}
    if output is not None:
        result["offlineOutput"] = output
    return result


def scenario(*turns, fixture="agent", **kwargs):
    return {"id": "synthetic-conversation", "category": "runner_contract", "fixture": fixture,
            "turns": list(turns), **kwargs}


def evaluate(*scenarios, **kwargs):
    return asyncio.run(evaluate_conversations(list(scenarios), **kwargs))


def test_replay_uses_real_prior_state_for_exact_then_delta():
    def legal_scenario(*turns, **kwargs):
        return scenario(*turns, draftOverrides={"maxAgents": 8, "maxAgentsSource": "explicit"}, **kwargs)
    first, second = "Agent改成4个", "再增加一个Agent"
    report = evaluate(legal_scenario(
        turn(first, fields={"targetAgents": 4}, allowed=("maxAgents", "refreshAgents", "agentPolicy"),
             output=operation(first), state={"targetAgents": 4, "proposalCounts": [4, 4, 4]}),
        turn(second, fields={"targetAgents": 5}, allowed=("maxAgents", "refreshAgents", "agentPolicy"),
             output=operation(second, mode="delta", value=1), state={"targetAgents": 5, "proposalCounts": [5, 5, 5]})))
    assert report["passed"], report["turns"]
    assert report["summary"]["llmCalledTurns"] == 0
    assert report["summary"]["semanticRequestedTurns"] == 2
    assert report["summary"]["languageAccuracy"] is None
    assert report["summary"]["recommendationStubCalls"] == 2
    assert report["turns"][1]["stateActual"]["revision"] == report["turns"][0]["stateActual"]["revision"] + 1


def test_replay_does_not_reset_failed_state_to_gold():
    first, second = "Agent改成4个", "再增加一个Agent"
    report = evaluate(scenario(
        turn(first, fields={"targetAgents": 4}, output={"route": "unrelated", "draft": None, "ops": [], "ask": None},
             state={"targetAgents": 4}),
        turn(second, fields={"targetAgents": 5}, output=operation(second, mode="delta", value=1), state={"targetAgents": 5})))
    assert not report["passed"]
    assert report["turns"][0]["stateActual"]["targetAgents"] is None
    assert report["turns"][1]["stateActual"]["targetAgents"] is None
    assert report["turns"][1]["rejectionCode"] == "count_base"
    assert report["turns"][1]["upstreamContaminated"] is True
    assert report["turns"][1]["firstFailureTurn"] == 1


def test_offline_missing_semantic_output_never_calls_network(monkeypatch):
    async def forbidden(*args, **kwargs):
        raise AssertionError("network must not be called offline")
    monkeypatch.setattr("gmagent.structured_llm.run_structured_skill", forbidden)
    report = evaluate(scenario(turn("可以把Agent上限调到4吗？", fields={"maxAgents": 4})))
    row = report["turns"][0]
    assert not row["passed"] and "semantic_unavailable" in row["errors"]
    assert row["llmCalled"] is False
    assert row["stateActual"]["maxAgents"] == 3


def test_readonly_query_uses_projection_without_persisting_revision():
    text = "比较方案1和3"
    report = evaluate(scenario(turn(text, action="query", mutation=False,
        fields={"queryKind": "compare", "queryProposals": [1, 3]},
        output=operation(text, op="query", target=None, mode="compare", value=[1, 3]),
        state={"revision": 3})))
    row = report["turns"][0]
    assert report["passed"], row
    assert row["persistedMutation"] is False
    assert report["summary"]["falseMutationRate"] == 0


def test_expired_ordinary_chat_does_not_request_semantics():
    report = evaluate(scenario(turn("午饭吃什么", action="ignore", mutation=False,
        route="fallback", state={"revision": 3}), draftAgeSeconds=600))
    assert report["passed"], report["turns"]
    assert report["summary"]["semanticRequestedTurns"] == 0


def test_advance_seconds_expires_actual_state_without_waiting():
    report = evaluate(scenario(
        turn("暂停建群", action="pause", state={"dialogueState": "paused"}),
        turn("午饭吃什么", action="ignore", mutation=False, route="fallback", advanceSeconds=600)))
    assert report["passed"], report["turns"]
    assert report["elapsedSeconds"] < 5


def test_wrong_actor_does_not_take_owner_draft():
    report = evaluate(scenario(turn("Agent改成4个", action="ignore", mutation=False, route="fallback",
                                    requesterId="finance", state={"draftCount": 0})))
    assert report["passed"], report["turns"]
    assert report["summary"]["semanticRequestedTurns"] == 0


def test_old_reply_revision_is_rejected_without_calling_model():
    report = evaluate(scenario(
        turn("Agent上限改为4", fields={"maxAgents": 4}, allowed=("agentPolicy", "refreshAgents")),
        turn("Agent上限改为5", fields={"maxAgents": 5}, allowed=("agentPolicy", "refreshAgents")),
        turn("确认建群", action="clarify", mutation=False, route="clarify", replyToTurn=1,
             state={"maxAgents": 5, "createdGroups": 0})))
    assert report["passed"], report["turns"]
    assert report["turns"][2]["compilerMode"] == "stale_revision"
    assert not report["turns"][2]["semanticRequested"]


def test_mutating_turn_extra_field_counts_as_overedit():
    report = evaluate(scenario(turn("群名叫技术研究群", fields={"displayName": "技术研究群"},
        output={"route": "related", "draft": 1, "ask": None, "ops": [
            {"op": "set", "target": "name", "mode": None, "value": "技术研究群", "evidence": "群名叫技术研究群"}]})))
    # Deliberately narrower intent oracle: remove an actual expected title to
    # exercise scorer over-edit handling without inventing a model prediction.
    from scripts.evaluate_participant_conversations import summarize
    row = report["turns"][0]
    row["overEdit"] = True
    summary = summarize([row], live=False, mode="replay")
    assert summary["overEditRate"] == 1
    assert summary["anyUnauthorizedMutationRate"] == 1


def test_live_calls_real_pipeline_only_when_needed_and_captures_usage():
    def legal_scenario(*turns, **kwargs):
        return scenario(*turns, draftOverrides={"maxAgents": 8, "maxAgentsSource": "explicit"}, **kwargs)
    from gmagent.group_formation.participant_operations import OperationResult
    calls = []
    async def provider(payload, **kwargs):
        calls.append(payload)
        assert kwargs["timeout_seconds"] == 3 and kwargs["retry_limit"] == 0
        assert kwargs["max_output_tokens"] == 1024  # GF33 explicit production/evaluation default.
        result = kwargs["parse_output"](json.dumps(operation(payload["text"]), ensure_ascii=False))
        assert isinstance(result, OperationResult)
        return result, {"provider": "synthetic-test-provider", "usage": {"input_tokens": 40, "output_tokens": 20}}
    text = "Agent改成4个"
    report = evaluate(legal_scenario(turn(text, fields={"targetAgents": 4},
        allowed=("maxAgents", "refreshAgents", "agentPolicy"))), live=True, caller=provider)
    assert report["passed"], report["turns"]
    assert len(calls) == 1 and report["summary"]["llmCallRatio"] == 1
    assert report["summary"]["tokenUsage"]["inputTokens"] == 40
    assert report["turns"][0]["rawOutput"]


def test_live_provider_failure_is_not_silently_scored_as_good_clarification():
    async def provider(*args, **kwargs):
        raise TimeoutError("synthetic timeout")
    report = evaluate(scenario(turn("Agent改成4个", action="clarify", mutation=False,
                                   route="clarify")), live=True, caller=provider)
    assert not report["passed"]
    assert "timeout" in report["turns"][0]["errors"]


def test_concurrent_scenarios_have_separate_provider_contexts():
    def legal_scenario(*turns, **kwargs):
        return scenario(*turns, draftOverrides={"maxAgents": 8, "maxAgentsSource": "explicit"}, **kwargs)
    async def provider(payload, **kwargs):
        await asyncio.sleep(.01)
        number = 4 if "4" in payload["text"] else 5
        return kwargs["parse_output"](json.dumps(operation(payload["text"], value=number))), {}
    first = legal_scenario(turn("Agent改成4个", fields={"targetAgents": 4}, allowed=("maxAgents", "refreshAgents", "agentPolicy")))
    second = legal_scenario(turn("Agent改成5个", fields={"targetAgents": 5}, allowed=("maxAgents", "refreshAgents", "agentPolicy")))
    second["id"] = "separate"
    report = evaluate(first, second, live=True, caller=provider, concurrency=2)
    assert report["passed"], report["turns"]
    assert [row["stateActual"]["targetAgents"] for row in report["turns"]] == [4, 5]


def test_replay_rejects_per_turn_gold_state_reset():
    with pytest.raises(ValueError, match="forbids turn-level"):
        evaluate(scenario(turn("Agent改成4个", draftOverrides={"targetAgents": 4})))


def test_unknown_capability_skips_without_success_credit():
    report = evaluate(scenario(turn("x"), requiresCapability="real_invitation_acceptance"))
    assert report["summary"]["turnRuns"] == 0
    assert report["summary"]["turnSuccessRate"] is None
    assert report["passed"] is False
    assert report["skippedScenarios"][0]["capabilities"] == ["real_invitation_acceptance"]


def test_isolated_mode_is_explicitly_not_continuous_state():
    def legal_scenario(*turns, **kwargs):
        return scenario(*turns, draftOverrides={"maxAgents": 8, "maxAgentsSource": "explicit"}, **kwargs)
    text = "Agent改成4个"
    report = evaluate(legal_scenario(turn(text, fields={"targetAgents": 4},
        allowed=("maxAgents", "refreshAgents", "agentPolicy"), output=operation(text))), mode="isolated")
    assert report["passed"], report["turns"]
    assert report["turns"][0]["stateEvaluation"] is False
    assert report["summary"]["languageAccuracy"] is None


def test_temporary_database_is_removed_and_environment_restored(monkeypatch):
    from gmagent.integration_store import IntegrationStore
    original = IntegrationStore.__init__
    paths = []
    def capture(self, path):
        paths.append(Path(path))
        original(self, path)
    monkeypatch.setattr(IntegrationStore, "__init__", capture)
    monkeypatch.setenv("GM_GROUP_PROVISIONING_MODE", "production-sentinel")
    evaluate(scenario(turn("谢谢", action="ignore", mutation=False, route="fallback")))
    assert paths and all(not path.exists() for path in paths)
    import os
    assert os.environ["GM_GROUP_PROVISIONING_MODE"] == "production-sentinel"


def test_loader_rejects_nonsynthetic_and_duplicate_ids(tmp_path):
    path = tmp_path / "cases.json"
    data = {"schemaVersion": "participant-conversations-eval/1", "split": "development",
            "provenance": "production_export", "scenarios": [scenario(turn("x"))]}
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="synthetic"):
        load_scenarios(path)
    data["provenance"] = "synthetic_tests"
    data["scenarios"] *= 2
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="unique"):
        load_scenarios(path)


def test_state_subset_supports_contains_and_oneof():
    assert not score_state({"references": {"contains": ["黄挺"], "notContains": ["张三"]},
                            "status": {"oneOf": ["ready", "needs_input"]}},
                           {"references": ["黄挺", "查勇"], "status": "ready"})
    assert score_state({"targetAgents": 3}, {"targetAgents": 4})


def test_real_module_start_clarification_does_not_create_draft(monkeypatch):
    from gmagent.group_formation.participants import ParticipantEdit, ParticipantFormationService
    async def clarify(self, *args, **kwargs):
        return ParticipantEdit(action="clarify"), "llm_ops_ambiguous"
    monkeypatch.setattr(ParticipantFormationService, "interpret", clarify)
    report = evaluate(scenario(turn("帮忙建一个群", action="clarify", mutation=False,
        route="clarify", state={"draftCount": 0}), fixture="start"))
    assert report["passed"], report["turns"]
    assert not report["turns"][0]["persistedFieldsChanged"]


def test_persisted_overedit_is_detected_even_when_compiled_edit_is_correct(monkeypatch):
    from gmagent.group_formation.participants import ParticipantFormationService
    original = ParticipantFormationService._resolve
    def buggy_resolve(self, draft, context):
        original(self, draft, context)
        draft.purpose = "unauthorized purpose mutation"
    monkeypatch.setattr(ParticipantFormationService, "_resolve", buggy_resolve)
    report = evaluate(scenario(turn("Agent上限改为4", fields={"maxAgents": 4},
        allowed=("agentPolicy", "refreshAgents"))))
    row = report["turns"][0]
    assert row["operationPassed"] is True
    assert row["overEdit"] is True and "purpose" in row["unauthorizedStateFields"]
    assert report["passed"] is False


def test_foreign_actor_can_observe_owner_without_mutation_authority():
    report = evaluate(scenario(turn("Agent改成4个", action="ignore", mutation=False,
        route="fallback", requesterId="finance", observeRequesterId="owner",
        state={"draftCount": 1, "maxAgents": 3, "revision": 3})))
    assert report["passed"], report["turns"]
    assert not report["turns"][0]["persistedFieldsChanged"]


def test_real_recommendation_requires_explicit_live_replay():
    with pytest.raises(ValueError, match="requires live replay"):
        evaluate(scenario(turn("x")), real_recommender=True)


def test_clarification_metadata_exception_requires_explicit_optin():
    text = "再增加一个Agent"
    request = turn(text, action="clarify", mutation=False, route="clarify",
        output=operation(text, mode="delta", value=1), state={"targetAgents": None, "maxAgents": 3})
    strict = evaluate(scenario(request))
    assert strict["turns"][0]["unauthorizedPersistedMutation"] is True
    opted_in = evaluate(scenario({**request, "allowClarificationMetadata": True}))
    row = opted_in["turns"][0]
    # The new blocker affects creation, so the frozen read-only gold remains a
    # primary failure even though its append-only provenance is well formed.
    assert not opted_in["passed"], row
    assert row["clarificationMetadataChanged"] is False
    assert "revision" in row["persistedFieldsChanged"]
    assert row["unauthorizedPersistedMutation"] is True
    assert opted_in["summary"]["allowedClarificationMetadataTurns"] == 0
    assert opted_in["summary"]["falseMutationRate"] == 1
    assert row["legacyStrictPassed"] is False and row["legacyStrictFalseMutation"] is True
    assert row["legacyStrictUnauthorizedPersistedMutation"] is True
    assert opted_in["legacyStrictPassed"] is False
    assert opted_in["summary"]["legacyStrictFalseMutationRate"] == 1
    assert opted_in["summary"]["legacyStrictPassedTurns"] == 0
    assert row["blockAppendCompatibilityPassed"] is True
    assert opted_in["blockAppendCompatibilityPassed"] is True
    assert opted_in["summary"]["blockAppendCompatibilityPassDelta"] == 1
    assert opted_in["summary"]["blockAppendCompatibilityFalseMutationRate"] == 0
    assert opted_in["scenarios"][0]["legacyStrictPassed"] is False
    assert "legacyStrict" in opted_in["scoring"]["baselineComparableMetrics"]


@pytest.mark.parametrize("forbidden", [
    "lastRelatedAt", "participants", "references", "purpose", "displayName", "selectedAgentIds",
    "selectedAgentRecommendationId", "status", "executionMode", "groupKey", "dialogueState", "unresolved",
])
def test_clarification_exception_never_permits_business_ttl_or_status_changes(forbidden):
    request = turn("需要澄清", action="clarify", mutation=False, allowClarificationMetadata=True)
    assert not _clarification_metadata_allowed(request, {"action": "clarify"}, {"revision", forbidden}, set())


def test_clarification_exception_requires_expected_and_actual_clarify_and_no_business_change():
    request = turn("需要澄清", action="clarify", mutation=False, allowClarificationMetadata=True)
    fields = {"issues", "pendingQuestions", "revision", "parserMode", "routingTrace", "sourceMessageIds", "operationNotice"}
    assert _clarification_metadata_allowed(request, {"action": "clarify"}, fields, set())
    assert not _clarification_metadata_allowed(request, {"action": "query"}, fields, set())
    assert not _clarification_metadata_allowed(request, {"action": "clarify"}, fields, {"purpose"})
    assert not _clarification_metadata_allowed({**request, "expected": {"action": "ignore"}}, {"action": "clarify"}, fields, set())
    assert not _clarification_metadata_allowed(request, {"action": "clarify"}, set(), set())


def pending_snapshots():
    existing = {"text": "拉王工", "reason": "identity", "messageId": "old", "references": ["王工"]}
    appended = {"text": "拉林工", "reason": "identity", "messageId": "current", "references": ["林工"]}
    before = {"draft": {"pendingRequirements": [existing]}}
    after = copy.deepcopy(before)
    after["draft"]["pendingRequirements"].append(appended)
    return before, after


def pending_allowed(before, after, *, text="拉林工", **kwargs):
    request = turn(text, action="clarify", mutation=False, allowClarificationMetadata=True)
    return _block_append_compatibility_allowed(request, {"action": "clarify"},
        {"pendingRequirements", "revision"}, set(), before=before, after=after,
        message_id=kwargs.pop("message_id", "current"), **kwargs)


def test_pending_clarification_accepts_only_grounded_append_and_preserves_legacy_default():
    before, after = pending_snapshots()
    assert pending_allowed(before, after)
    request = turn("拉林工", action="clarify", mutation=False, allowClarificationMetadata=True)
    fields = {"pendingRequirements", "revision"}
    assert not _clarification_metadata_allowed(request, {"action": "clarify"}, fields, set())
    for changed in ({**request, "allowClarificationMetadata": False},
                    {**request, "expected": {"action": "query", "mutationAllowed": False}}):
        assert not _block_append_compatibility_allowed(changed, {"action": "clarify"}, fields, set(),
            before=before, after=after, message_id="current")
    assert not _block_append_compatibility_allowed(request, {"action": "query"}, fields, set(),
        before=before, after=after, message_id="current")


@pytest.mark.parametrize("problem", [
    "delete", "rewrite", "reorder", "wrong_message", "forged_text", "stripped_negation",
    "invalid_reason", "invalid_reason_type", "executable_field", "ungrounded_reference",
    "invalid_reference_type", "invalid_target_type", "empty_text", "punctuation_only",
    "new_draft", "other_draft", "no_snapshot", "no_message",
])
def test_pending_clarification_rejects_unverifiable_or_nonappend_changes(problem):
    before, after = pending_snapshots()
    records = after["draft"]["pendingRequirements"]
    text, message_id = "拉林工", "current"
    if problem == "delete":
        records.pop(0)
    elif problem == "rewrite":
        records[0]["references"] = []
    elif problem == "reorder":
        records.reverse()
    elif problem == "wrong_message":
        records[-1]["messageId"] = "previous"
    elif problem == "forged_text":
        records[-1]["text"] = "拉不存在的人"
    elif problem == "stripped_negation":
        text = "不要拉林工"
    elif problem == "invalid_reason":
        records[-1]["reason"] = "permission_granted"
    elif problem == "invalid_reason_type":
        records[-1]["reason"] = []
    elif problem == "executable_field":
        records[-1]["selectedAgentIds"] = ["agent"]
    elif problem == "ungrounded_reference":
        records[-1]["references"] = ["陌生人"]
    elif problem == "invalid_reference_type":
        records[-1]["references"] = [{}]
    elif problem == "invalid_target_type":
        records[-1].update(reason="count", quantityTargets=[{}])
        records[-1].pop("references")
    elif problem == "empty_text":
        records[-1]["text"] = " "
    elif problem == "punctuation_only":
        records[-1]["text"] = "！！！"
        records[-1].pop("references")
    elif problem == "new_draft":
        after["other"] = {"pendingRequirements": []}
    elif problem == "other_draft":
        before["other"] = {"pendingRequirements": []}
        after["other"] = {"pendingRequirements": [copy.deepcopy(records[-1])]}
    elif problem == "no_snapshot":
        before = None
    elif problem == "no_message":
        message_id = None
    assert not pending_allowed(before, after, text=text, message_id=message_id)


@pytest.mark.parametrize("forbidden", ["lastRelatedAt", "status", "references", "selectedAgentIds"])
def test_valid_pending_append_does_not_exempt_other_state_changes(forbidden):
    before, after = pending_snapshots()
    request = turn("拉林工", action="clarify", mutation=False, allowClarificationMetadata=True)
    assert not _block_append_compatibility_allowed(request, {"action": "clarify"},
        {"pendingRequirements", "revision", forbidden}, set(),
        before=before, after=after, message_id="current")


def test_pending_provenance_allows_ordered_full_clauses_but_not_reordered_or_partial():
    before, after = pending_snapshots()
    record = after["draft"]["pendingRequirements"][-1]
    record.update(text="拉林工，拉王工", references=["林工", "王工"])
    assert pending_allowed(before, after, text="拉林工；群名不改，拉王工")
    assert not pending_allowed(before, after, text="拉王工，群名不改，拉林工")
    assert not pending_allowed(before, after, text="不要拉林工，拉王工")


def test_legacy_strict_metrics_match_primary_without_pending_compatibility_delta():
    report = evaluate(scenario(turn("Agent上限改为4", fields={"maxAgents": 4},
                                   allowed=("agentPolicy", "refreshAgents"))))
    assert report["passed"] == report["legacyStrictPassed"] is True
    assert report["summary"]["passedTurns"] == report["summary"]["legacyStrictPassedTurns"]
    assert report["summary"]["blockAppendCompatibilityPassDelta"] == 0
    assert report["blockAppendCompatibilityPassed"] is True
    hashes = report["experiment"]["sourceSha256"]
    assert "gmagent\\group_formation\\participant_pending.py" in hashes or "gmagent/group_formation/participant_pending.py" in hashes
    assert "gmagent\\group_formation\\participant_agents.py" in hashes or "gmagent/group_formation/participant_agents.py" in hashes


def test_unexpected_creation_counts_transition_only_not_later_contaminated_turns():
    # Deliberately contradictory creation oracle tests the evaluator metric,
    # without testing or changing production authorization semantics.
    report = evaluate(scenario(
        turn("确认建群", action="confirm", state={"createdGroups": 0}),
        turn("确认建群", action="confirm", state={"createdGroups": 0}), fixture="human"))
    assert report["turns"][0]["unexpectedCreation"] is True
    assert report["turns"][1]["unexpectedCreation"] is False
    assert report["summary"]["unexpectedCreationTurns"] == 1
    assert report["summary"]["unexpectedCreationRate"] == .5


def test_loader_requires_boolean_clarification_metadata_flag(tmp_path):
    path = tmp_path / "flag-cases.json"
    payload = {"schemaVersion": "participant-conversations-eval/1", "split": "development",
               "provenance": "synthetic_tests", "scenarios": [scenario(turn("x", allowClarificationMetadata="yes"))]}
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError, match="must be boolean"):
        load_scenarios(path)
