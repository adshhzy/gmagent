"""Read-only-to-live-service naming probe; writes only isolated synthetic state.

Runs the actual standalone core entry, not an idealized/gold-reset parser.
No confirmations, invitations, generic intent, or production roster are used.
"""
from __future__ import annotations

import asyncio
import argparse
import json
import os
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from dotenv import load_dotenv

load_dotenv(ROOT / ".env", override=False)
os.environ.update({
    "GM_PARTICIPANT_FORMATION_ENABLED": "true",
    "GM_GROUP_PROVISIONING_MODE": "mock",
    "GM_AGENT_ENVIRONMENT": "development",
    "GM_AGENT_DATABASE_URL": "",
    "GM_AGENT_MOCK_LLM": "false",
    "GM_AGENT_FALLBACK_TO_MOCK": "false",
    "GM_GROUP_FORMATION_LLM_ENABLED": "true",
    "GM_PARTICIPANT_OPERATION_MAX_OUTPUT_TOKENS": "256",
    "GM_PARTICIPANT_CONTINUATION_TIMEOUT_SECONDS": "3",
    "GM_AGENT_DIRECTORY_PATH": str(ROOT / "agent_directory" / "agents.json"),
    "GM_AGENT_DECISION_LOG": "",
    "GM_AGENT_LLM_IO_LOG": "",
    "GM_AGENT_LLM_IO_MODE": "off",
    "GM_TASK_GRAPH_S3_BUCKET": "",
    "GM_AGENT_ORCHESTRATION_ENABLED": "false",
    "GM_CONTEXT_ENGINE_URL": "",
    "GM_SCENARIO_API_BASE": "http://127.0.0.1:1",
    "GM_TASK_DISPATCHER_API_BASE": "http://127.0.0.1:1",
})

from gmagent.core_service import ContextProvider, GMAgentCoreService
from gmagent.integration_schema import IMMessageEvent
from gmagent.model_catalog import DEFAULT_GM_MODEL

PURPOSE = "讨论产品发布会规划"
BASE = "建一个群用来" + PURPOSE
LONG_NAME = "产品发布会筹备与跨部门协调工作组" * 3

def turn(text, **expect):
    return {"text": text, "expect": expect}

CASES = [
    {"id": "initial_spoken_purpose", "category": "suggestion_quality", "turns": [
        turn("我要建一个群讨论一下产品发布会规划的事情", nameContains="发布", purposeContains="产品发布会规划")
    ]},
    {"id": "initial_purpose_connector", "category": "existing_control", "turns": [
        turn(BASE, nameContains="发布", purpose=PURPOSE)
    ]},
    {"id": "initial_called_name", "category": "explicit_name", "turns": [
        turn("帮我建一个叫发布会筹备的群", name="发布会筹备")
    ]},
    {"id": "rename_member_purpose_independence", "category": "existing_control", "turns": [
        turn(BASE, purpose=PURPOSE),
        turn("群名改为发布会筹备组", name="发布会筹备组", purpose=PURPOSE),
        turn("拉上测试乙", name="发布会筹备组", purpose=PURPOSE, humanIds=["fixture-owner", "fixture-guest"]),
        turn("用途改为讨论新品预算", name="发布会筹备组", purpose="讨论新品预算"),
        turn("先别改群名", name="发布会筹备组", purpose="讨论新品预算"),
    ]},
    {"id": "quoted_rename", "category": "explicit_name", "turns": [
        turn(BASE, purpose=PURPOSE),
        turn("群名改成“发布会筹备组”", name="发布会筹备组", purpose=PURPOSE),
    ]},
    {"id": "polite_rename", "category": "explicit_name", "turns": [
        turn(BASE, purpose=PURPOSE),
        turn("群名改成发布会筹备组吧", name="发布会筹备组", purpose=PURPOSE),
    ]},
    {"id": "ascii_comma_fields", "category": "field_boundaries", "turns": [
        turn(BASE, purpose=PURPOSE),
        turn("群名改为发布评审,用途改成协调新品发布", name="发布评审", purpose="协调新品发布"),
    ]},
    {"id": "newline_fields", "category": "field_boundaries", "turns": [
        turn(BASE, purpose=PURPOSE),
        turn("群名改为发布评审\n用途改成协调新品发布", name="发布评审", purpose="协调新品发布"),
    ]},
    {"id": "explicit_default_name", "category": "field_provenance", "turns": [
        turn(BASE, purpose=PURPOSE),
        turn("群名叫新建协作群", name="新建协作群", purpose=PURPOSE),
        turn("用途改成协调新品发布", name="新建协作群", purpose="协调新品发布"),
    ]},
    {"id": "request_suggest_name", "category": "suggestion_quality", "turns": [
        turn(BASE, purpose=PURPOSE),
        turn("群名叫新建协作群", name="新建协作群", purpose=PURPOSE),
        turn("这个群名太普通了，帮我起一个贴合发布会主题的名字", nameContains="发布", purpose=PURPOSE),
    ]},
    {"id": "long_name_not_silent_truncate", "category": "validation", "turns": [
        turn(BASE, purpose=PURPOSE),
        turn("群名改为" + LONG_NAME, allowedNames=["产品发布会规划群", LONG_NAME], purpose=PURPOSE),
    ]},
    {"id": "member_action_inside_name", "category": "quoted_data_is_not_operation", "turns": [
        turn(BASE, purpose=PURPOSE),
        turn("拉上测试乙", purpose=PURPOSE, humanIds=["fixture-owner", "fixture-guest"]),
        turn("群名叫移除测试乙", name="移除测试乙", purpose=PURPOSE, humanIds=["fixture-owner", "fixture-guest"]),
    ]},
]

async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default="reports/20260912_group_name_fixed_live.json")
    args = parser.parse_args()
    results = []
    with tempfile.TemporaryDirectory(prefix="gm-name-probe-") as isolated:
        path = Path(isolated)
        os.environ["GM_TASK_GRAPH_DIR"] = str(path / "graphs")
        core = GMAgentCoreService(db_path=path / "state.sqlite3", context_provider=ContextProvider())
        service = core.participant_formation_service
        for case in CASES:
            previous_id = None
            for index, item in enumerate(case["turns"], 1):
                event = IMMessageEvent.model_validate({
                    "eventId": f"{case['id']}-{index}", "tenantId": "synthetic-naming-audit",
                    "platform": "gm-chat-simulator", "conversation": {"id": case["id"]},
                    "messageId": f"{case['id']}-{index}",
                    "sender": {"id": "fixture-owner", "displayName": "测试甲", "actorType": "human"},
                    "members": [
                        {"id": "fixture-owner", "displayName": "测试甲", "actorType": "human"},
                        {"id": "fixture-guest", "displayName": "测试乙", "actorType": "human"},
                    ],
                    "content": {"text": item["text"]},
                    "timestamp": datetime.now(timezone.utc).isoformat(), "forceMock": False,
                })
                started = time.monotonic()
                metrics_before = dict(service.continuation_metrics)
                # No generic LLM path or actual group creation is permitted here.
                with patch("gmagent.core_service.GMAgentCoreService.ingest_im_event", side_effect=AssertionError("generic intent invoked")):
                    result = await core.ingest_group_formation_event(event, fallback_to_core=False)
                runtime = core.get_runtime(result["group"]["groupKey"])
                context = core._scenario_dispatch_context(runtime, event)
                draft = service.repository.load(context)
                card = (result.get("analysis") or {}).get("groupDraft") or {}
                actual = {"name": draft.display_name, "purpose": draft.purpose,
                    "humanIds": sorted(p.directory_id for p in draft.participants if p.kind == "human")}
                failures = []
                for key, value in item["expect"].items():
                    if key.endswith("Contains"):
                        passed = value in actual[key[:-8]]
                    elif key == "allowedNames":
                        passed = actual["name"] in value
                    elif key == "humanIds":
                        passed = actual[key] == sorted(value)
                    else:
                        passed = actual[key] == value
                    if not passed:
                        failures.append(key)
                if previous_id and draft.id != previous_id:
                    failures.append("draft_identity")
                if draft.status == "created":
                    failures.append("unexpected_creation")
                if card and card.get("displayName") != draft.display_name:
                    failures.append("response_storage_name_mismatch")
                outbox = core.store.list_outbox(group_key=runtime.group_key)
                cards = [e["payload"]["groupDraft"] for e in outbox if e["payload"].get("groupDraft")]
                latest_card = max(cards, key=lambda c: c.get("revision", 0), default={})
                if latest_card and latest_card.get("displayName") != draft.display_name:
                    failures.append("outbox_storage_name_mismatch")
                row = {"case": case["id"], "category": case["category"], "turn": index, **item,
                    "actual": actual, "handled": result["handled"], "persistedParserMode": draft.parser_mode,
                    "revision": draft.revision, "persistedRoutingTrace": draft.routing_trace,
                    "llmCallsThisTurn": service.continuation_metrics["llmCalls"] - metrics_before["llmCalls"],
                    "llmInputTokensThisTurn": service.continuation_metrics["inputTokens"] - metrics_before["inputTokens"],
                    "llmOutputTokensThisTurn": service.continuation_metrics["outputTokens"] - metrics_before["outputTokens"],
                    "reply": (result.get("analysis") or {}).get("content"),
                    "elapsedMs": round((time.monotonic() - started) * 1000),
                    "passed": not failures, "failedChecks": failures}
                results.append(row)
                print(json.dumps({k: row[k] for k in ("case", "turn", "llmCallsThisTurn", "actual", "passed", "failedChecks")}, ensure_ascii=False), flush=True)
                previous_id = draft.id
        report = {"schemaVersion": "naming-diagnostic/1", "syntheticOnly": True,
            "entry": "GMAgentCoreService.ingest_group_formation_event", "realLLMEnabled": True,
            "model": os.getenv("GM_GROUP_FORMATION_LLM_MODEL", DEFAULT_GM_MODEL),
            "timeoutSeconds": 3, "maxOutputTokens": 256,
            "productionInvitations": False, "genericIntentFallback": False,
            "scenarioCount": len(CASES), "turnCount": len(results),
            "passedTurns": sum(r["passed"] for r in results),
            "failedScenarios": sorted(set(r["case"] for r in results if not r["passed"])),
            "metrics": service.continuation_metrics, "turns": results}
        target = ROOT / args.output
        target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({k: v for k, v in report.items() if k not in {"turns", "metrics"}}, ensure_ascii=False), flush=True)
        print(json.dumps(report["metrics"], ensure_ascii=False), flush=True)

if __name__ == "__main__":
    asyncio.run(main())
