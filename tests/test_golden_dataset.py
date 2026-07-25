from __future__ import annotations

import json
from collections import Counter
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
GOLDEN = ROOT / "golden_test"
LEVELS = ("easy", "medium", "hard", "extreme")
FINAL_STATES = {
    "merged_into_task", "pending_new_intent", "pending_task_change",
    "reopened_task_change", "ignored",
}


def _cases() -> list[tuple[Path, dict]]:
    return [
        (path, json.loads(path.read_text(encoding="utf-8")))
        for level in LEVELS
        for path in sorted((GOLDEN / level).glob("*.json"))
    ]


def test_golden_suite_has_balanced_sixty_case_distribution() -> None:
    cases = _cases()
    manifest = json.loads((GOLDEN / "manifest.json").read_text(encoding="utf-8"))

    assert len(cases) == 60
    assert manifest["case_count"] == 60
    assert Counter(case["difficulty"] for _, case in cases) == {
        "easy": 15,
        "medium": 15,
        "hard": 15,
        "extreme": 15,
    }
    split_counts = Counter(case.get("dataset_split", "regression") for _, case in cases)
    assert split_counts == {"regression": 32, "dev": 16, "held_out": 12}


def test_held_out_cases_are_independent_and_balanced() -> None:
    cases = [case for _, case in _cases()]
    held_out = [case for case in cases if case["dataset_split"] == "held_out"]

    assert Counter(case["difficulty"] for case in held_out) == {
        "easy": 3,
        "medium": 3,
        "hard": 3,
        "extreme": 3,
    }
    assert all(not case.get("generated_by") for case in held_out)

    held_out_conversations = {
        case["id"]: tuple(
            " ".join(message["text"].split())
            for message in case["messages"]
        )
        for case in held_out
    }
    for case in cases:
        if case["dataset_split"] == "held_out":
            continue
        tuning_texts = tuple(
            " ".join(message["text"].split())
            for message in case["messages"]
        )
        for held_texts in held_out_conversations.values():
            assert tuning_texts != held_texts
            assert len(set(tuning_texts).intersection(held_texts)) < 2


def test_golden_cases_have_valid_references_and_required_final_fields() -> None:
    case_ids: set[str] = set()
    global_message_ids: set[str] = set()
    for path, case in _cases():
        assert case["id"] not in case_ids
        case_ids.add(case["id"])
        assert case["difficulty"] == path.parent.name
        assert case["dataset_split"] in {"regression", "dev", "held_out"}
        assert case.get("messages")

        message_ids = [item["id"] for item in case["messages"]]
        assert len(message_ids) == len(set(message_ids))
        assert not global_message_ids.intersection(message_ids)
        global_message_ids.update(message_ids)

        track_keys = [item["track_key"] for item in case.get("tracks") or []]
        assert len(track_keys) == len(set(track_keys))
        for track in case.get("tracks") or []:
            assert track["expected_final_state"] in FINAL_STATES
            final_task = track.get("final_task") or {}
            assert set(final_task) >= {
                "owner", "participants", "deadline", "constraints", "dependencies",
                "risks", "acceptance_criteria", "evidence_message_ids",
            }
            assert set(final_task["evidence_message_ids"]).issubset(message_ids)

        for expectation in case.get("message_expectations") or []:
            assert expectation["message_id"] in message_ids
            assert set(expectation.get("track_keys") or []).issubset(track_keys)
            if not expectation["must_analyze"]:
                assert expectation["role"] == "irrelevant"
                assert expectation["intent_effect"] == "none"
                assert not expectation["track_keys"]
        for checkpoint in case.get("checkpoints") or []:
            assert checkpoint["after_message_id"] in message_ids
            action = checkpoint.get("human_action") or {}
            if action:
                assert action.get("track_key") in track_keys


def test_all_contract_windows_reference_messages_in_their_case() -> None:
    contracts = json.loads(
        (GOLDEN / "evaluation_contracts.json").read_text(encoding="utf-8")
    ).get("cases") or {}
    cases = {case["id"]: case for _, case in _cases()}
    for case_id, contract in contracts.items():
        assert case_id in cases
        message_ids = {item["id"] for item in cases[case_id]["messages"]}
        for window in [
            *(contract.get("opportunity_windows") or []),
            *(contract.get("forbidden_action_windows") or []),
        ]:
            assert window["earliest_after"] in message_ids
            assert window["latest_after"] in message_ids


def test_generated_merged_tasks_only_expect_facts_present_in_evidence() -> None:
    for _, case in _cases():
        if not case.get("generated_by"):
            continue
        messages = {item["id"]: item["text"] for item in case["messages"]}
        for track in case.get("tracks") or []:
            if track.get("expected_final_state") != "merged_into_task":
                continue
            task = track["final_task"]
            evidence_text = "\n".join(
                messages[message_id] for message_id in task["evidence_message_ids"]
            )
            assert task["owner"] in evidence_text
            assert task["deadline"] in evidence_text
            for field in ("constraints", "dependencies", "acceptance_criteria"):
                for expected_value in task[field]:
                    assert expected_value in evidence_text
