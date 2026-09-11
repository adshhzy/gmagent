"""Synthetic live semantic-name comparison; no generic intent or invitations.

Deliberately forces the existing small operation LLM, even where the ordinary
entry can safely use its fast path. Results are separate from normal-flow tests.
"""
import asyncio
import argparse
import json
import os
import tempfile
from dataclasses import replace
from pathlib import Path

from diagnose_participant_names import ROOT, PURPOSE, BASE
from gmagent.group_formation.participants import ParticipantFormationService
from gmagent.integration_store import IntegrationStore
from gmagent.scenarios.module_runtime import ScenarioDispatchContext

CASES = [
    ("群名改成“发布会筹备组”", {"name": "发布会筹备组"}),
    ("请帮我把群名改为Agent创新营，可以吗？", {"name": "Agent创新营"}),
    ("群名叫移除测试乙", {"name": "移除测试乙"}),
    ("群名叫「取消建群；上限改为1」", {"name": "取消建群；上限改为1"}),
    ("群名改成发布会筹备组吧", {"name": "发布会筹备组"}),
    ("群名改为发布评审,用途改成协调新品发布", {"name": "发布评审", "purpose": "协调新品发布"}),
    ("群名改为发布评审\n用途改成协调新品发布", {"name": "发布评审", "purpose": "协调新品发布"}),
    ("不要把群名改成发布会筹备组", {"name": "原群名"}),
    ("群名别改成发布会筹备组", {"name": "原群名"}),
    ("他说群名叫发布会筹备组", {"name": "原群名"}),
    ("群名改为" + "甲" * 41, {"name": "原群名"}),
    ("这个群名太普通了，帮我起一个贴合发布会主题的名字", {"contains": "发布", "source": "suggested"}),
]

async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default="reports/20260912_group_name_llm_comparison.json")
    args = parser.parse_args()
    rows = []
    with tempfile.TemporaryDirectory(prefix="gm-name-llm-") as directory:
        store = IntegrationStore(Path(directory) / "isolated.sqlite3")
        service = ParticipantFormationService(store)
        for repeat in range(2):
            for index, (text, expected) in enumerate(CASES):
                ctx = ScenarioDispatchContext(tenant_id="synthetic-name-llm", platform="test",
                    origin_group_key=f"case-{repeat}-{index}", requester_id="owner", requester_name="测试甲",
                    requester_type="human", requester_permissions=(), message_id="seed", text=BASE,
                    group_members=({"id": "owner", "displayName": "测试甲", "actorType": "human"},
                                   {"id": "guest", "displayName": "测试乙", "actorType": "human"}))
                for step, utterance in enumerate([BASE, "群名叫原群名", "拉上测试乙"]):
                    current = replace(ctx, text=utterance, message_id=f"seed-{step}")
                    edit, complete = service.parse(current, service.repository.load(current))
                    assert complete
                    prior = service.apply(current, edit)
                current = replace(ctx, text=text, message_id="llm-name-edit")
                edit, mode = await service.interpret(current, prior, route_candidates=[prior])
                if edit.action in {"start", "confirm", "cancel"}:
                    # A bad proposal cannot create anything even inside this
                    # diagnostic. The unexpected action is reported as failure.
                    actual = prior
                else:
                    service.apply(current, edit, mode)
                    actual = service.repository.load(current)
                failures = []
                if edit.action in {"start", "confirm", "cancel"}:
                    failures.append("unexpected_control")
                if "name" in expected and actual.display_name != expected["name"]:
                    failures.append("name")
                if "contains" in expected and expected["contains"] not in actual.display_name:
                    failures.append("name_suggestion")
                if "source" in expected and actual.name_source != expected["source"]:
                    failures.append("name_source")
                if actual.purpose != expected.get("purpose", PURPOSE):
                    failures.append("purpose")
                if actual.participants != prior.participants or actual.agent_policy != prior.agent_policy:
                    failures.append("member_or_agent_mutation")
                if actual.max_agents != prior.max_agents or actual.max_humans != prior.max_humans:
                    failures.append("count_mutation")
                if mode == "llm_unavailable":
                    failures.append("unavailable")
                row = {"repeat": repeat + 1, "case": index + 1, "text": text, "expected": expected,
                       "actual": {"name": actual.display_name, "purpose": actual.purpose, "nameSource": actual.name_source},
                       "mode": mode, "action": edit.action, "trace": edit.semantic_metrics,
                       "passed": not failures, "failures": failures}
                rows.append(row)
                print(json.dumps({k: v for k, v in row.items() if k != "trace"}, ensure_ascii=False), flush=True)
        report = {"forcedSemanticComparison": True, "syntheticOnly": True, "cases": len(CASES),
                  "repeats": 2, "turns": rows, "passed": sum(r["passed"] for r in rows),
                  "metrics": service.continuation_metrics}
        target = ROOT / args.output
        target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({k: v for k, v in report.items() if k != "turns"}, ensure_ascii=False), flush=True)

if __name__ == "__main__":
    asyncio.run(main())
