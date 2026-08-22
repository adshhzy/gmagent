from __future__ import annotations

from gmagent.intervention_obligations import (
    InterventionObligationSpec,
    mark_obligation_emitted,
    open_or_update_obligation,
    resolve_obligations,
)


def _spec(work: str = "work-a") -> InterventionObligationSpec:
    return InterventionObligationSpec(
        kind="material_blocker",
        work_intent_id=work,
        topic="生产白名单",
        acceptable_actions=("risk_reminder", "escalate"),
    )


def test_open_is_deterministic_and_update_is_deduplicated() -> None:
    first = open_or_update_obligation(
        [],
        _spec(),
        evidence_message_id="m1",
        observed_at="2026-08-16T10:00:00+08:00",
    )
    replay = open_or_update_obligation(
        [],
        _spec(),
        evidence_message_id="m1",
        observed_at="2026-08-16T10:00:00+08:00",
    )
    assert first.obligations == replay.obligations
    assert first.action == "opened"

    updated = open_or_update_obligation(
        first.obligations,
        _spec(),
        evidence_message_id="m2",
        observed_at="2026-08-16T10:01:00+08:00",
    )
    assert updated.action == "updated"
    assert len(updated.obligations) == 1
    assert updated.obligation is not None
    assert updated.obligation["evidence_message_ids"] == ["m1", "m2"]
    assert "source_message_withdrawn" in updated.obligation["close_conditions"]


def test_deferred_need_does_not_predict_a_future_action() -> None:
    opened = open_or_update_obligation(
        [],
        InterventionObligationSpec(
            kind="participation_followup",
            work_intent_id="work-a",
            topic="handoff_ready",
            acceptable_actions=(),
            allowed_channels=(),
        ),
        evidence_message_id="m1",
        observed_at="2026-08-16T10:00:00+08:00",
    )

    assert opened.obligation is not None
    assert opened.obligation["acceptable_actions"] == []
    assert opened.obligation["allowed_channels"] == []


def test_resolve_uses_exact_identity_and_does_not_mutate_input() -> None:
    first = open_or_update_obligation(
        [],
        _spec("work-a"),
        evidence_message_id="m1",
        observed_at="2026-08-16T10:00:00+08:00",
    )
    second = open_or_update_obligation(
        first.obligations,
        _spec("work-b"),
        evidence_message_id="m2",
        observed_at="2026-08-16T10:01:00+08:00",
    )
    before = second.obligations
    resolved = resolve_obligations(
        before,
        work_intent_ids=("work-b",),
        evidence_message_id="m3",
        observed_at="2026-08-16T10:02:00+08:00",
    )
    assert [item["status"] for item in before] == ["open", "open"]
    assert [item["status"] for item in resolved.obligations] == ["open", "resolved"]


def test_resolution_without_selector_fails_closed_when_multiple_are_open() -> None:
    first = open_or_update_obligation(
        [],
        _spec("work-a"),
        evidence_message_id="m1",
        observed_at="2026-08-16T10:00:00+08:00",
    )
    second = open_or_update_obligation(
        first.obligations,
        _spec("work-b"),
        evidence_message_id="m2",
        observed_at="2026-08-16T10:01:00+08:00",
    )
    result = resolve_obligations(
        second.obligations,
        evidence_message_id="m3",
        observed_at="2026-08-16T10:02:00+08:00",
    )
    assert result.action == "none"
    assert all(item["status"] == "open" for item in result.obligations)


def test_mark_emitted_returns_new_ledger() -> None:
    opened = open_or_update_obligation(
        [],
        _spec(),
        evidence_message_id="m1",
        observed_at="2026-08-16T10:00:00+08:00",
    )
    obligation_id = opened.obligation["id"]  # type: ignore[index]
    emitted = mark_obligation_emitted(
        opened.obligations,
        obligation_id=obligation_id,
        evidence_message_id="m1",
        emitted_at="2026-08-16T10:00:01+08:00",
    )
    assert opened.obligations[0]["last_emitted_message_id"] is None
    assert emitted.obligations[0]["last_emitted_message_id"] == "m1"


def test_resolve_can_limit_transition_to_one_obligation_kind() -> None:
    blocker = open_or_update_obligation(
        [],
        _spec(),
        evidence_message_id="m1",
        observed_at="2026-08-16T10:00:00+08:00",
    )
    clarification = open_or_update_obligation(
        blocker.obligations,
        InterventionObligationSpec(
            kind="clarification",
            work_intent_id="work-a",
            topic="scope_change",
            acceptable_actions=("ask_clarification",),
        ),
        evidence_message_id="m2",
        observed_at="2026-08-16T10:01:00+08:00",
    )

    resolved = resolve_obligations(
        clarification.obligations,
        work_intent_ids=("work-a",),
        kinds=("clarification",),
        evidence_message_id="m3",
        observed_at="2026-08-16T10:02:00+08:00",
    )

    by_kind = {item["kind"]: item["status"] for item in resolved.obligations}
    assert by_kind == {"material_blocker": "open", "clarification": "resolved"}


def test_resolution_action_must_satisfy_the_open_obligation() -> None:
    opened = open_or_update_obligation(
        [],
        InterventionObligationSpec(
            kind="participation_followup",
            work_intent_id="work:task-a",
            topic="explicit_request",
            acceptable_actions=("dispatch_agent",),
        ),
        evidence_message_id="m1",
        observed_at="2026-08-16T10:00:00+08:00",
    )
    suggestion = resolve_obligations(
        opened.obligations,
        evidence_message_id="m2",
        observed_at="2026-08-16T10:01:00+08:00",
        work_intent_ids=("work:task-a",),
        satisfied_actions=("suggest_agent_task",),
    )
    assert suggestion.obligations[0]["status"] == "open"

    dispatched = resolve_obligations(
        suggestion.obligations,
        evidence_message_id="m3",
        observed_at="2026-08-16T10:02:00+08:00",
        work_intent_ids=("work:task-a",),
        satisfied_actions=("dispatch_agent",),
    )
    assert dispatched.obligations[0]["status"] == "resolved"
