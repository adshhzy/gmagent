from __future__ import annotations

"""Generate an auditable checklist for commercial golden task fields."""

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
GOLDEN = ROOT / "golden_test"
FACETS = ("constraints", "dependencies", "risks", "acceptance_criteria")
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gmagent.presets import resolve_scenario_style


def load_commercial_cases() -> list[dict[str, Any]]:
    cases = []
    for level in ("easy", "medium", "hard", "extreme"):
        for path in (GOLDEN / level).glob("*.json"):
            case = json.loads(path.read_text(encoding="utf-8"))
            if resolve_scenario_style(case) != "diagnostic":
                cases.append(case)
    return sorted(cases, key=lambda item: str(item.get("id")))


def audit_cases(cases: list[dict[str, Any]]) -> dict[str, Any]:
    fields: Counter[str] = Counter()
    ambiguous: list[dict[str, Any]] = []
    unknown_people: list[dict[str, Any]] = []
    missing_evidence: list[dict[str, Any]] = []
    checklist: list[dict[str, Any]] = []
    active_tracks = 0
    for case in cases:
        messages = {
            str(item.get("id")) for item in case.get("messages") or []
            if item.get("id")
        }
        directory = _directory_aliases(case.get("group_members") or [])
        for track in case.get("tracks") or []:
            if track.get("expected_final_state") == "ignored":
                continue
            active_tracks += 1
            task = track.get("final_task") or {}
            evidence = [str(item) for item in task.get("evidence_message_ids") or []]
            absent = sorted(set(evidence) - messages)
            if absent:
                missing_evidence.append(_ref(case, track, {"message_ids": absent}))
            by_value: dict[str, list[str]] = defaultdict(list)
            for facet in FACETS:
                for value in task.get(facet) or []:
                    text = str(value)
                    fields[facet] += 1
                    by_value[_normalize(text)].append(facet)
                    checklist.append(_ref(case, track, {
                        "field": facet,
                        "value": text,
                        "candidate_evidence_message_ids": evidence,
                        "review_status": "needs_independent_review",
                    }))
            for normalized, facets in by_value.items():
                unique = list(dict.fromkeys(facets))
                if normalized and len(unique) > 1:
                    ambiguous.append(_ref(case, track, {
                        "normalized_value": normalized, "facets": unique,
                    }))
            for field in ("owner", "participants"):
                values = task.get(field)
                values = values if isinstance(values, list) else [values]
                for value in values:
                    if value and _normalize(value) not in directory:
                        unknown_people.append(_ref(case, track, {
                            "field": field, "value": str(value),
                        }))
    return {
        "schema_version": "1.0",
        "generated_on": date.today().isoformat(),
        "scope": "commercial_conversation_cases",
        "summary": {
            "cases": len(cases), "active_tracks": active_tracks,
            "facts_requiring_independent_review": len(checklist),
            "facts_by_field": dict(fields),
            "exact_cross_facet_duplicates": len(ambiguous),
            "unknown_owner_or_participant_refs": len(unknown_people),
            "tracks_with_missing_evidence_ids": len(missing_evidence),
            "per_fact_evidence_available": False,
        },
        "limitations": [
            "Current goldens attach evidence at track level, not per atomic fact.",
            "Structural validation cannot prove semantic correctness or facet choice.",
            "The checklist must be independently reviewed and adjudicated before it becomes truth.",
        ],
        "cross_facet_duplicates": ambiguous,
        "unknown_people": unknown_people,
        "missing_evidence": missing_evidence,
        "review_checklist": checklist,
    }


def render_markdown(audit: dict[str, Any]) -> str:
    summary = audit["summary"]
    lines = [
        "# 商用黄金任务字段审计清单", "",
        f"日期：{audit['generated_on']}", "",
        "## 结论", "",
        f"当前 {summary['cases']} 个商用对话案例、{summary['active_tracks']} 条有效任务轨迹共有 "
        f"{summary['facts_requiring_independent_review']} 条需求事实。现有黄金只保存轨迹级证据，"
        "没有逐事实证据和双人仲裁状态，因此这些字段尚不能视为已完成业务验真的绝对真值。", "",
        "## 结构审计", "",
        f"- 字段事实：`{json.dumps(summary['facts_by_field'], ensure_ascii=False)}`",
        f"- 跨字段完全重复：{summary['exact_cross_facet_duplicates']}",
        f"- 未命中群成员目录的 owner/participant：{summary['unknown_owner_or_participant_refs']}",
        f"- 引用不存在消息的轨迹：{summary['tracks_with_missing_evidence_ids']}",
        "", "## 下一步人工合同", "",
        "每条 `review_checklist` 需要两名标注者独立确认：原子事实、逐事实证据、允许的语义角色、"
        "required/optional；分歧经过仲裁后，才能替换当前由字段数组反推的参考答案。", "",
        "机器可读清单与本报告同名 `.json` 文件。", "",
    ]
    return "\n".join(lines)


def _directory_aliases(members: list[dict[str, Any]]) -> set[str]:
    result = set()
    for member in members:
        metadata = member.get("metadata") or {}
        for value in (
            member.get("id"), member.get("name"), member.get("displayName"),
            member.get("display_name"), *(member.get("aliases") or []),
            *(metadata.get("aliases") or []),
        ):
            if value:
                result.add(_normalize(value))
    return result


def _normalize(value: Any) -> str:
    return re.sub(r"[^0-9a-z\u4e00-\u9fff%]+", "", str(value or "").casefold())


def _ref(case: dict[str, Any], track: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
    return {
        "case_id": case.get("id"), "track_key": track.get("track_key"),
        **extra,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output-json", type=Path, required=True)
    parser.add_argument("--output-md", type=Path, required=True)
    args = parser.parse_args()
    audit = audit_cases(load_commercial_cases())
    args.output_json.parent.mkdir(parents=True, exist_ok=True)
    args.output_json.write_text(
        json.dumps(audit, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
    )
    args.output_md.write_text(render_markdown(audit), encoding="utf-8")
    print(json.dumps(audit["summary"], ensure_ascii=False))


if __name__ == "__main__":
    main()
