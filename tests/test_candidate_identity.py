from __future__ import annotations

from gmagent.schema import ChatMessage, StructuredTaskDescription, TaskEvent
from gmagent.state_merger import _new_intent_conflicts_with_candidate


def test_composite_new_intent_conflicts_with_multidomain_child_facet() -> None:
    candidate = {
        "id": "candidate-compliance",
        "group_id": "candidate-identity-test",
        "event": {
            "task_description": {
                "title": "周末快闪活动合规审查",
                "objective": "确保活动物料、落地页文案及手机号数据采集符合合规要求",
                "deliverable": "合规审查清单和修正文案",
                "scope": ["活动物料", "落地页文案", "手机号数据采集"],
            }
        },
    }
    message = ChatMessage(
        id="m-bundle",
        groupId="candidate-identity-test",
        author="lead",
        text=(
            "就按今天聊出来的收一下，数据、人群、玩法、预算、合规和上线缺口"
            "都放进去，明天下午四点前给我一版能直接执行的。"
        ),
        timestamp="2026-08-03T10:00:00+08:00",
    )
    event = TaskEvent(
        event_type="create",
        operation="require_confirmation",
        affected_fields=["title", "objective", "deliverable", "scope", "deadline"],
        link_type="new_intent",
        formation_signal="task_confirmed",
        task_description=StructuredTaskDescription(
            title="周末快闪活动整合交付包",
            objective="整合数据、人群、玩法、预算、合规和上线缺口，形成可执行方案",
            deliverable="团队拿来就能执行的整合方案",
            deadline="2026-08-04T16:00:00+08:00",
            scope=[
                "渠道数据",
                "目标人群",
                "促销玩法",
                "活动预算",
                "合规审查",
                "上线缺口",
            ],
        ),
        evidence_message_ids=["m-compliance", "m-bundle"],
        reason_codes=[
            "authorized_decision",
            "cross_scope_bundle",
            "natural_execution_commitment",
            "explicit_task_confirmation",
        ],
        confidence=0.95,
    )

    assert _new_intent_conflicts_with_candidate(candidate, message, event) is True
