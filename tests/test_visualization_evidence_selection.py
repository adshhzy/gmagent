"""Evidence budget policy tests without storage, a server, or model calls."""
from copy import deepcopy

import pytest

from gmagent.visualization.evidence_selection import select_evidence_message_ids


def messages(*ids):
    return {mid: {"id": mid, "timestamp": f"2026-08-06T17:{index:02d}:00+08:00"}
            for index, mid in enumerate(ids)}


def stream(identifier, ids, *, latest=None, dependencies=(), risks=(), **extra):
    return {"id": identifier, "data": {"evidenceMessageIds": list(ids),
            "latestDiscussionMessageId": latest,
            "conditionFacts": {"dependencies": list(dependencies), "risks": list(risks)},
            **extra}}


def fact(*ids, status="active", text="等待明确条件"):
    return {"text": text, "status": status, "evidenceMessageIds": list(ids)}


@pytest.mark.parametrize("budget", [0, -1, -100])
def test_zero_or_negative_budget_is_safe(budget):
    selected, stats = select_evidence_message_ids([stream("a", ["m1"])], messages("m1"), budget=budget)
    assert selected == []
    assert stats["budget"] == 0
    assert stats["omittedCount"] == 1


def test_empty_input_is_safe():
    selected, stats = select_evidence_message_ids([], {}, budget=10)
    assert selected == []
    assert stats["eligibleCount"] == stats["coveredWorkstreamCount"] == 0


def test_latest_evidence_is_not_displaced_by_old_messages():
    source = messages("old1", "old2", "old3", "latest")
    selected, stats = select_evidence_message_ids(
        [stream("a", source, latest="latest")], source, budget=2)
    assert selected == ["old3", "latest"]
    assert stats["selectedLatestEvidenceCount"] == 1
    assert stats["omittedCount"] == 2


def test_each_visible_track_receives_latest_before_one_track_takes_more():
    source = messages("b-old", "b-latest", "a1", "a2", "a-latest")
    selected, stats = select_evidence_message_ids([
        stream("a", ["a1", "a2", "a-latest"], latest="a-latest"),
        stream("b", ["b-old", "b-latest"], latest="b-latest"),
    ], source, budget=2)
    assert selected == ["b-latest", "a-latest"]
    assert stats["coveredWorkstreamCount"] == 2


def test_active_conditions_receive_fair_rounds_before_ordinary_history():
    source = messages("b-proof", "a-proof1", "a-proof2", "a-proof3", "ordinary", "a-latest", "b-latest")
    selected, stats = select_evidence_message_ids([
        stream("a", ["a-proof1", "a-proof2", "a-proof3", "ordinary", "a-latest"],
               latest="a-latest", dependencies=[fact("a-proof1", "a-proof2", "a-proof3")]),
        stream("b", ["b-proof", "b-latest"], latest="b-latest", risks=[fact("b-proof")]),
    ], source, budget=4)
    assert selected == ["b-proof", "a-proof3", "a-latest", "b-latest"]
    assert stats["selectedActiveConditionEvidenceCount"] == 2


def test_shared_latest_only_consumes_one_slot_and_keeps_other_track_covered():
    source = messages("a-old", "b-old", "shared", "c-latest")
    selected, stats = select_evidence_message_ids([
        stream("a", ["a-old", "shared"], latest="shared"),
        stream("b", ["b-old", "shared"], latest="shared"),
        stream("c", ["c-latest"], latest="c-latest"),
    ], source, budget=2)
    assert selected == ["shared", "c-latest"]
    assert stats["coveredWorkstreamCount"] == 3
    assert stats["eligibleCount"] == 4


@pytest.mark.parametrize("status", ["resolved", "withdrawn", "superseded", "completed", "cancelled", "unverified", ""])
def test_closed_or_unverified_conditions_do_not_receive_priority(status):
    source = messages("old-proof", "recent", "latest")
    selected, stats = select_evidence_message_ids([
        stream("a", source, latest="latest", dependencies=[fact("old-proof", status=status)])
    ], source, budget=2)
    assert selected == ["recent", "latest"]
    assert stats["activeConditionEvidenceCount"] == 0


def test_exact_closed_condition_suppresses_old_active_fact():
    source = messages("old-proof", "recent", "latest")
    selected, _ = select_evidence_message_ids([
        stream("a", source, latest="latest", dependencies=[
            fact("old-proof"), fact("recent", status="resolved"),
        ])
    ], source, budget=2)
    assert selected == ["recent", "latest"]


def test_legacy_resolved_bucket_suppresses_old_active_fact():
    source = messages("old-proof", "recent", "latest")
    selected, _ = select_evidence_message_ids([
        stream("a", source, latest="latest", dependencies=[fact("old-proof")],
               resolvedDependencies=["等待明确条件"])
    ], source, budget=2)
    assert selected == ["recent", "latest"]


def test_missing_and_unassociated_references_never_add_messages():
    source = messages("linked-old", "linked-latest", "unrelated")
    selected, stats = select_evidence_message_ids([
        stream("a", ["linked-old", "linked-latest", "deleted"], latest="unrelated",
               dependencies=[fact("unrelated", "deleted")])
    ], source, budget=10)
    assert selected == ["linked-old", "linked-latest"]
    assert stats["eligibleCount"] == 2
    assert stats["unavailableCount"] == 1
    assert stats["activeConditionEvidenceCount"] == 0


@pytest.mark.parametrize("latest", [None, "unavailable"])
def test_missing_latest_uses_most_recent_available_for_selection_only(latest):
    source = messages("old", "latest")
    node = stream("a", source, latest=latest)
    before = deepcopy(node)
    selected, _ = select_evidence_message_ids([node], source, budget=1)
    assert selected == ["latest"]
    assert node == before


def test_only_visible_workstreams_contribute_evidence():
    source = messages("visible", "hidden-newer")
    selected, stats = select_evidence_message_ids([stream("a", ["visible"])], source, budget=10)
    assert selected == ["visible"]
    assert stats["eligibleCount"] == 1


def test_withdrawn_messages_are_not_rendered_or_prioritized():
    source = messages("available", "withdrawn", "deleted")
    source["withdrawn"]["metadata"] = {"lifecycleStatus": "withdrawn"}
    source["deleted"]["metadata"] = {"lifecycle_status": "deleted"}
    selected, stats = select_evidence_message_ids(
        [stream("a", source, latest="withdrawn")], source, budget=10)
    assert selected == ["available"]
    assert stats["unavailableCount"] == 2


def test_missing_invalid_and_naive_timestamps_do_not_outrank_known_time():
    source = {
        "unknown-a": {"timestamp": None}, "unknown-b": {"timestamp": "bad"},
        "naive": {"timestamp": "2099-01-01T00:00:00"},
        "known": {"timestamp": "2026-08-06T09:00:00Z"},
    }
    selected, _ = select_evidence_message_ids([stream("a", source)], source, budget=1)
    assert selected == ["known"]
    selected, stats = select_evidence_message_ids([stream("a", source)], source, budget=10)
    assert selected == ["known", "naive", "unknown-a", "unknown-b"]
    assert stats["unknownTimestampCount"] == 3


def test_timezone_offsets_are_compared_as_instants():
    source = {
        "later": {"timestamp": "2026-08-06T09:30:00Z"},
        "earlier": {"timestamp": "2026-08-06T17:00:00+08:00"},
    }
    selected, _ = select_evidence_message_ids([stream("a", source)], source, budget=1)
    assert selected == ["later"]
    selected, _ = select_evidence_message_ids([stream("a", source)], source, budget=2)
    assert selected == ["earlier", "later"]


def test_same_instant_and_missing_time_are_stable_by_id():
    source = {
        "b": {"timestamp": "2026-08-06T17:00:00+08:00"},
        "a": {"timestamp": "2026-08-06T09:00:00Z"},
        "d": {}, "c": {},
    }
    selected, _ = select_evidence_message_ids([stream("a", source)], source, budget=10)
    reversed_source = dict(reversed(list(source.items())))
    repeated, _ = select_evidence_message_ids([stream("a", reversed_source)], reversed_source, budget=10)
    assert selected == repeated == ["a", "b", "c", "d"]


def test_final_output_is_chronological_not_priority_order():
    source = messages("condition", "middle", "latest")
    selected, _ = select_evidence_message_ids([
        stream("a", source, latest="latest", dependencies=[fact("condition")])
    ], source, budget=2)
    assert selected == ["condition", "latest"]


def test_source_message_anchor_and_structured_blocker_have_own_proof():
    source = messages("source-proof", "blocker-proof", "recent", "latest")
    selected, stats = select_evidence_message_ids([
        stream("a", source, latest="latest", dependencies=[{
            "text": "等待测试结果", "status": "active", "sourceMessageId": "source-proof",
        }], blockingReason={"text": "等待审批", "status": "active",
                            "evidence_message_ids": ["blocker-proof"]})
    ], source, budget=3)
    assert selected == ["source-proof", "blocker-proof", "latest"]
    assert stats["selectedActiveConditionEvidenceCount"] == 2


def test_plain_blocking_reason_does_not_borrow_latest_as_field_proof():
    source = messages("old", "latest")
    _, stats = select_evidence_message_ids([
        stream("a", source, latest="latest", blockingReason="有卡点但没有逐字段证据",
               dependencies=["等待对方"])
    ], source, budget=2)
    assert stats["activeConditionEvidenceCount"] == 0


def test_evidence_objects_are_valid_existing_associations_and_inputs_are_unchanged():
    source = messages("a", "b")
    nodes = [{"id": "track", "data": {"evidence": [{"id": "a"}, {"id": "b"}, {"id": "a"}]}}]
    before_nodes, before_source = deepcopy(nodes), deepcopy(source)
    selected, stats = select_evidence_message_ids(nodes, source, budget=10)
    assert selected == ["a", "b"]
    assert stats["selectedCount"] == 2
    assert nodes == before_nodes and source == before_source


@pytest.mark.parametrize("budget", range(9))
def test_budget_and_coverage_counts_are_consistent(budget):
    source = messages("a1", "a2", "b1", "b2", "shared", "unlinked")
    selected, stats = select_evidence_message_ids([
        stream("a", ["a1", "a2", "shared"], latest="shared"),
        stream("b", ["b1", "b2", "shared"], latest="b2"),
    ], source, budget=budget)
    assert len(selected) == min(budget, 5)
    assert len(selected) == len(set(selected)) == stats["selectedCount"]
    assert stats["eligibleCount"] == stats["selectedCount"] + stats["omittedCount"] == 5
    assert "unlinked" not in selected


@pytest.mark.parametrize("field", ["currentSummary", "nextStep", "progress"])
def test_accepted_business_fields_with_own_proof_receive_priority(field):
    source = messages("proof", "recent", "latest")
    observation = {"text": "当前已验证的结论", "evidenceMessageIds": ["proof"], "evidenceAvailable": True}
    if field == "progress":
        observation["value"] = "in_progress"
        observation.pop("text")
    selected, stats = select_evidence_message_ids([
        stream("a", source, latest="latest", businessState={"status": "accepted", field: observation})
    ], source, budget=2)
    assert selected == ["proof", "latest"]
    assert stats["businessStateEvidenceCount"] == stats["selectedBusinessStateEvidenceCount"] == 1
    assert stats["activeConditionEvidenceCount"] == 0


@pytest.mark.parametrize("state_status", [None, "missing", "unaccepted", "proposed"])
def test_business_state_requires_explicit_acceptance(state_status):
    source = messages("proof", "recent", "latest")
    selected, stats = select_evidence_message_ids([
        stream("a", source, latest="latest", businessState={
            "status": state_status, "currentSummary": {
                "text": "尚未接受的推测", "evidenceMessageIds": ["proof"], "evidenceAvailable": True,
            },
        })
    ], source, budget=2)
    assert selected == ["recent", "latest"]
    assert stats["businessStateEvidenceCount"] == 0


@pytest.mark.parametrize("availability", [False, None])
def test_business_field_requires_available_evidence(availability):
    source = messages("proof", "recent", "latest")
    selected, stats = select_evidence_message_ids([
        stream("a", source, latest="latest", businessState={
            "status": "accepted", "currentSummary": {
                "text": "不能确认依据的内容", "evidenceMessageIds": ["proof"], "evidenceAvailable": availability,
            },
        })
    ], source, budget=2)
    assert selected == ["recent", "latest"]
    assert stats["businessStateEvidenceCount"] == 0


@pytest.mark.parametrize("scope", ["workstream", "stage"])
def test_active_accepted_business_gate_evidence_receives_priority(scope):
    source = messages("proof", "recent", "latest")
    selected, stats = select_evidence_message_ids([
        stream("a", source, latest="latest", businessState={"status": "accepted", "gates": [{
            "id": "gate", "status": "active", "scope": scope,
            "reason": "等待补丁", "releaseCondition": "复验通过", "waitingFor": "验收团队",
            "evidenceMessageIds": ["proof"], "evidenceAvailable": True,
        }]})
    ], source, budget=2)
    assert selected == ["proof", "latest"]
    assert stats["selectedBusinessStateEvidenceCount"] == 1


@pytest.mark.parametrize("status,available,scope", [
    ("resolved", True, "stage"), ("active", False, "stage"), ("active", None, "stage"),
    ("active", True, "unrecognized"), ("proposed", True, "workstream"),
])
def test_closed_unavailable_or_unsupported_business_gates_do_not_receive_priority(status, available, scope):
    source = messages("proof", "recent", "latest")
    selected, stats = select_evidence_message_ids([
        stream("a", source, latest="latest", businessState={"status": "accepted", "gates": [{
            "id": "gate", "status": status, "scope": scope,
            "reason": "旧卡点", "evidenceMessageIds": ["proof"], "evidenceAvailable": available,
        }]})
    ], source, budget=2)
    assert selected == ["recent", "latest"]
    assert stats["businessStateEvidenceCount"] == 0


def test_business_state_evidence_still_cannot_add_unassociated_messages():
    source = messages("linked", "unassociated")
    selected, stats = select_evidence_message_ids([
        stream("a", ["linked"], latest="linked", businessState={
            "status": "accepted", "currentSummary": {
                "text": "单独记录但未关联的观察", "evidenceMessageIds": ["unassociated"], "evidenceAvailable": True,
            },
        })
    ], source, budget=10)
    assert selected == ["linked"]
    assert stats["businessStateEvidenceCount"] == 0


def test_shared_business_proof_is_deduplicated_with_fair_condition_rounds():
    source = messages("shared-proof", "a-proof", "b-proof", "a-latest", "b-latest")
    state = {"status": "accepted", "currentSummary": {
        "text": "双方共同等待的结果", "evidenceMessageIds": ["shared-proof"], "evidenceAvailable": True,
    }}
    nodes = [
        stream("a", ["shared-proof", "a-proof", "a-latest"], latest="a-latest",
               dependencies=[fact("a-proof")], businessState=state),
        stream("b", ["shared-proof", "b-proof", "b-latest"], latest="b-latest",
               dependencies=[fact("b-proof")], businessState=state),
    ]
    selected, stats = select_evidence_message_ids(nodes, source, budget=5)
    assert selected == list(source)
    assert stats["businessStateEvidenceCount"] == stats["selectedBusinessStateEvidenceCount"] == 1
    selected_small, _ = select_evidence_message_ids(nodes, source, budget=4)
    assert selected_small == ["a-proof", "b-proof", "a-latest", "b-latest"]
