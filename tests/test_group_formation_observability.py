from gmagent.group_formation.observability import (
    with_formation_outbox_timings,
    with_formation_timings,
)


def test_outbox_ack_is_not_card_rendering():
    item = {
        "payload": {"groupFormationSession": {"sessionId": "session"}},
        "status": "pending", "createdAt": "2026-09-06T12:00:00Z",
        "deliveredAt": "2026-09-06T12:00:01Z",
    }
    assert with_formation_outbox_timings(item)["formationTimings"] == {
        "outboxDeliveryMs": None, "cardDeliveryMs": None,
    }
    item["status"] = "delivered"
    assert with_formation_outbox_timings(item)["formationTimings"] == {
        "outboxDeliveryMs": 1000, "cardDeliveryMs": None,
    }
    assert "formationTimings" not in item


def test_unrelated_outbox_and_receipts_are_unchanged():
    item = {"payload": {"text": "hello"}, "status": "delivered"}
    assert with_formation_outbox_timings(item) is item
    assert with_formation_timings({}) == {}
    for payload in ({"specialScenario": "other-module-data"}, ["other-module-data"]):
        unrelated = {"payload": payload}
        assert with_formation_outbox_timings(unrelated) is unrelated


def test_retry_timings_dont_mislabel_second_attempt_as_queue_time():
    receipt = {
        "result": {"scenarioType": "collaboration.group_formation"},
        "attempts": 2, "acceptedAt": "2026-09-06T12:00:00Z",
        "startedAt": "2026-09-06T12:00:03Z", "completedAt": "2026-09-06T12:00:05Z",
    }
    assert with_formation_timings(receipt)["formationTimings"] == {
        "queueMs": None, "latestAttemptMs": 2000, "serverTotalMs": 5000,
        "processingAttempts": 2, "cardDeliveryMs": None,
    }
