"""Real-LLM local HTTP regression for the first Agent addition; no creation."""
import argparse
import json
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import smoke_participant_operations as smoke


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    smoke.BASE = "http://127.0.0.1:3034"
    health, _ = smoke._http("/healthz")
    assert health["runtimePolicy"]["environment"] == "development" and health["runtimePolicy"]["mockExecutionAllowed"]
    token = uuid.uuid4().hex[:12]
    report = {"passed": False, "cases": [], "providerMode": "live", "productionReadinessEvidence": False}
    members = [{"id": "zero-owner", "displayName": "交付负责人", "actorType": "human"},
               {"id": "zero-zhao", "displayName": "测试-赵", "actorType": "human"},
               {"id": "zero-chen", "displayName": "财务-陈", "actorType": "human"}]

    def event(index, text):
        return {"tenantId": "participant-demo", "platform": "gm-chat-simulator",
                "eventId": f"zero-{token}-e{index}", "messageId": f"zero-{token}-m{index}",
                "conversation": {"id": f"zero-agent-{token}", "name": "首次加入Agent回归（合成人员）"},
                "sender": members[0], "members": members, "content": {"text": text},
                "timestamp": datetime.now(timezone.utc).isoformat(), "forceMock": False}
    try:
        first, row = smoke._send(event(1, "建一个PPT交流群，拉上赵和陈"), report)
        assert first["agentPolicy"] == "not_requested" and not first["unresolved"]
        assert {p["directoryId"] for p in first["participants"]} == {p["id"] for p in members}
        row["passed"] = True
        addition = event(2, "加入两个Agent")
        second, row = smoke._send(addition, report)
        assert second["id"] == first["id"] and second["targetAgents"] == 2
        assert second["agentPolicy"] == "requested" and second["parserMode"] == "llm_ops"
        assert second["participants"] == first["participants"]
        assert second["purpose"] == first["purpose"] and second["displayName"] == first["displayName"]
        assert not second["pendingRequirements"] and not second["selectedAgentIds"]
        recommendations = second["agentRecommendation"]["recommendations"]
        assert recommendations and all(len(p["agents"]) == 2 for p in recommendations)
        assert row["recommendationProvenance"]["interpretationExecutionMode"] == "live"
        row["passed"] = True
        third, row = smoke._send(addition, report, replay=True)
        assert third == second, "Transport replay changed the draft"
        row["passed"] = True
        report["passed"] = True
    except Exception as exc:
        report["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: report.get(k) for k in ("passed", "sourceGroupKey", "error")}, ensure_ascii=False), flush=True)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
