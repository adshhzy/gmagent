"""Async operation-protocol smoke on localhost:3031; real IM is never used.

Without --live-llm only the mock receipt/capability check runs. The semantic
conversation is explicitly not run: forceMock is not a language-understanding
evaluation. --sqlite-db adds actor-scoped, mode=ro persistence checks.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import sqlite3
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import Request, urlopen


BASE = "http://127.0.0.1:3031"
TENANT = "participant-demo"
PLATFORM = "gm-chat-simulator"
MEMBERS = [
    {"id": "demo-liang", "displayName": "梁清-新品负责人", "actorType": "human"},
    {"id": "demo-han", "displayName": "韩舟-供应链", "actorType": "human"},
    {"id": "demo-he", "displayName": "何嘉-财务", "actorType": "human"},
]
TEXTS = [
    "帮忙建一个群",
    "做LLM自进化技术分析洞察的",
    "请给我推荐合适的Agent",
    "拉上黄挺和查勇",
    "Agent的数目增加到4个",
    "Agent的数目上限改为4",
    "为什么推荐这些Agent",
    "再给我更多方案",
    "选方案03，建群吧",
    "去掉黄挺和查勇",
    "就按这个建吧",
]
METRICS = ("llmCalls", "llmMs", "timeouts", "errors", "inputTokens", "outputTokens",
           "usageSamples", "rejectedOperations")


def _check(condition, message):
    if not condition:
        raise AssertionError(message)


def _http(path, payload=None):
    request = Request(
        BASE + path,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None,
        headers={"Content-Type": "application/json"},
    )
    with urlopen(request, timeout=15) as response:
        return json.load(response), response.status


def _metrics():
    body, _ = _http("/api/v1/special-scenarios/gateway")
    return body.get("participantContinuation", {})


def _recommendation(draft):
    return draft.get("agentRecommendation") or {}


def _provenance(draft):
    recommendation = _recommendation(draft)
    trace = (recommendation.get("brief") or {}).get("interpretationTrace") or {}
    signature = copy.deepcopy(trace)
    # Local reranking legitimately replaces this one timing field.
    if isinstance(signature.get("stageLatencyMs"), dict):
        signature["stageLatencyMs"].pop("recommendation", None)
    return {
        "generatedAt": recommendation.get("generatedAt"),
        "interpretationTraceSha256": hashlib.sha256(
            json.dumps(signature, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest(),
        "interpretationExecutionMode": trace.get("executionMode"),
        "interpretationProvider": trace.get("provider"),
        "interpretationModel": trace.get("model"),
        "interpretationInputTokens": trace.get("inputTokens"),
        "interpretationOutputTokens": trace.get("outputTokens"),
        "interpretationAttemptCount": trace.get("attemptCount"),
    }


def _persisted(db_path, draft):
    if db_path is None:
        return None
    path = Path(db_path).expanduser().resolve(strict=True)
    _check(path.is_file(), "--sqlite-db must point to the running service's SQLite database")
    parts = (TENANT, PLATFORM, draft["originGroupKey"], MEMBERS[0]["id"])
    scope = hashlib.sha256("\x1f".join(parts).encode()).hexdigest()[:28]
    # No schema setup, fallback database, or write-capable connection is used.
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5) as conn:
        conn.execute("PRAGMA query_only=ON")
        row = conn.execute(
            "SELECT payload_json FROM participant_draft_sessions WHERE scope_key=? AND draft_id=?",
            (scope, draft["id"]),
        ).fetchone()
    _check(row is not None, "This draft was not found in --sqlite-db; check the running service DB path")
    body = json.loads(row[0])
    for field, expected in (("id", draft["id"]), ("tenantId", TENANT), ("platform", PLATFORM),
                            ("originGroupKey", draft["originGroupKey"]), ("requesterId", MEMBERS[0]["id"])):
        _check(body.get(field) == expected, f"Read-only persisted scope mismatch: {field}")
    return body


def _send(event, report, *, replay=False):
    before = _metrics()
    row = {"text": event["content"]["text"], "eventId": event["eventId"],
           "messageId": event["messageId"], "replay": replay, "passed": False}
    report["cases"].append(row)
    started = time.perf_counter()
    try:
        receipt, code = _http(
            "/api/v1/special-scenarios/group-formation/events?fallbackToCore=false", event
        )
        row.update(acceptanceMs=round((time.perf_counter() - started) * 1000),
                   acceptanceHttpStatus=code, receiptId=receipt.get("receiptId"))
        _check(code in ({200, 202} if replay else {202}), "Expected asynchronous HTTP 202 receipt")
        deadline = time.monotonic() + 45
        while receipt.get("status") in {"queued", "processing"} and time.monotonic() < deadline:
            time.sleep(0.1)
            receipt, _ = _http("/api/v1/im/events/" + receipt["receiptId"])
        row.update(completionMs=round((time.perf_counter() - started) * 1000),
                   receiptStatus=receipt.get("status"))
        _check(receipt.get("status") == "completed", f"Receipt did not complete: {receipt.get('status')}")
        result = receipt.get("result") or {}
        draft = (result.get("analysis") or {}).get("groupDraft")
        after = _metrics()
        row["metricsDelta"] = {key: after.get(key, 0) - before.get(key, 0) for key in METRICS}
        row["handled"] = result.get("handled")
        row["outcome"] = (result.get("analysis") or {}).get("specialScenarioOutcome")
        if result.get("group", {}).get("groupKey"):
            report["sourceGroupKey"] = result["group"]["groupKey"]
        if draft:
            recommendation = _recommendation(draft)
            brief = recommendation.get("brief") or {}
            row.update({key: draft.get(key) for key in (
                "id", "status", "revision", "lastRelatedAt", "parserMode", "routingTrace",
                "purpose", "maxAgents", "maxHumans", "maxTotalMembers", "targetAgents",
                "targetHumans", "targetTotalMembers", "selectedAgentIds",
                "selectedAgentRecommendationId", "operationNotice", "issues", "groupKey", "executionMode",
            )})
            row["unknownPeople"] = [u.get("reference") for u in draft.get("unresolved", [])]
            row["proposalSizes"] = [len(p.get("agents", [])) for p in recommendation.get("recommendations", [])]
            row["proposalCount"] = len(row["proposalSizes"])
            row["recommendationCountLimit"] = brief.get("maxRecommendations")
            row["recommendationPage"] = brief.get("recommendationPage")
            row["recommendationProvenance"] = _provenance(draft)
        _check(bool(draft) and result.get("handled"), "Message was not captured by the participant draft module")
        return draft, row
    except Exception as exc:
        row["error"] = f"{type(exc).__name__}: {exc}"
        raise


def _validate_step(index, current, prior, row, *, persisted_before, sqlite_db, chosen):
    _check(current.get("schemaVersion") == "participant-draft/2", "Unexpected draft protocol")
    if prior:
        _check(current["id"] == prior["id"], "A continuation unexpectedly switched drafts")
    if index < 10:
        _check(current.get("status") != "created" and not current.get("groupKey"), "Group created before the final ready-state confirmation")
    if index == 0:
        _check("targetAgents" in current and "operationNotice" in current,
               "Service has old participant fields; restart with the operation-protocol implementation first")
    elif index == 1:
        _check("LLM自进化" in current.get("purpose", ""), "Free-form purpose answer was not applied")
        _check(current.get("routingTrace", {}).get("protocol") == "participant-operations/1", "Free-form answer did not use the operation protocol")
    elif index == 2:
        _check(current.get("agentPolicy") == "requested" and bool(_recommendation(current)), "Agent request was not recommended")
    elif index == 3:
        _check(set(row["unknownPeople"]) == {"黄挺", "查勇"}, "Unknown human names were lost or falsely resolved")
    elif index in {4, 5, 7}:
        _check(current.get("targetAgents") == 4 and current.get("maxAgents") == 4, "Exact four-Agent target or ceiling was lost")
        rec = _recommendation(current)
        constraints = (rec.get("brief") or {}).get("constraints") or {}
        if rec:
            _check(constraints.get("minAgents") == constraints.get("maxAgents") == 4, "Recommendation constraints disagree with the exact target")
            _check(all(size == 4 for size in row["proposalSizes"]), "A proposal violates the exact Agent count")
        row["candidateAvailability"] = "available" if row["proposalCount"] else "no_current_candidates"
        if index == 7:
            _check(row["recommendationCountLimit"] <= 5 and row["proposalCount"] <= 5, "More proposals exceeded the five-choice bound")
            old, new = _provenance(prior), _provenance(current)
            _check(old["generatedAt"] != new["generatedAt"], "More-proposals request did not rerank")
            _check(old["interpretationTraceSha256"] == new["interpretationTraceSha256"], "More-proposals request changed the cached interpretation trace")
            row["briefReuseEvidence"] = "new generatedAt with unchanged interpretation provenance; not a physical provider-call counter"
    elif index == 6:
        _check(current["revision"] == prior["revision"] and current["lastRelatedAt"] == prior["lastRelatedAt"], "Query changed revision or continuation TTL")
        _check(_recommendation(current) == _recommendation(prior), "Query changed or regenerated recommendations")
        _check(current.get("routingTrace", {}).get("readOnly") is True, "Query was not marked read-only")
        if sqlite_db:
            _check(_persisted(sqlite_db, current) == persisted_before, "Query changed the persisted draft")
            row["persistenceVerified"] = True
        else:
            row["persistenceVerified"] = False
            row["persistenceEvidence"] = "response projection only; --sqlite-db was not supplied"
    elif index == 8:
        proposals = _recommendation(prior).get("recommendations", [])
        _check(current.get("selectedAgentRecommendationId") == proposals[chosen - 1]["id"], "Compound request did not select the requested proposal")
        _check(set(row["unknownPeople"]) == {"黄挺", "查勇"}, "Unresolved people were bypassed during selection")
        notice = current.get("operationNotice") or ""
        _check("已选择" in notice and "尚未建群" in notice, "Partial success and creation blocker were not explained")
    elif index == 9:
        _check(not row["unknownPeople"], "Unknown people were not removed")
        _check(current.get("status") == "ready", "The draft did not become ready after removing unknown people")
    elif index == 10:
        _check(current.get("status") == "created" and current.get("executionMode") == "mock" and current.get("groupKey"), "Final confirmation did not create a Mock group")
        _check(len(current.get("selectedAgentIds", [])) == 4, "Created group does not contain the selected four Agents")
        _check(all(p.get("invitationStatus") == "added" for p in current.get("participants", [])), "Mock participants were not registered")
    row["passed"] = True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, help="JSON report path; written on success or failure")
    parser.add_argument("--live-llm", action="store_true", help="Run the complete semantic conversation using the configured real model")
    parser.add_argument("--sqlite-db", help="Optional running-service SQLite path; read-only validation of this draft")
    args = parser.parse_args()
    identity = "operation-smoke-" + uuid.uuid4().hex[:12]
    report = {
        "schemaVersion": "participant-operation-smoke/1", "baseUrl": BASE,
        "startedAt": datetime.now(timezone.utc).isoformat(), "conversationId": identity,
        "liveLlm": args.live_llm, "forceMock": not args.live_llm, "realInvitations": False,
        "sqliteReadOnlyRequested": bool(args.sqlite_db), "cases": [], "notRun": [],
        "success": False, "semanticEvaluationCompleted": False,
        "metricsCaveat": "Continuation counters are process-wide and exclude the separate Agent recommender; concurrent traffic may affect deltas.",
    }
    prior, last_event, chosen = None, None, None
    try:
        health, _ = _http("/healthz")
        _check(health.get("runtimePolicy", {}).get("environment") == "development", "This script requires the isolated development demo service")
        _check(health.get("asyncProcessing", {}).get("enabled") is True, "Async receipt processing is not enabled")
        metrics = _metrics()
        _check(all(key in metrics for key in ("usageSamples", "inputTokens", "outputTokens", "rejectedOperations")),
               "Running service does not expose operation-protocol metrics. Restart it with the latest implementation first; this script will not restart it.")
        report["preflight"] = {"environment": "development", "operationMetricsPresent": True,
                               "pendingTotal": health.get("asyncProcessing", {}).get("pendingTotal")}
        for index, original in enumerate(TEXTS):
            if index and not args.live_llm:
                report["notRun"] = [{"text": text, "reason": "requires --live-llm; mock acceptance is not semantic evaluation"} for text in TEXTS[index:]]
                break
            text = original
            if index == 8:
                count = len(_recommendation(prior).get("recommendations", []))
                _check(count > 0, "No current proposal can be selected; no proposal was fabricated")
                chosen = min(3, count)
                report["chosenNumber"] = chosen
                report["thirdProposalAvailable"] = count >= 3
                text = f"选方案{chosen:02d}，建群吧"
            persisted_before = _persisted(args.sqlite_db, prior) if index == 6 and args.sqlite_db else None
            event = {
                "eventId": f"{identity}-e{index}", "messageId": f"{identity}-m{index}",
                "tenantId": TENANT, "platform": PLATFORM,
                "conversation": {"id": identity, "displayName": "自然语言建群操作协议测评（Mock IM）"},
                "sender": MEMBERS[0], "members": MEMBERS, "content": {"text": text},
                "timestamp": datetime.now(timezone.utc).isoformat(), "forceMock": not args.live_llm,
            }
            current, row = _send(event, report)
            _validate_step(index, current, prior, row, persisted_before=persisted_before,
                           sqlite_db=args.sqlite_db, chosen=chosen)
            print(json.dumps(row, ensure_ascii=False), flush=True)
            prior, last_event = current, event
        if args.live_llm:
            replay, row = _send(last_event, report, replay=True)
            _check(replay["id"] == prior["id"] and replay["revision"] == prior["revision"]
                   and replay["groupKey"] == prior["groupKey"], "Replaying the same final event created or modified the group")
            _check(replay["status"] == "created" and replay["executionMode"] == "mock", "Replay lost Mock creation state")
            row["passed"] = True
            print(json.dumps(row, ensure_ascii=False), flush=True)
            report.update(createdGroupKey=prior["groupKey"], semanticEvaluationCompleted=True)
        report["success"] = True
    except Exception as exc:
        report["error"] = f"{type(exc).__name__}: {exc}"
        if report["cases"] and not report["cases"][-1]["passed"]:
            report["cases"][-1].setdefault("error", report["error"])
        print(report["error"], file=sys.stderr, flush=True)
    finally:
        report["completedAt"] = datetime.now(timezone.utc).isoformat()
        report["passed"] = sum(row["passed"] for row in report["cases"])
        report["metricsDeltaTotal"] = {key: sum(row.get("metricsDelta", {}).get(key, 0) for row in report["cases"]) for key in METRICS}
        output = Path(args.output)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if report["success"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
