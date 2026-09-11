"""Exercise the isolated local Mock demo via durable async IM events.

Creates a fresh synthetic group; never replays or resets a user's conversation.
"""
import argparse
import json
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import Request, urlopen


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True)
    parser.add_argument("--mixed", action="store_true", help="Exercise phase-2 role lookup and mixed Agent selection")
    parser.add_argument("--live-llm", action="store_true", help="Allow the demo's configured model; IM creation remains mock")
    args = parser.parse_args()
    base = "http://127.0.0.1:3031"
    def http(path, payload=None):
        data = json.dumps(payload, ensure_ascii=False).encode() if payload is not None else None
        request = Request(base + path, data=data, headers={"Content-Type":"application/json"})
        with urlopen(request, timeout=10) as response:
            return response.status, json.load(response)
    _, health = http("/healthz")
    assert health["runtimePolicy"]["environment"] == "development"
    identity = "participant-smoke-" + uuid.uuid4().hex[:10]
    members = [{"id":"demo-liang", "displayName":"梁清-新品负责人", "actorType":"human"},
        {"id":"demo-han", "displayName":"韩舟-供应链", "actorType":"human"},
        {"id":"demo-he", "displayName":"何嘉-财务", "actorType":"human"},
        {"id":"demo-du", "displayName":"杜妍-品控", "actorType":"human"}]
    cases = [
        ("帮我建一个销售复盘群，基于我提供的销售数据做分析，并撰写复盘报告。", "needs_input"),
        ("拉韩舟、何嘉进群", "ready"),
        ("加入杜妍", "ready"),
        ("人数上限改为2人", "needs_input"),
        ("去掉何嘉、杜妍", "ready"),
        ("今天天气如何", None),
        ("回到建群流程", "ready"),
        ("确认建群", "created"),
        ("确认建群", "created"),
    ]
    if args.mixed:
        cases = [
            ("拉财务负责人建一个销售复盘群，加入数据分析Agent", "needs_input"),
            ("选择第1个Agent方案", "ready"),
            ("Agent上限改为1", "needs_input"),
            ("选择第1个Agent方案", "ready"),
            ("不要Agent", "ready"),
            ("再加入数据分析Agent", "needs_input"),
            ("选择第1个Agent方案", "ready"),
            ("确认建群", "created"),
            ("确认建群", "created"),
        ]
    report = {"mode":"local_mock", "conversationId":identity, "cases":[]}
    final = None
    draft_id = None
    for index, (text, expected) in enumerate(cases):
        payload = {"eventId":f"{identity}-e{index}", "messageId":f"{identity}-m{index}",
            "tenantId":"participant-demo", "platform":"gm-chat-simulator",
            "conversation":{"id":identity, "displayName":"真人建群端到端验证（Mock）"},
            "sender":members[0], "members":members, "content":{"text":text},
            "timestamp":datetime.now(timezone.utc).isoformat(), "forceMock":not args.live_llm}
        started = time.perf_counter()
        code, receipt = http("/api/v1/special-scenarios/group-formation/events", payload)
        accepted_ms = round((time.perf_counter()-started)*1000)
        assert code == 202, receipt
        deadline = time.monotonic() + 30
        while receipt["status"] in {"queued", "processing"} and time.monotonic() < deadline:
            time.sleep(.1)
            _, receipt = http("/api/v1/im/events/" + receipt["receiptId"])
        assert receipt["status"] == "completed", receipt
        result = receipt["result"]
        draft = result.get("analysis", {}).get("groupDraft")
        if expected is None:
            assert not result["handled"] and not draft
        else:
            assert draft["status"] == expected, draft
            if not args.mixed:
                assert all(p["kind"] == "human" for p in draft["participants"])
            else:
                assert "demo-he" in {p["directoryId"] for p in draft["participants"]}
            if draft_id is None:
                draft_id = draft["id"]
            assert draft["id"] == draft_id, "Follow-up must preserve the original draft"
            final = draft
        row = {"text":text, "status":draft["status"] if draft else "not_handled",
            "acceptanceMs":accepted_ms, "completionMs":round((time.perf_counter()-started)*1000),
            "receiptId":receipt["receiptId"], "revision":draft["revision"] if draft else None}
        if draft:
            row["humanCount"] = sum(p["kind"] == "human" for p in draft["participants"])
            row["agentCount"] = sum(p["kind"] == "agent" for p in draft["participants"])
            row["proposalCount"] = len((draft.get("agentRecommendation") or {}).get("recommendations", []))
            row["agentTrace"] = ((draft.get("agentRecommendation") or {}).get("brief") or {}).get("interpretationTrace")
        report["cases"].append(row)
        report["sourceGroupKey"] = result["group"]["groupKey"]
        print(json.dumps(row, ensure_ascii=False), flush=True)
    assert final["executionMode"] == "mock"
    assert sum(p["kind"] == "human" for p in final["participants"]) == 2
    assert sum(p["kind"] == "agent" for p in final["participants"]) == (1 if args.mixed else 0)
    report["draft"] = final
    report["passed"] = len(cases)
    Path(args.output).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"sourceGroupKey":report["sourceGroupKey"], "createdGroupKey":final["groupKey"]}))


if __name__ == "__main__":
    main()
