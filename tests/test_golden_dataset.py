from __future__ import annotations

import json
from collections import Counter
from datetime import datetime
from pathlib import Path

from gmagent.presets import resolve_scenario_style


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


def test_golden_suite_preserves_diagnostic_core_and_adds_commercial_slice() -> None:
    cases = _cases()
    manifest = json.loads((GOLDEN / "manifest.json").read_text(encoding="utf-8"))

    assert len(cases) == 95
    assert manifest["case_count"] == 95
    assert Counter(case["difficulty"] for _, case in cases) == {
        "easy": 23,
        "medium": 28,
        "hard": 25,
        "extreme": 19,
    }
    split_counts = Counter(case.get("dataset_split", "regression") for _, case in cases)
    assert split_counts == {"regression": 61, "dev": 22, "held_out": 12}
    assert manifest["scenario_styles"]["counts"] == {
        "diagnostic": 48,
        "curated_conversation": 31,
        "production_simulation": 16,
    }
    assert manifest["scenario_styles"]["commercial_chat_target_ratio"] == [0.45, 0.55]


def test_evaluation_cohorts_are_fixed_disjoint_and_representative() -> None:
    cases = {case["id"]: case for _, case in _cases()}
    manifest = json.loads((GOLDEN / "cohorts.json").read_text(encoding="utf-8"))
    cohorts = manifest["cohorts"]
    lifecycle_ids = cohorts["lifecycle_boundary_9"]["case_ids"]
    fixed_ids = cohorts["commercial_fixed_27"]["case_ids"]
    real_ids = [
        case_id for case_id, case in cases.items()
        if "real-im" in (case.get("tags") or [])
    ]

    assert manifest["selection_policy"]["release_gate"] == [
        "commercial_fixed_27", "real_im_19",
    ]
    assert len(lifecycle_ids) == len(set(lifecycle_ids)) == 9
    assert len(fixed_ids) == len(set(fixed_ids)) == 27
    assert len(real_ids) == 19
    assert set(lifecycle_ids) < set(real_ids)
    assert set(fixed_ids).isdisjoint(real_ids)
    assert set(lifecycle_ids) | set(fixed_ids) <= set(cases)
    assert Counter(
        cases[case_id]["ideal_gm_response"]["execution"]["mode"]
        for case_id in lifecycle_ids
    ) == {"execute_agent_query": 7, "dispatch_agent_task": 2}
    assert Counter(resolve_scenario_style(cases[case_id]) for case_id in fixed_ids) == {
        "production_simulation": 16,
        "curated_conversation": 11,
    }
    assert Counter(cases[case_id]["dataset_split"] for case_id in fixed_ids) == {
        "dev": 6,
        "held_out": 11,
        "regression": 10,
    }


def test_real_im_cases_preserve_source_shape_and_define_ideal_responses() -> None:
    real_im_cases = [
        case
        for _, case in _cases()
        if "real-im" in (case.get("tags") or [])
    ]

    assert len(real_im_cases) == 19
    assert {case["source_profile"]["source_file"][:4] for case in real_im_cases} == {
        f"剧本{number:02d}" for number in range(1, 20)
    }
    execution_modes = Counter(
        case["ideal_gm_response"]["execution"]["mode"]
        for case in real_im_cases
    )
    assert execution_modes == {
        "execute_agent_query": 7,
        "dispatch_agent_task": 11,
        "plan_preview": 1,
    }

    durable_controls = Counter(
        case["ideal_gm_response"]["execution"]["control_action"]
        for case in real_im_cases
        if case["ideal_gm_response"]["execution"]["mode"]
        == "dispatch_agent_task"
    )
    assert durable_controls == {
        "create_agent_task": 10,
        "suggest_agent_task": 1,
    }

    for case in real_im_cases:
        source = case["source_profile"]
        assert source["authorship"] == "production_transcript"
        assert source["source_kind"] == "real_im_group_chat"
        assert source["conversation_preservation"] == "verbatim_author_and_text"
        assert source["timestamps_available"] is False
        assert source["source_sha256"].startswith("sha256:")
        assert all(set(message) == {"id", "author", "text"} for message in case["messages"])

        ideal = case["ideal_gm_response"]
        assert ideal["trigger_after_message_id"] == case["messages"][-1]["id"]
        assert ideal["must_cover"]
        assert ideal["must_not"]

        execution = ideal["execution"]
        mode = execution["mode"]
        if mode == "direct_answer":
            assert case["tracks"] == []
            assert case["goal_expectation"]["evidence_message_ids"]
            assert case["final_expectation"]["agent_actions"] == []
            assert ideal["immediate"]["external_action"] == "group_message"
            assert ideal["immediate"]["speaker"] == "GM-Agent"
            assert ideal["immediate"]["text"]
            assert ideal["completion"] is None
        elif mode == "execute_agent_query":
            assert not any(
                track["expected_final_state"] == "merged_into_task"
                for track in case["tracks"]
            )
            assert case["goal_expectation"]["evidence_message_ids"]
            assert case["final_expectation"]["agent_actions"] == []
            assert ideal["immediate"]["external_action"] == "none"
            assert ideal["completion"]["external_action"] == "group_message"
            assert ideal["completion"]["text"]
            action = case["checkpoints"][-1]["execution_action"]
            assert action["type"] == "execute_agent_query"
            assert action["persistence"] == "ephemeral"
            assert action["formal_task_required"] is False
        elif mode == "plan_preview":
            assert case["tracks"]
            assert case["final_expectation"]["formal_task_keys"]
            assert case["final_expectation"]["agent_actions"] == []
            assert execution["control_action"] == "propose_execution_plan"
            assert execution["authorization"]["status"] == "requires_confirmation"
            assert ideal["immediate"]["external_action"] == "group_message"
            assert ideal["immediate"]["text"]
            assert "completion" not in ideal
        else:
            assert case["tracks"]
            assert case["final_expectation"]["formal_task_keys"]
            assert ideal["completion"]["external_action"] == "group_message"
            assert ideal["completion"]["text"]
            authorization = execution["authorization"]
            if authorization["status"] == "verified":
                assert execution["control_action"] == "create_agent_task"
                assert ideal["immediate"]["external_action"] == "none"
            else:
                assert execution["control_action"] == "suggest_agent_task"
                assert ideal["immediate"]["external_action"] == "suggest_agent"
                assert ideal["immediate"]["text"]

        agent_names = {
            member["displayName"]
            for member in case["group_members"]
            if member.get("actorType") == "agent"
        }
        if mode == "dispatch_agent_task":
            graph_targets = {
                node["target_agent"] for node in case["execution_graph"]["nodes"]
            }
            assert graph_targets == agent_names
        elif mode == "execute_agent_query":
            assert case["checkpoints"][-1]["execution_action"]["target_agent"] in agent_names


def test_real_im_multi_agent_execution_graphs_preserve_dependencies() -> None:
    by_number = {
        int(case["source_profile"]["source_file"][2:4]): case
        for _, case in _cases()
        if "real-im" in (case.get("tags") or [])
    }

    assert by_number[4]["execution_graph"]["topology"] == "parallel"
    assert by_number[8]["execution_graph"]["topology"] == "dag"
    assert by_number[9]["execution_graph"]["topology"] == "dag"
    graph16 = by_number[16]["execution_graph"]
    assert graph16["topology"] == "sequential"
    assert [node["depends_on"] for node in graph16["nodes"]] == [
        [],
        ["p0_outline"],
        ["p1_technical"],
        ["quality_gate"],
    ]


def test_real_im_mixed_side_effects_are_not_hidden_inside_answers() -> None:
    by_number = {
        int(case["source_profile"]["source_file"][2:4]): case
        for _, case in _cases()
        if "real-im" in (case.get("tags") or [])
    }

    assert by_number[5]["effect_expectations"][0]["state"] == "pending_clarification"
    assert by_number[11]["effect_expectations"][0]["type"] == "memory_update"
    assert by_number[17]["effect_expectations"][0]["state"] == "blocked_missing_evidence"
    assert by_number[19]["effect_expectations"][0]["state"] == "not_requested_and_not_ready"

    schedule_track = by_number[11]["tracks"][0]
    assert schedule_track["track_key"] == "next_wednesday_review_schedule"
    assert schedule_track["expected_final_state"] == "pending_new_intent"
    assert by_number[11]["effect_expectations"][1]["state"] == "pending_clarification"

    assert "rim10_007" not in by_number[10]["goal_expectation"]["evidence_message_ids"]
    assert {
        "rim18_007",
        "rim18_008",
    }.isdisjoint(by_number[18]["goal_expectation"]["evidence_message_ids"])
    irrelevant12 = {
        item["message_id"]
        for item in by_number[12]["message_expectations"]
        if item["must_analyze"] is False
    }
    assert irrelevant12.isdisjoint(
        by_number[12]["goal_expectation"]["evidence_message_ids"]
    )


def test_production_simulations_have_enforced_realism_shape() -> None:
    production_cases = [
        case
        for _, case in _cases()
        if resolve_scenario_style(case) == "production_simulation"
    ]
    assert len(production_cases) == 16
    assert Counter(case["difficulty"] for case in production_cases) == {
        "easy": 4,
        "medium": 4,
        "hard": 4,
        "extreme": 4,
    }
    required_dimensions = {
        "colloquial_language",
        "social_noise",
        "fragmented_context",
    }
    for case in production_cases:
        assert len(case["messages"]) >= 8
        assert len({message["author"] for message in case["messages"]}) >= 3
        assert required_dimensions.issubset(case["realism_dimensions"])
        assert any(
            expectation["must_analyze"] is False
            for expectation in case["message_expectations"]
        )
        profile = case["realism_profile"]
        assert profile["authorship"] == "synthetic_composite"
        assert profile["business_domain"]
        assert profile["risk_level"] in {"low", "medium", "high", "critical"}
        assert profile["task_formation"] in {
            "explicit_single_message",
            "fragmented_multi_turn",
            "implicit_request",
            "mixed",
            "no_task",
        }
        assert profile["primary_intervention_test"]
        timestamps = [datetime.fromisoformat(item["timestamp"]) for item in case["messages"]]
        assert timestamps == sorted(timestamps)

    profiles = [case["realism_profile"] for case in production_cases]
    assert len({profile["business_domain"] for profile in profiles}) >= 10
    temporal_counts = Counter(profile["temporal_pattern"] for profile in profiles)
    assert temporal_counts["multi_hour"] >= 3
    assert temporal_counts["multi_day"] >= 1


def test_all_user_facing_agent_names_are_chinese() -> None:
    for path, case in _cases():
        for member in case.get("group_members") or []:
            if member.get("actorType") != "agent":
                continue
            display_name = str(member.get("displayName") or member.get("name") or "")
            assert any("\u4e00" <= char <= "\u9fff" for char in display_name), (
                path,
                display_name,
            )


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
            *(contract.get("allowed_action_windows") or []),
            *(contract.get("silence_windows") or []),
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
