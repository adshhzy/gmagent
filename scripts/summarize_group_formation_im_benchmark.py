"""Summarize synthetic local-IM evidence without scoring HTTP success as semantics."""
from __future__ import annotations
import argparse
from collections import Counter
import json
import math
from pathlib import Path


def distribution(values):
    values = sorted(values)
    if not values:
        return {"n": 0, "p50Ms": None, "p95Ms": None, "maxMs": None}
    return {"n": len(values), "p50Ms": round(values[math.ceil(len(values)*0.5)-1], 3),
            "p95Ms": round(values[math.ceil(len(values)*0.95)-1], 3), "maxMs": round(values[-1], 3)}


def summarize(path):
    rows = json.loads((path / "new" / "results.json").read_text(encoding="utf-8"))
    traces = [json.loads(line) for line in (path / "new" / "timings.jsonl").read_text(encoding="utf-8").splitlines()]
    provider = [r for r in traces if r["stage"] == "provider"]
    cases = []
    for row in rows:
        state = row["state"]
        result = (state.get("receipt") or {}).get("result") or {}
        analysis = result.get("analysis") or {}
        draft = analysis.get("groupDraft")
        recommendations = (draft or {}).get("agentRecommendation") or {}
        model_calls = [r for r in provider if r["traceId"] == row["case"]]
        if "startedUnix" in row:
            model_calls = [r for r in model_calls if row["startedUnix"] <= r["timestamp"] <= row["completedUnix"]]
        elif row.get("duplicate"):
            # Older captures lack per-HTTP time windows; same message ID alone
            # cannot attribute a provider call to original delivery vs replay.
            model_calls = None
        observed_stages = [r for r in traces if r.get("traceId") == row["case"] and r["stage"] != "provider"]
        if "startedUnix" in row:
            observed_stages = [r for r in observed_stages if row["startedUnix"] <= r["timestamp"] <= row["completedUnix"]]
        elif row.get("duplicate"):
            observed_stages = []
        cards = [d for d in state.get("deliveries", []) if d["payload"].get("groupDraft")]
        case = {"case": row["case"], "duplicate": row.get("duplicate", False), "disposition": state["disposition"],
                "observedMs": row["observedMs"], "acceptanceMs": round(row["acceptanceMs"], 3),
                "queueMs": state.get("receipt", {}).get("formationTimings", {}).get("queueMs"),
                "deliveryMs": round(cards[0]["deliveryMs"], 3) if cards else None,
                "browserRenderMs": next((d["renderMs"] for d in cards if d.get("renderMs") is not None), None),
                "hasCard": bool(cards), "hasRecommendation": bool(recommendations.get("recommendations")),
                "recommendationStatus": recommendations.get("status"),
                "recommendationFailure": (draft or {}).get("routingTrace", {}).get("recommendationFailure"),
                "decisionText": (analysis.get("decision") or {}).get("message_draft"),
                "draftId": (draft or {}).get("id"), "revision": (draft or {}).get("revision"),
                "purpose": (draft or {}).get("purpose"), "displayName": (draft or {}).get("displayName"),
                "targetAgents": (draft or {}).get("targetAgents"), "maxAgents": (draft or {}).get("maxAgents"),
                "participants": [p["directoryId"] for p in (draft or {}).get("participants", [])],
                "persistedStateMatches": None,
                "modelCalls": len(model_calls) if model_calls is not None else None,
                "providerMs": [r["elapsedMs"] for r in model_calls] if model_calls is not None else None,
                "finishReasons": [r.get("finishReason") for r in model_calls] if model_calls is not None else None}
        case["serverTimings"] = state.get("receipt", {}).get("formationTimings", {})
        case["stageObservations"] = [{k: r.get(k) for k in ("stage", "elapsedMs", "errorType", "reasonCode")}
                                     for r in observed_stages]
        case["providerStages"] = [{"stage": r.get("parentStage"), "elapsedMs": r["elapsedMs"],
                                   "inputTokens": (r.get("usage") or {}).get("prompt_tokens"),
                                   "outputTokens": (r.get("usage") or {}).get("completion_tokens"),
                                   "maxOutputTokens": r.get("maxTokens"), "finishReason": r.get("finishReason")}
                                  for r in model_calls] if model_calls is not None else None
        if draft and row.get("persistedDraft"):
            fields = ["id", "revision", "status", "purpose", "displayName", "participants", "targetAgents", "maxAgents", "pendingRequirements"]
            case["persistedStateMatches"] = all(draft.get(k) == row["persistedDraft"].get(k) for k in fields)
        cases.append(case)
    unique = [r for r in cases if not r["duplicate"]]
    usage = [r["usage"] for r in provider if r.get("usage")]
    report = {"schemaVersion": "local-im-integration-evidence/1", "realModel": True,
        "realRecommender": True, "realIM": False, "realExternalGroupCreated": False,
        "semanticAccuracy": None, "semanticAccuracyNote": "Diagnostic cases, no independent blind gold. Inspect each failure; handled/card is not semantic success.",
        "samplesAreSmall": True, "uniqueTurns": len(unique), "repeatRequests": len(cases)-len(unique),
        "dispositions": dict(Counter(r["disposition"] for r in unique)),
        "cardTurns": sum(r["hasCard"] for r in unique),
        "recommendationTurns": sum(r["hasRecommendation"] for r in unique),
        "successfulAgentCardLatency": distribution([r["deliveryMs"] for r in unique if r["hasRecommendation"] and r["recommendationStatus"] == "recommended" and r["deliveryMs"] is not None]),
        "allResponseLatency": distribution([r["observedMs"] for r in unique]),
        "acceptanceLatency": distribution([r["acceptanceMs"] for r in unique]),
        "providerRequests": len(provider), "providerStatuses": dict(Counter(str(r.get("status")) for r in provider)),
        "providerInputTokens": sum(u.get("prompt_tokens", 0) for u in usage),
        "providerOutputTokens": sum(u.get("completion_tokens", 0) for u in usage),
        "requestsWithUnknownUsage": sum(r.get("usage") is None for r in provider),
        "stageFailureCodes": dict(Counter(r["reasonCode"] for r in traces if r.get("reasonCode"))),
        "cases": cases}
    manifest_file = path / "manifest.json"
    if manifest_file.exists():
        manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
        report["testedCommit"] = manifest.get("newCommit")
        report["backendRuntime"] = manifest.get("backendRuntime")
    report["stageTimingNote"] = "Stages are nested observations; do not add provider, parser, recommendation and worker times together. Missing observations are unknown, not zero."
    report["providerByStage"] = {}
    for stage in sorted({r.get("parentStage") or "unknown" for r in provider}):
        calls = [r for r in provider if (r.get("parentStage") or "unknown") == stage]
        report["providerByStage"][stage] = {
            "httpLatency": distribution([r["elapsedMs"] for r in calls]),
            "inputTokens": sum((r.get("usage") or {}).get("prompt_tokens", 0) for r in calls),
            "outputTokens": sum((r.get("usage") or {}).get("completion_tokens", 0) for r in calls),
            "usageUnknown": sum(r.get("usage") is None for r in calls),
            "finishReasons": dict(Counter(str(r.get("finishReason")) for r in calls)),
        }
    report["validationObservations"] = {
        stage: {"calls": len(items), "failed": sum(bool(r.get("errorType")) for r in items),
                "latency": distribution([r["elapsedMs"] for r in items])}
        for stage in ("operation_validation", "recommendation_validation")
        if (items := [r for r in traces if r["stage"] == stage])
    }
    old_file = path / "old" / "results.json"
    if old_file.exists():
        old = json.loads(old_file.read_text(encoding="utf-8"))
        report["legacyComparison"] = {
            "boundary": "Old v2 HTTP return vs new local host receipt+outbox delivery; no old browser/platform rendering measurement.",
            "sameSyntheticRosterAndInput": True, "allHTTP200IsNotSemanticSuccess": True,
            "serviceResponseLatency": distribution([r["observedMs"] for r in old]),
            "cases": [{"case": r["case"], "httpStatus": r["status"], "observedMs": r["observedMs"],
                       "action": r["response"].get("action"), "specialScenario": r["response"].get("specialScenario")} for r in old]}
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        raise SystemExit("Refusing to overwrite previous evidence")
    report = summarize(args.directory)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k:v for k,v in report.items() if k not in ("cases","legacyComparison")}, ensure_ascii=False, indent=2))
