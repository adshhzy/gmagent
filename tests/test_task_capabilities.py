from gmagent.engine import _infer_target_agent
from gmagent.schema import (
    ChatMessage,
    IntentResult,
    StructuredTaskDescription,
    TaskEvent,
)
from gmagent.state_merger import _suggested_agent_for_event
from gmagent.task_capabilities import capability_requirements_for_task_kind


def _members() -> list[dict]:
    return [
        {
            "id": "agent-campaign",
            "name": "活动统筹助手",
            "actor_type": "agent",
            "roles": ["campaign_coordination"],
            "metadata": {
                "capabilities": [{"id": "campaign_coordination"}],
            },
        },
        {
            "id": "agent-calendar",
            "name": "日程助手",
            "actor_type": "agent",
            "roles": ["schedule_management"],
            "metadata": {
                "capabilities": [{"id": "schedule_management"}],
            },
        },
    ]


def _event(task_kind: str, title: str) -> TaskEvent:
    return TaskEvent(
        event_type="create",
        operation="propose_update",
        link_type="new_intent",
        work_relation="independent_work",
        task_kind=task_kind,
        formation_signal="none",
        task_description=StructuredTaskDescription(title=title),
        evidence_message_ids=["m-typed-route"],
        confidence=0.9,
    )


def test_task_kind_capability_mapping_is_closed_and_conservative() -> None:
    assert capability_requirements_for_task_kind("calendar_change") == (
        "schedule_management",
    )
    assert capability_requirements_for_task_kind("coordination_project") == ()
    assert capability_requirements_for_task_kind("research") == ("research",)
    assert capability_requirements_for_task_kind("general") == ()
    assert capability_requirements_for_task_kind("unknown") == ()


def test_event_local_task_kind_routes_to_exact_directory_capability() -> None:
    schedule = _event("calendar_change", "销售复盘会议改期")
    campaign = _event("coordination_project", "快闪活动发布")
    campaign.required_capabilities = ["campaign_coordination"]

    assert _suggested_agent_for_event(schedule, _members()) == "日程助手"
    assert _suggested_agent_for_event(campaign, _members()) == "活动统筹助手"


def test_message_level_router_uses_task_kind_for_single_event() -> None:
    message = ChatMessage(
        id="m-typed-route",
        author="运营-小乔",
        text="按已经确定的安排执行。",
        timestamp="2026-08-16T09:00:00+08:00",
    )
    result = IntentResult(task_events=[
        _event("calendar_change", "销售复盘会议改期")
    ])

    assert _infer_target_agent(result, message, _members()) == "日程助手"


def test_message_level_router_does_not_collapse_compound_task_kinds() -> None:
    message = ChatMessage(
        id="m-typed-route",
        author="运营-小乔",
        text="按已经确定的安排执行。",
        timestamp="2026-08-16T09:00:00+08:00",
    )
    campaign = _event("coordination_project", "快闪活动发布")
    campaign.required_capabilities = ["campaign_coordination"]
    result = IntentResult(task_events=[
        _event("calendar_change", "销售复盘会议改期"),
        campaign,
    ])

    # The per-event projector, not a message-wide guess, owns compound routing.
    assert _infer_target_agent(result, message, _members()) is None
