"""Isolated local mock-IM regression with optional real LLM recommendation.

Never resets a user conversation. Each run creates its own synthetic source.
"""
from __future__ import annotations

import argparse
import json
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import smoke_participant_operations as smoke


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:3034")
    parser.add_argument("--live-llm", action="store_true")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    endpoint = urlparse(args.base)
    if endpoint.scheme != "http" or endpoint.hostname not in {"127.0.0.1", "localhost"}:
        parser.error("This smoke is restricted to local demo services")
    smoke.BASE = args.base.rstrip("/")
    health, _ = smoke._http("/healthz")
    policy = health.get("runtimePolicy", {})
    smoke._check(policy.get("environment") == "development" and policy.get("mockExecutionAllowed"),
                 "A development mock-IM service is required")
    token = uuid.uuid4().hex[:12]
    report = {"schemaVersion": "participant-unified-entry-smoke/1", "cases": [],
              "providerMode": "live" if args.live_llm else "mock", "base": smoke.BASE,
              "productionReadinessEvidence": False, "passed": False}
    texts = ["帮我建个Agent协作群", "拉上黄挺", "选择第1个Agent方案"]
    previous = None
    try:
        for index, text in enumerate(texts, 1):
            event = {
                "eventId": f"unified-{token}-e{index}", "messageId": f"unified-{token}-m{index}",
                "tenantId": "participant-demo", "platform": "gm-chat-simulator",
                "conversation": {"id": f"unified-entry-{token}", "name": "统一建群入口回归（合成人员）"},
                "sender": {"id": "unified-owner", "displayName": "演示发起人", "actorType": "human"},
                "members": [{"id": "unified-owner", "displayName": "演示发起人", "actorType": "human"},
                            {"id": "unified-huang", "displayName": "黄挺", "actorType": "human"}],
                "content": {"text": text}, "timestamp": datetime.now(timezone.utc).isoformat(),
                "forceMock": not args.live_llm,
            }
            draft, row = smoke._send(event, report)
            smoke._check(draft["agentPolicy"] == "requested", "Agent request was lost")
            if previous:
                smoke._check(draft["id"] == previous["id"], "Continuation changed draft")
                for field in ("purpose", "displayName", "agentRecommendation"):
                    smoke._check(draft[field] == previous[field], f"Continuation changed {field}")
            if index == 1:
                smoke._check(bool((draft.get("agentRecommendation") or {}).get("recommendations")),
                             "No Agent proposals were generated")
                smoke._check(not draft["selectedAgentIds"], "Recommendations were selected without permission")
            if index >= 2:
                smoke._check({"unified-owner", "unified-huang"}.issubset(
                    {p["directoryId"] for p in draft["participants"] if p["kind"] == "human"}),
                    "Follow-up did not add the named human")
            if index == 3:
                smoke._check(bool(draft["selectedAgentIds"]), "Proposal selection was not applied")
            smoke._check(draft["status"] != "created", "Selection must not implicitly create a group")
            row["passed"] = True
            previous = draft
            print(json.dumps({"turn": index, "text": text, "passed": True,
                              "draftId": draft["id"], "completionMs": row["completionMs"]}, ensure_ascii=False), flush=True)
        report["passed"] = True
    except Exception as exc:
        report["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: report.get(k) for k in ("passed", "sourceGroupKey", "error")}, ensure_ascii=False))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
