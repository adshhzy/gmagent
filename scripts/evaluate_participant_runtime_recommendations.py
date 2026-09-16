"""Explicit, read-only model diagnostic for technical vs business recommendations.

Run with the business snapshot as cwd. Uses synthetic context, no store or IM,
and writes a new report only. Two exposed examples are not an acceptance set.
"""
import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import sys


async def evaluate(model):
    from scripts.participant_conversation_live_recommender import RecordingInterpreter
    from gmagent.group_formation.directory import JsonAgentDirectory
    from gmagent.group_formation.participant_agents import ParticipantAgentResolver
    from gmagent.group_formation.service import GroupFormationService
    from gmagent.scenarios.module_runtime import ScenarioDispatchContext

    interpreter = RecordingInterpreter(enabled=True, model=model)
    directory = Path("agent_directory/agents.json")
    resolver = ParticipantAgentResolver(GroupFormationService(JsonAgentDirectory(directory),
        store=None, language_interpreter=interpreter))
    rows = []
    cases = [("technical_latency", "讨论一句话建群的时延瓶颈，定位接口和模型调用的性能问题", "software_development"),
             ("business_conversion", "分析门店销售转化率下降的原因，改进经营策略", "business_diagnosis")]
    for identifier, purpose, required in cases:
        context = ScenarioDispatchContext(tenant_id="evaluation-only", platform="generic",
            origin_group_key="synthetic-runtime", requester_id="synthetic-owner",
            requester_name="合成测试员", requester_type="human", requester_permissions=(),
            message_id=identifier, text=purpose, group_members=())
        before = len(interpreter.observations)
        row = {"id": identifier, "purpose": purpose, "expectedRequiredCapability": required,
               "passed": False}
        try:
            result = await resolver.recommend(context, "群用途：" + purpose + "。请推荐两个Agent。", 2,
                target_count=2, force_mock=False)
            row["requiredCapabilities"] = [c.id for c in result.brief.required_capabilities] if result else []
            row["teams"] = [[a.agent_id for a in team.agents] for team in result.recommendations] if result else []
            row["passed"] = required in row["requiredCapabilities"] and bool(row["teams"])
        except Exception as error:
            row["failure"] = error.public_detail() if hasattr(error, "public_detail") else {"exceptionType": type(error).__name__}
        row["modelCalls"] = interpreter.observations[before:]
        rows.append(row)
    return {"schemaVersion": "participant-runtime-recommendation-diagnostic/1", "model": model,
            "businessRoot": str(Path.cwd()), "realImExercised": False, "productionReadinessEvidence": False,
            "cases": rows, "passed": all(row["passed"] for row in rows),
            "limitations": ["Two exposed synthetic examples, one call each; not a stability or acceptance estimate."]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True)
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("refusing to overwrite an existing report")
    sys.path.insert(0, str(Path.cwd()))
    from dotenv import load_dotenv
    load_dotenv(args.env_file, override=False)
    os.environ["GM_AGENT_MOCK_LLM"] = "false"
    os.environ["GM_GROUP_FORMATION_LLM_PROTOCOL"] = "v1"
    paths = [Path("gmagent/group_formation") / name for name in ("llm_interpreter.py", "participant_agents.py")]
    paths.append(Path("agent_directory/agents.json"))
    hashes = lambda: {str(path): hashlib.sha256(path.read_bytes()).hexdigest() for path in paths}
    before = hashes()
    report = asyncio.run(evaluate(args.model))
    report.update(sourceHashes=before, sourceUnchanged=before == hashes())
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
    print(json.dumps(report, ensure_ascii=False))
    return 0 if report["passed"] and report["sourceUnchanged"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
