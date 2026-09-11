"""Isolated async continuation smoke; local Mock IM only, optionally real LLM."""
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
    parser.add_argument("--live-llm", action="store_true")
    parser.add_argument("--mixed", action="store_true")
    args = parser.parse_args()
    base = "http://127.0.0.1:3031"

    def http(path, payload=None):
        request = Request(base + path, data=json.dumps(payload, ensure_ascii=False).encode() if payload else None,
                          headers={"Content-Type": "application/json"})
        with urlopen(request, timeout=15) as response:
            return json.load(response)

    health = http("/healthz")
    assert health["runtimePolicy"]["environment"] == "development"
    identity = "continuation-smoke-" + uuid.uuid4().hex[:10]
    members = [{"id": "demo-liang", "displayName": "梁清-新品负责人", "actorType": "human"},
               {"id": "demo-han", "displayName": "韩舟-供应链", "actorType": "human"},
               {"id": "demo-he", "displayName": "何嘉-财务", "actorType": "human"}]
    report = {"conversationId": identity, "liveLlm": args.live_llm, "cases": []}
    previous = None
    cases = [("帮忙建一个群", "needs_input"), ("1) 群用途是数据分析复盘", "needs_input"),
             ("午饭就吃面条吧", None), ("我们主要聊本月数据复盘", "needs_input"),
             ("韩舟、何嘉", "ready"), ("暂停建群", "ready"), ("下午会议三点开始", None),
             ("继续建群", "ready"), ("去掉何嘉", "ready"), ("确认建群", "created")]
    if args.mixed:
        cases[-1:-1] = [("加入数据分析Agent，Agent上限改为1", "needs_input"),
                        ("选择DataAgent方案", "ready")]
    try:
        for index, (text, status) in enumerate(cases):
            metrics_before = http("/api/v1/special-scenarios/gateway").get("participantContinuation", {})
            event = {"eventId": f"{identity}-e{index}", "messageId": f"{identity}-m{index}",
                     "tenantId": "participant-demo", "platform": "gm-chat-simulator",
                     "conversation": {"id": identity, "displayName": "多轮建群续聊验证（Mock）"},
                     "sender": members[0], "members": members, "content": {"text": text},
                     "timestamp": datetime.now(timezone.utc).isoformat(), "forceMock": not args.live_llm}
            started = time.perf_counter()
            receipt = http("/api/v1/special-scenarios/group-formation/events", event)
            accepted_ms = round((time.perf_counter() - started) * 1000)
            deadline = time.monotonic() + 35
            while receipt["status"] in {"queued", "processing"} and time.monotonic() < deadline:
                time.sleep(.1)
                receipt = http("/api/v1/im/events/" + receipt["receiptId"])
            assert receipt["status"] == "completed", receipt
            result = receipt["result"]
            draft = result.get("analysis", {}).get("groupDraft")
            after = http("/api/v1/special-scenarios/gateway").get("participantContinuation", {})
            row = {"text": text, "acceptanceMs": accepted_ms,
                   "completionMs": round((time.perf_counter() - started) * 1000),
                   "handled": result.get("handled"), "status": draft.get("status") if draft else None,
                   "parserMode": draft.get("parserMode") if draft else None,
                   "llmCalls": after.get("llmCalls", 0) - metrics_before.get("llmCalls", 0),
                   "llmMs": after.get("llmMs", 0) - metrics_before.get("llmMs", 0),
                   "timeouts": after.get("timeouts", 0) - metrics_before.get("timeouts", 0)}
            row["errors"] = after.get("errors", 0) - metrics_before.get("errors", 0)
            report["cases"].append(row)
            report["sourceGroupKey"] = result["group"]["groupKey"]
            print(json.dumps(row, ensure_ascii=False), flush=True)
            if not args.live_llm and index == 3:
                # Force-mock has no semantic interpreter; don't label it live comprehension.
                assert not draft
                continue
            if status is None:
                assert not draft and not result.get("handled")
            else:
                assert draft and draft["status"] == status, row
                if previous:
                    assert draft["id"] == previous["id"]
                previous = draft
            if index == 3 and args.live_llm:
                assert draft["purpose"] == "本月数据复盘" and row["llmCalls"] == 1
            if index == 6:
                assert row["llmCalls"] == 0
        assert previous["executionMode"] == "mock"
        if args.mixed:
            assert sum(p["kind"] == "agent" for p in previous["participants"]) == 1
        report["createdGroupKey"] = previous["groupKey"]
        report["passed"] = len(cases)
    finally:
        Path(args.output).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
