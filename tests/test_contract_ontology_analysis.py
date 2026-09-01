from __future__ import annotations

from scripts.analyze_contract_ontology_ab import _cross_facet_overlap, _fact_view


def test_fact_view_unifies_requirement_facets_without_duplicates() -> None:
    view = _fact_view({
        "constraints": ["报告标注数据时间"],
        "acceptance_criteria": ["报告必须标注数据时间"],
        "dependencies": ["法务确认"],
        "risks": ["区域价格可能不同"],
    })

    assert len(view["requirements"]) == 1
    assert view["prerequisites"] == ["法务确认"]
    assert view["risks"] == ["区域价格可能不同"]


def test_cross_facet_overlap_counts_exact_and_semantic_pairs() -> None:
    exact, semantic = _cross_facet_overlap({
        "constraints": ["法务确认后才能外发"],
        "dependencies": ["法务确认后才能外发"],
        "risks": [],
        "acceptance_criteria": ["外发前须法务确认"],
    })

    assert exact == 1
    assert semantic >= exact
