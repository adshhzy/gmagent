from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from gmagent.api import create_integration_router
from gmagent.async_processing import AsyncIMProcessingService
from gmagent.core_service import GMAgentCoreService, group_key_for
from gmagent.group_formation.directory import JsonAgentDirectory
from gmagent.group_formation.feedback import (
    apply_feedback_patch,
    parse_feedback_patch,
)
from gmagent.group_formation.schema import (
    GroupFormationFeedbackRequest,
    GroupFormationMutationRequest,
    GroupFormationSelectionRequest,
    GroupFormationSessionCreateRequest,
    GroupRecommendationRequest,
)
from gmagent.group_formation.service import (
    FormationSelectionError,
    GroupFormationService,
)
from gmagent.integration_schema import IMMessageEvent
from gmagent.integration_store import (
    FormationRevisionConflictError,
    IntegrationStore,
)


ROOT = Path(__file__).resolve().parent.parent


def _service(path: Path) -> GroupFormationService:
    return GroupFormationService(
        JsonAgentDirectory(ROOT / "agent_directory" / "agents.json"),
        IntegrationStore(path),
    )


def _create(service: GroupFormationService):
    return service.create_session(GroupFormationSessionCreateRequest(
        tenantId="tenant-a",
        platform="test-im",
        purpose="帮我拉一个 Agent 群分析退款原因并写报告",
        requesterId="alice",
        originGroupKey="group-control",
        sourceMessageId="message-create",
    ))


def _complete_team(session):
    return next(
        item
        for item in session.current_recommendation.recommendations
        if not item.missing_required_capabilities
    )


def test_feedback_patch_supports_constraints_agents_and_selection(
    tmp_path: Path,
) -> None:
    service = _service(tmp_path / "formation.db")
    response = service.recommend(GroupRecommendationRequest(
        purpose="分析退款原因并写报告",
    ))
    patch = parse_feedback_patch(
        "最多两个，不要联网，成本优先，保留 DataAgent，去掉 ReviewAgent",
        current=response,
        recommendation_revision=1,
    )
    operations = {item.operation for item in patch.operations}
    assert {
        "set_max_agents",
        "set_network_access",
        "set_optimization_preference",
        "require_agent",
        "exclude_agent",
    }.issubset(operations)
    brief = apply_feedback_patch(response.brief, patch)
    assert brief.constraints.max_agents == 2
    assert brief.constraints.network_access == "forbidden"
    assert brief.optimization_preference == "cost"
    assert "agent-data" in brief.required_agent_ids
    assert "agent-reviewer" in brief.excluded_agent_ids

    select = parse_feedback_patch(
        "选第二个方案",
        current=response,
        recommendation_revision=1,
    )
    assert select.operations[0].operation == "select_recommendation"
    assert select.operations[0].value == response.recommendations[1].id


def test_feedback_patch_supports_multiple_capabilities_and_selection_aliases(
    tmp_path: Path,
) -> None:
    service = _service(tmp_path / "multi-feedback.db")
    response = service.recommend(GroupRecommendationRequest(
        purpose="调研竞品并写报告和文案",
    ))
    patch = parse_feedback_patch(
        "不需要文案，增加数据分析和安全评审",
        current=response,
        recommendation_revision=1,
    )
    operations = {(item.operation, item.value) for item in patch.operations}
    assert ("exclude_capability", "content_writing") in operations
    assert ("add_required_capability", "data_analysis") in operations
    assert ("add_required_capability", "security_review") in operations

    by_prefix = parse_feedback_patch(
        "选方案2",
        current=response,
        recommendation_revision=1,
    )
    assert by_prefix.operations[0].operation == "select_recommendation"
    assert by_prefix.operations[0].value == response.recommendations[1].id

    shorthand = parse_feedback_patch(
        "选2",
        current=response,
        recommendation_revision=1,
    )
    assert shorthand.operations[0].operation == "select_recommendation"
    assert shorthand.operations[0].value == response.recommendations[1].id

    agent_count = parse_feedback_patch(
        "选两个 Agent",
        current=response,
        recommendation_revision=1,
    )
    assert agent_count.ambiguous_references

    conflict = parse_feedback_patch(
        "不需要数据分析，但需要数据分析",
        current=response,
        recommendation_revision=1,
    )
    assert conflict.ambiguous_references


def test_feedback_supports_more_schemes_larger_teams_and_next_batch(
    tmp_path: Path,
) -> None:
    service = _service(tmp_path / "adaptive-feedback.db")
    session = _create(service)
    initial_ids = [
        item.id for item in session.current_recommendation.recommendations
    ]
    assert 1 <= len(initial_ids) <= 3

    more_schemes = service.apply_feedback(
        session.id,
        GroupFormationFeedbackRequest(
            expectedRevision=session.revision,
            text="我想要更多的推荐方案",
            actorId="alice",
            sourceMessageId="message-more-schemes",
        ),
    )
    assert more_schemes.brief.max_recommendations == 5
    assert len(initial_ids) < len(
        more_schemes.current_recommendation.recommendations
    ) <= 5
    assert initial_ids == [
        item.id
        for item in more_schemes.current_recommendation.recommendations[
            :len(initial_ids)
        ]
    ]

    previous_largest_team = max(
        len(item.agents)
        for item in more_schemes.current_recommendation.recommendations
    )
    more_agents = service.apply_feedback(
        session.id,
        GroupFormationFeedbackRequest(
            expectedRevision=more_schemes.revision,
            text="加入更多的 Agent，团队再大一点",
            actorId="alice",
            sourceMessageId="message-more-agents",
        ),
    )
    assert more_agents.brief.constraints.min_agents == previous_largest_team + 1
    assert more_agents.brief.constraints.max_agents >= (
        more_agents.brief.constraints.min_agents
    )
    assert all(
        len(item.agents) >= more_agents.brief.constraints.min_agents
        for item in more_agents.current_recommendation.recommendations
    )
    current_ids = [
        item.id for item in more_agents.current_recommendation.recommendations
    ]

    next_batch = service.apply_feedback(
        session.id,
        GroupFormationFeedbackRequest(
            expectedRevision=more_agents.revision,
            text="这批不太合适，换一批方案",
            actorId="alice",
            sourceMessageId="message-next-batch",
        ),
    )
    assert next_batch.brief.max_recommendations == 5
    assert next_batch.brief.recommendation_page == 1
    assert [
        item.id for item in next_batch.current_recommendation.recommendations
    ] != current_ids


@pytest.mark.parametrize(
    ("text", "expected_operation", "expected_value"),
    [
        ("再给我5套不同方案", "set_max_recommendations", 5),
        ("还有别的方案吗？", "set_max_recommendations", 5),
        ("至少安排4个 Agent", "set_min_agents", 4),
        ("我要5个智能体", "set_min_agents", 5),
        ("把团队加到5个 Agent", "set_min_agents", 5),
        ("多推荐几个 Agent", "set_min_agents", 3),
        ("换一批", "next_recommendation_page", 1),
    ],
)
def test_adaptive_feedback_natural_language_variants(
    tmp_path: Path,
    text: str,
    expected_operation: str,
    expected_value: int,
) -> None:
    service = _service(tmp_path / "feedback-variants.db")
    response = service.recommend(GroupRecommendationRequest(
        purpose="分析退款原因并写报告",
    ))
    patch = parse_feedback_patch(
        text,
        current=response,
        recommendation_revision=1,
    )
    matching = [
        item for item in patch.operations
        if item.operation == expected_operation
    ]
    assert not patch.ambiguous_references
    assert matching and matching[0].value == expected_value


def test_session_feedback_selection_cancel_restore_and_history(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "formation.db"
    service = _service(db_path)
    session = _create(service)
    assert session.revision == 1
    assert session.recommendation_revision == 1
    assert session.status == "awaiting_selection"

    updated = service.apply_feedback(
        session.id,
        GroupFormationFeedbackRequest(
            expectedRevision=1,
            text="最多两个，而且不要联网",
            actorId="alice",
            sourceMessageId="message-feedback",
        ),
    )
    assert updated.revision == 2
    assert updated.recommendation_revision == 2
    assert updated.brief.constraints.max_agents == 2
    assert updated.brief.constraints.network_access == "forbidden"
    assert updated.status == "awaiting_selection"

    duplicate = service.apply_feedback(
        session.id,
        GroupFormationFeedbackRequest(
            expectedRevision=1,
            text="最多两个，而且不要联网",
            actorId="alice",
            sourceMessageId="message-feedback",
        ),
    )
    assert duplicate.revision == 2

    team = _complete_team(updated)
    selected = service.select_recommendation(
        session.id,
        GroupFormationSelectionRequest(
            expectedRevision=2,
            recommendationId=team.id,
            actorId="alice",
            sourceMessageId="message-selection",
        ),
    )
    assert selected.status == "selected"
    assert selected.revision == 3
    assert set(selected.selected_agent_ids) == {
        item.agent_id for item in team.agents
    }

    cancelled = service.cancel_session(
        session.id,
        GroupFormationMutationRequest(
            expectedRevision=3,
            actorId="alice",
            sourceMessageId="message-cancel",
        ),
    )
    assert cancelled.status == "cancelled"
    assert cancelled.revision == 4

    restored = service.apply_feedback(
        session.id,
        GroupFormationFeedbackRequest(
            expectedRevision=4,
            text="恢复",
            actorId="alice",
            sourceMessageId="message-restore",
        ),
    )
    assert restored.status == "awaiting_selection"
    assert restored.revision == 5
    assert restored.selected_agent_ids == []

    reloaded = _service(db_path).get_session(session.id, include_history=True)
    assert reloaded.session.revision == 5
    assert len(reloaded.recommendation_history) == 2
    assert [item["event_type"] for item in reloaded.events] == [
        "session_created",
        "feedback_applied",
        "recommendation_selected",
        "session_cancelled",
        "session_restored",
    ]


def test_session_create_is_idempotent_and_expired_session_can_restore(
    tmp_path: Path,
) -> None:
    service = _service(tmp_path / "formation.db")
    session = _create(service)
    duplicate = _create(service)
    assert duplicate.id == session.id
    assert duplicate.revision == 1

    with service.store._connection() as connection:  # type: ignore[union-attr]
        connection.execute(
            "UPDATE group_formation_session SET expires_at=? WHERE id=?",
            ("2000-01-01T00:00:00+00:00", session.id),
        )
    expired = service.get_session(session.id)
    assert expired.status == "expired"
    assert expired.revision == 2

    restored = service.apply_feedback(
        session.id,
        GroupFormationFeedbackRequest(
            expectedRevision=2,
            text="恢复",
            actorId="alice",
            sourceMessageId="message-expiry-restore",
        ),
    )
    assert restored.status == "awaiting_selection"
    assert restored.revision == 3


def test_revision_authorization_and_selection_validation(tmp_path: Path) -> None:
    service = _service(tmp_path / "formation.db")
    session = _create(service)
    updated = service.apply_feedback(
        session.id,
        GroupFormationFeedbackRequest(
            expectedRevision=1,
            text="最多两个",
            actorId="alice",
        ),
    )
    with pytest.raises(FormationRevisionConflictError):
        service.apply_feedback(
            session.id,
            GroupFormationFeedbackRequest(
                expectedRevision=1,
                text="不要联网",
                actorId="alice",
            ),
        )

    team = _complete_team(updated)
    with pytest.raises(FormationSelectionError):
        service.select_recommendation(
            session.id,
            GroupFormationSelectionRequest(
                expectedRevision=2,
                recommendationId=team.id,
                selectedAgentIds=["agent-injected"],
                actorId="alice",
            ),
        )


def test_restore_previous_recommendation_creates_monotonic_revision(
    tmp_path: Path,
) -> None:
    service = _service(tmp_path / "formation.db")
    session = _create(service)
    first_ids = [
        item.id for item in session.current_recommendation.recommendations
    ]
    updated = service.apply_feedback(
        session.id,
        GroupFormationFeedbackRequest(
            expectedRevision=1,
            text="最多一个",
            actorId="alice",
        ),
    )
    restored = service.apply_feedback(
        session.id,
        GroupFormationFeedbackRequest(
            expectedRevision=2,
            text="还是上一版",
            actorId="alice",
        ),
    )
    assert restored.revision == 3
    assert restored.recommendation_revision == 3
    assert [
        item.id for item in restored.current_recommendation.recommendations
    ] == first_ids


def test_session_api_reports_revision_and_authorization_errors(
    tmp_path: Path,
) -> None:
    core = GMAgentCoreService(db_path=tmp_path / "api.db")
    app = FastAPI()
    app.include_router(create_integration_router(core))
    with TestClient(app) as client:
        created = client.post("/api/v1/group-formations", json={
            "tenantId": "tenant-a",
            "platform": "test-im",
            "purpose": "帮我拉个 Agent 群分析退款原因并写报告",
            "requesterId": "alice",
        })
        assert created.status_code == 201
        session = created.json()

        feedback = client.post(
            f"/api/v1/group-formations/{session['id']}/feedback",
            json={
                "expectedRevision": 1,
                "text": "最多两个",
                "actorId": "alice",
            },
        )
        assert feedback.status_code == 200
        assert feedback.json()["revision"] == 2

        conflict = client.post(
            f"/api/v1/group-formations/{session['id']}/feedback",
            json={
                "expectedRevision": 1,
                "text": "不要联网",
                "actorId": "alice",
            },
        )
        assert conflict.status_code == 409
        assert conflict.json()["detail"]["actualRevision"] == 2

        forbidden = client.post(
            f"/api/v1/group-formations/{session['id']}/feedback",
            json={
                "expectedRevision": 2,
                "text": "不要联网",
                "actorId": "bob",
            },
        )
        assert forbidden.status_code == 403

        detail = client.get(
            f"/api/v1/group-formations/{session['id']}",
            params={"includeHistory": "true"},
        )
        assert detail.status_code == 200
        assert len(detail.json()["recommendationHistory"]) == 2


def _im_event(
    event_id: str,
    message_id: str,
    text: str,
    *,
    reply_to: str | None = None,
) -> IMMessageEvent:
    return IMMessageEvent.model_validate({
        "eventId": event_id,
        "tenantId": "tenant-a",
        "platform": "test-im",
        "conversation": {"id": "formation-room"},
        "messageId": message_id,
        "sender": {"id": "alice", "displayName": "Alice"},
        "content": {"text": text, "replyToMessageId": reply_to},
        "timestamp": "2026-08-14T10:00:00+08:00",
        "forceMock": True,
    })


def test_im_multiturn_feedback_and_unrelated_message_is_not_absorbed(
    tmp_path: Path,
) -> None:
    core = GMAgentCoreService(db_path=tmp_path / "im.db")
    created = asyncio.run(core.ingest_im_event(_im_event(
        "event-create",
        "message-create",
        "帮我拉个 Agent 群分析退款原因并写报告",
    )))
    session = created["analysis"]["groupFormation"]
    assert session["revision"] == 1
    group_key = created["group"]["groupKey"]
    initial_replies = core.store.list_outbox(group_key=group_key, channel="im")
    assert initial_replies[0]["payload"]["groupFormationSession"] == {
        "sessionId": session["id"],
        "status": "awaiting_selection",
        "revision": 1,
        "recommendationRevision": 1,
    }
    claimed = core.store.claim_outbox(
        channel="im",
        consumer="formation-test-relay",
        group_key=group_key,
    )
    core.store.acknowledge(
        claimed[0]["id"],
        "formation-test-relay",
        "gm-recommendation-message",
    )

    feedback = asyncio.run(core.ingest_im_event(_im_event(
        "event-feedback",
        "message-feedback",
        "最多两个，而且不要联网",
        reply_to="gm-recommendation-message",
    )))
    assert feedback["analysis"]["groupFormation"]["revision"] == 2
    assert feedback["analysis"]["groupFormation"]["brief"]["constraints"][
        "maxAgents"
    ] == 2

    unrelated_event = _im_event(
        "event-unrelated",
        "message-unrelated",
        "今天是星期几？",
    )
    runtime = core.get_runtime(group_key_for(
        "tenant-a",
        "test-im",
        "formation-room",
    ))
    assert core._group_formation_analysis(runtime, unrelated_event) is None
    unrelated_reply_event = _im_event(
        "event-unrelated-reply",
        "message-unrelated-reply",
        "今天是星期几？",
        reply_to="message-from-another-thread",
    )
    unrelated_reply = asyncio.run(core.ingest_im_event(unrelated_reply_event))
    assert unrelated_reply["analysis"]["routing"]["route"] != "group_formation"
    persisted = core.group_formation_service.get_session(session["id"])
    assert persisted.revision == 2


def test_im_followup_more_schemes_is_owned_by_group_formation_scenario(
    tmp_path: Path,
) -> None:
    core = GMAgentCoreService(db_path=tmp_path / "im-more-schemes.db")
    created = asyncio.run(core.ingest_im_event(_im_event(
        "event-create-more",
        "message-create-more",
        "帮我拉个 Agent 群分析退款原因并写报告",
    )))
    session = created["analysis"]["groupFormation"]

    feedback = asyncio.run(core.ingest_im_event(_im_event(
        "event-feedback-more",
        "message-feedback-more",
        "我想看更多的推荐方案，也可以加入更多的 Agent",
    )))
    analysis = feedback["analysis"]
    assert analysis["routing"]["route"] == "group_formation"
    assert analysis["specialScenario"]["scenarioType"] == (
        "collaboration.group_formation"
    )
    updated = analysis["groupFormation"]
    assert updated["id"] == session["id"]
    assert updated["brief"]["maxRecommendations"] == 5
    assert updated["brief"]["constraints"]["minAgents"] > 1


def test_formation_feedback_disables_general_intent_micro_batch(
    tmp_path: Path,
) -> None:
    core = GMAgentCoreService(db_path=tmp_path / "batch.db")
    worker = AsyncIMProcessingService(core, worker_count=0)
    asyncio.run(core.ingest_im_event(_im_event(
        "event-create",
        "message-create",
        "帮我拉个 Agent 群分析退款原因并写报告",
    )))
    events = [
        _im_event(
            "event-feedback",
            "message-feedback",
            "最多两个",
            reply_to="message-create",
        ),
        _im_event("event-ordinary", "message-ordinary", "同步一下进度"),
    ]
    assert worker._group_formation_followup_batch_reason(
        events,
        origin_group_key=group_key_for(
            "tenant-a",
            "test-im",
            "formation-room",
        ),
    ) == "group_formation_requires_strict_serial"
    assert worker._group_formation_followup_batch_reason(
        [_im_event(
            "event-unrelated-reply",
            "message-unrelated-reply",
            "今天是星期几？",
            reply_to="message-from-another-thread",
        )],
        origin_group_key=group_key_for(
            "tenant-a",
            "test-im",
            "formation-room",
        ),
    ) is None
