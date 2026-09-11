"""Read-only persistence checks plus synthetic HTTP events; waits for real expiry.

Does not reset user groups, change server time/configuration or confirm creation.
"""
import argparse
import json
import sqlite3
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import smoke_participant_operations as smoke


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--sqlite-db", type=Path, required=True)
    args = parser.parse_args()
    smoke.BASE = "http://127.0.0.1:3034"
    health, _ = smoke._http("/healthz")
    assert health["runtimePolicy"]["environment"] == "development"
    assert health["runtimePolicy"]["mockExecutionAllowed"]
    db_uri = args.sqlite_db.resolve(strict=True).as_uri() + "?mode=ro"
    token = uuid.uuid4().hex[:12]
    report = {"passed": False, "cases": [], "clockMode": "real_elapsed_time",
              "forceMock": False, "productionReadinessEvidence": False}

    def persisted(draft):
        with sqlite3.connect(db_uri, uri=True) as conn:
            row = conn.execute("SELECT payload_json FROM participant_draft_sessions WHERE draft_id=?", (draft["id"],)).fetchone()
        assert row, "Wrong database: test draft not found"
        return json.loads(row[0])

    def send(index, text, group, members):
        event = {"tenantId": "participant-demo", "platform": "gm-chat-simulator",
                 "eventId": f"switch-{token}-e{index}", "messageId": f"switch-{token}-m{index}",
                 "conversation": {"id": f"roster-switch-{token}-{group}", "name": f"切群名录回归-{group}（合成人员）"},
                 "sender": {"id": "switch-owner", "displayName": "演示发起人", "actorType": "human"},
                 "members": [{"id": "switch-owner", "displayName": "演示发起人", "actorType": "human"}, *members],
                 "content": {"text": text}, "timestamp": datetime.now(timezone.utc).isoformat(), "forceMock": False}
        return smoke._send(event, report)

    try:
        a, row = send(1, "拉上黄挺建一个产品发布群", "A", [
            {"id": "a-huang", "displayName": "黄挺-研发", "actorType": "human"},
            {"id": "a-cha", "displayName": "查勇-产品", "actorType": "human"}])
        assert not a["unresolved"]
        before_a = persisted(a)
        row["passed"] = True
        members_b = [{"id": "b-han", "displayName": "仓配-韩川", "actorType": "human"},
                     {"id": "b-jiang", "displayName": "物流-江沐", "actorType": "human"}]
        b, row = send(2, "我要做用户体验方向的Slack产品洞察报告PPT，建一个群，拉上韩川和江沐", "B", members_b)
        assert a["originGroupKey"] != b["originGroupKey"] and a["id"] != b["id"]
        assert not b["unresolved"]
        assert {p["directoryId"] for p in b["participants"]} == {"switch-owner", "b-han", "b-jiang"}
        assert persisted(b)["participants"] == b["participants"]
        row["passed"] = True
        print(json.dumps({"phase": "group_switch_passed", "groupKey": b["originGroupKey"]}, ensure_ascii=False), flush=True)
        window = b.get("continuationWindowSeconds", 180)
        assert 0 < window <= 180, "Unexpected demo window; refusing a longer wait"
        deadline = b["lastRelatedAt"] + window + 5
        while time.time() < deadline:
            time.sleep(min(5, max(0, deadline - time.time())))
        c, row = send(3, "拉上黄挺和查勇", "B", members_b)
        assert c["id"] == b["id"] and c["originGroupKey"] == b["originGroupKey"]
        assert c["purpose"] == b["purpose"] and c["displayName"] == b["displayName"]
        assert {u["reference"] for u in c["unresolved"]} == {"黄挺", "查勇"}
        assert {p["directoryId"] for p in c["participants"]} == {"switch-owner", "b-han", "b-jiang"}
        assert persisted(c)["references"] == c["references"]
        assert persisted(a) == before_a
        assert c["status"] != "created"
        row["passed"] = True
        report.update(passed=True, elapsedGapSeconds=round(c["lastRelatedAt"] - b["lastRelatedAt"], 2),
                      sourceGroupKey=b["originGroupKey"], persistenceVerified=True, oldGroupUnchanged=True)
    except Exception as exc:
        report["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: report.get(k) for k in ("passed", "sourceGroupKey", "elapsedGapSeconds", "error")}, ensure_ascii=False), flush=True)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
