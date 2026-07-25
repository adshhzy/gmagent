from __future__ import annotations

from collections import Counter

from gmagent.task_graph_golden import (
    list_task_graph_cases,
    load_task_graph_case,
    validate_task_graph_golden_suite,
)


def test_task_graph_golden_suite_has_expected_shape_and_splits() -> None:
    report = validate_task_graph_golden_suite()
    cases = list_task_graph_cases()

    assert report["case_count"] == 40
    assert report["difficulty_counts"] == {
        "easy": 10,
        "medium": 10,
        "hard": 10,
        "extreme": 10,
    }
    assert report["split_counts"] == {
        "regression": 24,
        "dev": 8,
        "held_out": 8,
    }
    assert report["suite_hash"].startswith("sha256:")
    assert Counter(case["difficulty"] for case in cases) == report["difficulty_counts"]
    assert Counter(case["dataset_split"] for case in cases) == report["split_counts"]
    assert len({case["id"] for case in cases}) == 40


def test_every_case_resolves_complete_executable_group_members() -> None:
    for case in list_task_graph_cases():
        assert case["group_members"], case["id"]
        assert case["source_agent_task_id"].startswith("agent_task_")
        for member in case["group_members"]:
            assert member["actorType"] == "agent"
            assert member["metadata"]["capabilities"]
            if member["metadata"].get("enabled", True):
                assert member["metadata"].get("execution"), (case["id"], member["id"])


def test_filters_and_case_loader_return_independent_copies() -> None:
    held_out_hard = list_task_graph_cases(
        difficulties=["hard"],
        dataset_splits=["held_out"],
    )
    assert {case["id"] for case in held_out_hard} == {
        "tg_hard_heldout_financial_close",
        "tg_hard_heldout_product_recall",
    }

    first = load_task_graph_case("tg_easy_user_defined_two_nodes")
    first["task"]["title"] = "mutated"
    second = load_task_graph_case("tg_easy_user_defined_two_nodes")
    assert second["task"]["title"] != "mutated"
