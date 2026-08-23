from __future__ import annotations

from gmagent.evaluation_identity import EvaluationIdentityMap


def test_evaluation_transport_hides_semantic_fixture_labels() -> None:
    case_id = "generated_extreme_dependency_cancel"
    messages = [
        {"id": f"{case_id}_001", "text": "新增一项工作。"},
        {
            "id": f"{case_id}_002",
            "replyToMessageId": f"{case_id}_001",
            "text": "继续。",
        },
    ]
    identity = EvaluationIdentityMap.for_case(case_id, messages)

    runtime = [identity.runtime_message(message) for message in messages]

    assert all("dependency_cancel" not in item["id"] for item in runtime)
    assert all("dependency_cancel" not in item["groupId"] for item in runtime)
    assert runtime[1]["replyToMessageId"] == runtime[0]["id"]


def test_evaluation_transport_restores_ids_before_scoring() -> None:
    case_id = "generated_extreme_dependency_cancel"
    messages = [{"id": f"{case_id}_001", "text": "新增一项工作。"}]
    identity = EvaluationIdentityMap.for_case(case_id, messages)
    runtime = identity.runtime_message(messages[0])

    restored = identity.restore_snapshot({
        "messages": [runtime],
        "decisions": [{
            "message_id": runtime["id"],
            "evidence_message_ids": [runtime["id"]],
        }],
    })

    assert restored["messages"][0]["id"] == messages[0]["id"]
    assert restored["messages"][0]["groupId"] == case_id
    assert restored["decisions"][0]["message_id"] == messages[0]["id"]
    assert restored["decisions"][0]["evidence_message_ids"] == [messages[0]["id"]]
