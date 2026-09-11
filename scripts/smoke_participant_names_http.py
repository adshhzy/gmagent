"""Verify the loaded 3034 module's card, editor, and Mock-created group name."""
import json
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import smoke_participant_operations as smoke


def main():
    smoke.BASE = "http://127.0.0.1:3034"
    health, _ = smoke._http("/healthz")
    assert health["runtimePolicy"]["environment"] == "development"
    assert health["runtimePolicy"]["mockExecutionAllowed"]
    nonce = uuid.uuid4().hex[:12]
    people = [{"id": "name-owner", "displayName": "测试甲", "actorType": "human"},
              {"id": "name-guest", "displayName": "测试乙", "actorType": "human"},
              {"id": "name-third", "displayName": "测试丙", "actorType": "human"}]
    report = {"passed": False, "cases": [], "providerMode": "live-enabled",
              "productionReadinessEvidence": False, "syntheticOnly": True}

    def send(index, text):
        event = {"tenantId": "participant-demo", "platform": "gm-chat-simulator",
            "eventId": f"name-{nonce}-{index}", "messageId": f"name-{nonce}-{index}",
            "conversation": {"id": f"name-contract-{nonce}", "name": "群名修复验收（合成人员）"},
            "sender": people[0], "members": people, "content": {"text": text},
            "timestamp": datetime.now(timezone.utc).isoformat(), "forceMock": False}
        draft, row = smoke._send(event, report)
        row.update({"displayName": draft["displayName"], "nameSource": draft.get("nameSource"), "purpose": draft["purpose"]})
        return draft, row

    try:
        draft, row = send(1, "建一个群讨论产品发布会规划，拉上测试乙")
        assert draft["displayName"] == "产品发布会规划群" and draft["nameSource"] == "suggested"
        assert len(draft["participants"]) == 2
        row["passed"] = True
        draft, row = send(2, "群名改为Agent创新营")
        assert draft["displayName"] == "Agent创新营" and draft["agentPolicy"] == "not_requested"
        assert not draft["agentRecommendation"]
        row["passed"] = True
        draft, row = send(3, "群名叫移除测试乙")
        assert draft["displayName"] == "移除测试乙" and len(draft["participants"]) == 2
        row["passed"] = True
        draft, row = send(4, "群名改为发布评审,用途改成协调新品发布")
        assert draft["displayName"] == "发布评审" and draft["purpose"] == "协调新品发布"
        row["passed"] = True
        params = urlencode({"groupKey": report["sourceGroupKey"], "requesterId": people[0]["id"]})
        response, code = smoke._http(f'/api/v1/special-scenarios/group-formation/drafts/{draft["id"]}/actions?{params}',
            {"action": "update_members", "draftId": draft["id"], "expectedRevision": draft["revision"],
             "operationId": f"name-{nonce}-add", "add": [{"kind": "human", "id": "name-third"}]})
        edited = response["analysis"]["groupDraft"]
        assert code == 200 and len(edited["participants"]) == 3
        assert edited["displayName"] == "发布评审" and edited["nameSource"] == "explicit"
        assert edited["purpose"] == "协调新品发布"
        report["cases"].append({"action": "member_editor_add", "passed": True, "displayName": edited["displayName"]})
        final, row = send(5, "确认建群")
        assert final["status"] == "created" and final["executionMode"] == "mock"
        assert final["displayName"] == "发布评审" and len(final["participants"]) == 3
        groups, _ = smoke._http("/api/v1/groups")
        created = next(g for g in groups["groups"] if g["groupKey"] == final["groupKey"])
        assert created["displayName"] == final["displayName"]
        row["passed"] = True
        report["createdGroupKey"] = final["groupKey"]
        report["passed"] = True
    except Exception as exc:
        report["error"] = f"{type(exc).__name__}: {exc}"
    path = Path(__file__).resolve().parents[1] / "reports" / "20260912_group_name_http_loaded.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "cases"}, ensure_ascii=False))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
