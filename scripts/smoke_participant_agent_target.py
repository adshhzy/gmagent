"""Live-LLM synthetic Agent removal/confirmation regression on local 3034.

Creates only a development Mock group with synthetic human identities.
"""
import argparse
import json
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import smoke_participant_operations as smoke


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    smoke.BASE = "http://127.0.0.1:3034"
    health, _ = smoke._http("/healthz")
    assert health["runtimePolicy"]["environment"] == "development"
    assert health["runtimePolicy"]["mockExecutionAllowed"]
    token = uuid.uuid4().hex[:12]
    report = {"passed": False, "cases": [], "providerMode": "live",
              "productionReadinessEvidence": False, "syntheticOnly": True}
    members = [{"id": "target-owner", "displayName": "发布负责人", "actorType": "human"},
               {"id": "target-cheng", "displayName": "程雨", "actorType": "human"}]

    def event(index, text):
        return {"tenantId": "participant-demo", "platform": "gm-chat-simulator",
                "eventId": f"target-{token}-e{index}", "messageId": f"target-{token}-m{index}",
                "conversation": {"id": f"target-policy-{token}", "name": "Agent数量回归（合成人员）"},
                "sender": members[0], "members": members, "content": {"text": text},
                "timestamp": datetime.now(timezone.utc).isoformat(), "forceMock": False}

    try:
        first, row = smoke._send(event(1, "建一个群讨论产品发布会规划，拉上程雨"), report)
        assert not first["unresolved"] and len(first["participants"]) == 2
        row["passed"] = True
        second, row = smoke._send(event(2, "加两个Agent"), report)
        assert second["targetAgents"] == 2 and second["agentTargetPolicy"] == "ordinary"
        assert row["recommendationProvenance"]["interpretationExecutionMode"] == "live"
        proposals = second["agentRecommendation"]["recommendations"]
        assert proposals, "No valid Agent recommendation"
        choice = min(3, len(proposals))
        report["selectedProposalNumber"] = choice
        row["passed"] = True
        third, row = smoke._send(event(3, f"选第{choice}个方案"), report)
        assert len(third["selectedAgentIds"]) == 2 and third["status"] == "ready"
        row["passed"] = True
        params = urlencode({"groupKey": report["sourceGroupKey"], "requesterId": members[0]["id"]})
        path = f'/api/v1/special-scenarios/group-formation/drafts/{third["id"]}/actions?{params}'
        before = smoke._metrics()
        body, code = smoke._http(path, {"action": "update_members", "draftId": third["id"],
            "expectedRevision": third["revision"], "operationId": f"target-{token}-remove",
            "remove": [{"kind": "agent", "id": third["selectedAgentIds"][1]}]})
        fourth = body["analysis"]["groupDraft"]
        delta = smoke._metrics().get("llmCalls", 0) - before.get("llmCalls", 0)
        row = {"action": "remove_agent", "passed": False, "httpStatus": code,
               "targetAgents": fourth["targetAgents"], "status": fourth["status"],
               "selectedAgentIds": fourth["selectedAgentIds"], "llmCallsDelta": delta}
        report["cases"].append(row)
        assert code == 200 and fourth["targetAgents"] == 1 and fourth["status"] == "ready"
        assert fourth["maxAgents"] == third["maxAgents"] and delta == 0
        assert len(fourth["selectedAgentIds"]) == 1 and fourth["agentTargetHistory"][-1]["from"] == 2
        row["passed"] = True
        last, row = smoke._send(event(5, "建群"), report)
        assert last["status"] == "created" and last["executionMode"] == "mock"
        assert last["selectedAgentIds"] == fourth["selectedAgentIds"]
        assert len(last["participants"]) == 3 and last["targetAgents"] == 1
        assert row["metricsDelta"]["llmCalls"] == 0
        row["passed"] = True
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
