from __future__ import annotations

import json
from pathlib import Path

from scripts.analyze_contract_ontology_ab import (
    _cross_facet_overlap,
    _fact_view,
    _native_v2_contracts,
    _native_v2_fact_view,
    _native_v7_fact_view,
    _v2_gold_fact_view,
    _v2_gold_index,
)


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


def test_v2_gold_view_uses_typed_values_directly() -> None:
    view = _v2_gold_fact_view({
        "requirements": [{"statement": "报告可编辑"}],
        "prerequisites": [{"condition": "取得数据"}],
        "risks": [{"scenario": "数据可能过期"}],
    })

    assert view == {
        "requirements": ["报告可编辑"],
        "prerequisites": ["取得数据"],
        "risks": ["数据可能过期"],
    }


def test_reviewed_v2_gold_is_complete_and_evidence_backed() -> None:
    root = Path(__file__).resolve().parents[1]
    golden_root = root / "golden_test"
    payload = json.loads(
        (golden_root / "contract_ontology_v2_shadow_15.json").read_text(
            encoding="utf-8-sig"
        )
    )
    cohorts = json.loads(
        (golden_root / "cohorts.json").read_text(encoding="utf-8-sig")
    )["cohorts"]
    expected_ids = set(cohorts["contract_ontology_v2_shadow_15"]["case_ids"])
    index = _v2_gold_index(payload)

    assert payload["ontology_version"] == "2"
    assert set(index) == expected_ids

    case_files = {}
    for path in golden_root.rglob("*.json"):
        try:
            case = json.loads(path.read_text(encoding="utf-8-sig"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            continue
        if isinstance(case, dict) and case.get("id") in expected_ids:
            case_files[str(case["id"])] = case

    value_keys = {
        "requirements": ("statement", {"execution", "completion", "continuous"}),
        "prerequisites": ("condition", {"start", "completion"}),
        "risks": ("scenario", None),
    }
    for case_id, tracks in index.items():
        source = case_files[case_id]
        source_tracks = {str(track["track_key"]) for track in source["tracks"]}
        source_message_ids = {str(message["id"]) for message in source["messages"]}
        assert set(tracks) == source_tracks
        for track in tracks.values():
            seen_values = set()
            for facet, (value_key, timing_values) in value_keys.items():
                for item in track.get(facet) or []:
                    value = str(item.get(value_key) or "").strip()
                    evidence = set(map(str, item.get("evidence_message_ids") or []))
                    assert value
                    assert evidence
                    assert evidence <= source_message_ids
                    assert value not in seen_values
                    seen_values.add(value)
                    if timing_values is not None:
                        timing_key = (
                            "applies_at" if facet == "requirements" else "needed_before"
                        )
                        assert item.get(timing_key) in timing_values


def test_native_v2_view_uses_latest_matching_canonical_snapshot() -> None:
    run = {
        "snapshot": {
            "llm_calls": [
                {
                    "task_contract_ontology_version": "2",
                    "task_contract_compilation": {
                        "contracts": [{
                            "canonical": {
                                "title": {"value": "发布检查单"},
                                "requirements": [{"statement": "旧要求"}],
                                "prerequisites": [],
                                "risks": [],
                            }
                        }]
                    },
                },
                {
                    "task_contract_ontology_version": "2",
                    "task_contract_compilation": {
                        "contracts": [{
                            "canonical": {
                                "title": {"value": "发布检查单"},
                                "requirements": [{"statement": "最终要求"}],
                                "prerequisites": [{"condition": "法务确认"}],
                                "risks": [],
                            }
                        }]
                    },
                },
            ]
        }
    }

    view = _native_v2_fact_view(
        _native_v2_contracts(run),
        {"title": "发布检查单"},
    )

    assert view["requirements"] == ["最终要求"]
    assert view["prerequisites"] == ["法务确认"]


def test_native_v7_view_uses_exact_persisted_work_identity() -> None:
    run = {
        "snapshot": {
            "native_task_contracts": {
                "task:t1": {
                    "facts": [
                        {
                            "active": True,
                            "fact": {
                                "kind": "requirement",
                                "value": "报告标注来源",
                            },
                        },
                        {
                            "active": True,
                            "fact": {
                                "kind": "prerequisite",
                                "value": "取得法务批准",
                            },
                        },
                        {
                            "active": False,
                            "fact": {
                                "kind": "risk",
                                "value": "旧风险",
                            },
                        },
                    ],
                }
            }
        }
    }
    view = _native_v7_fact_view(
        run, "t1", {"__work_type": "task", "title": "报告"},
    )
    assert view == {
        "requirements": ["报告标注来源"],
        "prerequisites": ["取得法务批准"],
        "risks": [],
    }
