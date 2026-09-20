"""Read-only language handoff must display the current scoped card, not stale intent context."""
from dataclasses import replace

from gmagent.group_formation.schema import GroupFormationSelectionRequest
from test_group_formation_card_api_gf38 import setup


def test_concurrent_selection_refreshes_handoff_snapshot_without_creating(tmp_path, monkeypatch):
    core, context, old, _ = setup(tmp_path, monkeypatch, legacy=True)
    current = core.group_formation_service.select_recommendation(old.id,
        GroupFormationSelectionRequest(expected_revision=old.revision,
            recommendation_id=old.current_recommendation.recommendations[0].id,
            actor_id=context.requester_id, source_message_id="gf38-concurrent-selection"))
    assert current.revision > old.revision
    module = core.special_scenario_gateway.registry.get("collaboration.group_formation")
    result = module._confirm_provisioning(context, confirmed_session=old)
    assert "group_provisioning_blocked" in result.reason_codes
    assert "请在卡片上点击确认建群" in result.content
    assert result.compatibility_payload["groupFormation"] == current.model_dump(by_alias=True)
    assert result.compatibility_payload["executionAudit"]["executedActions"] == []
    assert core.group_formation_service.get_session(old.id).model_dump() == current.model_dump()
    assert core.group_provisioning_service.get_plan_for_session(old.id) is None


def test_stale_handoff_cannot_display_another_actors_session(tmp_path, monkeypatch):
    core, context, session, _ = setup(tmp_path, monkeypatch, legacy=True)
    module = core.special_scenario_gateway.registry.get("collaboration.group_formation")
    result = module._confirm_provisioning(replace(context, requester_id="finance"), confirmed_session=session)
    assert "card_confirmation_scope_mismatch" in result.reason_codes
    assert "groupFormation" not in result.compatibility_payload
    assert core.group_provisioning_service.get_plan_for_session(session.id) is None
