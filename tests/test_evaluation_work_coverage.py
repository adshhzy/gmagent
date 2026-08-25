from __future__ import annotations

from gmagent.evaluation_work_coverage import decision_work_coverage_text


def test_suggestion_coverage_includes_its_structured_source_work() -> None:
    text = decision_work_coverage_text(
        {"source_work_refs": ["work:work-insight"]},
        {"tasks": [{
            "id": "task-1",
            "work_intent_id": "work-insight",
            "constraints": ["未确认事实标待核实"],
            "acceptance_criteria": ["首批交付三篇提纲"],
        }]},
    )

    assert '"约束要求"' in text
    assert '"验收"' in text
    assert '"任务"' not in text
    assert "未确认事实标待核实" in text
