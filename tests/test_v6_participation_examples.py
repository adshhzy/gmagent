from __future__ import annotations

from gmagent.domain_contracts import UnifiedMessageObservationV6
from gmagent.intent_v6.participation_examples import select_participation_examples


def _observation(*, act_type: str, semantic_kind: str, deltas=None):
    return UnifiedMessageObservationV6.model_validate({
        "message_id": "m1",
        "message_acts": [{
            "act_type": act_type,
            "semantic_kind": semantic_kind,
            "evidence_message_ids": ["m1"],
            "confidence": 0.95,
        }],
        "task_deltas": deltas or [],
        "context_links": [],
    })


def test_retrieves_realtime_boundary_without_language_matching() -> None:
    examples = select_participation_examples(
        _observation(act_type="question", semantic_kind="realtime_query")
    )

    assert [item["case"] for item in examples] == ["实时信息查询"]
    assert "不得用模型记忆" in examples[0]["avoid"]


def test_retrieves_context_control_boundary() -> None:
    examples = select_participation_examples(
        _observation(act_type="refine", semantic_kind="one_shot_action")
    )

    assert [item["case"] for item in examples] == ["上下文切换"]


def test_examples_are_bounded_and_deduplicated() -> None:
    observation = _observation(
        act_type="question",
        semantic_kind="diagnostic_request",
        deltas=[{
            "intent_key": "work-1",
            "link_type": "new_intent",
            "link_id": None,
            "event_type": "create",
            "operation": "propose_update",
            "task_kind": "incident_response",
            "formation_signal": "task_confirmed",
            "execution_commitment": "request_only",
            "execution_triggers": ["explicit_start"],
            "execution_trigger": "explicit_start",
            "field_ops": [{
                "field": "title",
                "operation": "set",
                "value": "定位生产故障",
                "evidence_message_ids": ["m1"],
            }, {
                "field": "risk",
                "operation": "add",
                "value": "订单受阻",
                "evidence_message_ids": ["m1"],
            }],
            "evidence_message_ids": ["m1"],
            "confidence": 0.95,
        }],
    )

    examples = select_participation_examples(observation)

    assert len(examples) == 2
    assert [item["case"] for item in examples] == ["授权执行与许可", "阻塞协作"]
    assert "仍可首次建议" in examples[0]["avoid"]
