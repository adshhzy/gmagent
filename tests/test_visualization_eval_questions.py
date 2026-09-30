"""Question fixtures are answer rubrics, never invented participant outcomes."""
from collections import Counter
import json
from pathlib import Path

import pytest

from gmagent.visualization.evaluation.dataset import load_dataset
from gmagent.visualization.evaluation.runner import evaluator_hashes
from gmagent.visualization.evaluation.study import evaluate_study

ROOT = Path(__file__).resolve().parents[1]


def test_question_rubrics_only_use_active_evidence_at_the_selected_checkpoint():
    dataset = load_dataset(ROOT / "visualization_eval" / "cases.json")
    questions = json.loads((ROOT / "visualization_eval" / "reading_questions.json").read_text(encoding="utf-8"))
    points = {(case["id"], point["id"]): point for case in dataset["cases"] for point in case["checkpoints"]}
    assert len(questions) == 16
    assert set(Counter(question["caseId"] for question in questions.values()).values()) == {2}
    for question_id, question in questions.items():
        assert question_id and question["prompt"] and question["expectedAnswerRubric"]
        assert "correct" not in question and "durationMs" not in question
        point = points[(question["caseId"], question["checkpointId"])]
        active = {message["id"] for message in point["snapshot"]["messages"]
                  if message.get("metadata", {}).get("lifecycleStatus", "active") == "active"}
        assert question["evidenceIds"] and set(question["evidenceIds"]) <= active
    assert evaluate_study([], questions=questions)["status"] == "no_data"


def test_question_from_another_case_cannot_silently_enter_a_comparison():
    questions = {"q": {"caseId": "a"}}
    row = {"participantId": "p", "caseId": "b", "questionId": "q", "condition": "orbit", "correct": True, "durationMs": 10}
    with pytest.raises(ValueError, match="caseId"):
        evaluate_study([row], questions=questions)


def test_observation_templates_do_not_fabricate_user_or_performance_results():
    for name in ("study_observations.template.json", "performance_observations.template.json"):
        assert json.loads((ROOT / "visualization_eval" / name).read_text(encoding="utf-8")) == []


def test_current_evaluator_hashes_are_separate_from_observation_producer():
    hashes = evaluator_hashes()
    assert set(hashes) == {"metrics.py", "dataset.py", "runner.py", "study.py"}
    assert all(len(value) == 64 for value in hashes.values())
