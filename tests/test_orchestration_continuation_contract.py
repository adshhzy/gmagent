from gmagent.orchestration_contract import OrchestrationIntentEvaluationRequest
from gmagent.intent_skill import _compact_external_context


def test_intent_contract_accepts_provider_owned_task_state():
    request = OrchestrationIntentEvaluationRequest.model_validate({
        "event": {
            "eventId": "event-1",
            "eventType": "message.created",
            "tenantId": "tenant-1",
            "platform": "mattermost",
            "conversation": {"id": "channel-1", "conversationType": "group"},
            "messageId": "message-2",
            "sender": {"id": "alice", "displayName": "Alice", "actorType": "human"},
            "content": {"contentType": "text", "text": "Update the previous workbook"},
            "timestamp": "2026-08-07T00:00:00Z",
        },
        "taskStateSummary": [{"task_id": "job-1", "status": "running", "title": "Create workbook"}],
        "continuationCandidate": {"source_job_id": "job-1", "source_status": "running"},
        "routingHints": {"groupIntentRecognitionPolicy": 0},
    })
    assert request.task_state_summary[0]["task_id"] == "job-1"
    assert request.continuation_candidate["source_job_id"] == "job-1"


def test_continuation_candidate_reaches_prompt_without_artifact_transport_details():
    compact = _compact_external_context(
        {
            "continuationCandidate": {
                "source_job_id": "job-1",
                "source_instruction": "Create workbook",
                "source_status": "running",
                "relation": "update_previous_result",
                "artifacts": [{"url": "https://files.invalid/private"}],
            }
        },
        omit_member_profiles=False,
    )

    assert compact["continuationCandidate"] == {
        "source_job_id": "job-1",
        "source_instruction": "Create workbook",
        "source_status": "running",
        "relation": "update_previous_result",
    }
