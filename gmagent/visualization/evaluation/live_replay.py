"""Isolated production-engine replay. No core service, SQL store or dispatcher.

The transport guard is process-local and must only be used in the offline CLI.
Gold is evaluated after recognition, and is never passed to the engine.
"""
from __future__ import annotations

import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
import time
from unittest.mock import patch

import httpx
from gmagent import structured_llm
from gmagent.intent_application_service import GMAgentEngineV6
from gmagent.visualization.service import GroupStateGraphService

MEMBERS = [{"id": "lin", "name": "林晨", "type": "human"}, {"id": "zhou", "name": "周宁", "type": "human"}]


class ReplayBudgetExceeded(RuntimeError):
    pass


class ReplayTransport:
    def __init__(self, *, max_calls=32, max_output_tokens=4096):
        self.max_calls = max_calls
        self.max_output_tokens = max_output_tokens
        self.calls = 0
        self.traces = []
        self.send = httpx.AsyncClient.send
        self.call_provider = structured_llm._call_provider

    async def guarded_send(self, client, request, **kwargs):
        if self.calls >= self.max_calls:
            raise ReplayBudgetExceeded("physical_request_limit")
        # Oversized inputs should fail locally, before incurring model usage.
        if len(request.content) > 512_000:
            raise ReplayBudgetExceeded("request_bytes_limit")
        self.calls += 1
        return await self.send(client, request, **kwargs)

    async def capture(self, payload, **kwargs):
        trace = {"skill": kwargs["output_name"], "payload": deepcopy(payload), "rawOutputs": []}
        self.traces.append(trace)
        parse = kwargs["parse_output"]
        def capture_parse(raw):
            trace["rawOutputs"].append(raw)
            parsed = parse(raw)
            trace["parsed"] = parsed.model_dump(mode="json") if hasattr(parsed, "model_dump") else str(parsed)
            return parsed
        kwargs.update(parse_output=capture_parse, max_output_tokens=self.max_output_tokens, timeout_seconds=90)
        started = time.perf_counter()
        try:
            result, meta = await self.call_provider(payload, **kwargs)
            # Explicit allowlist: never persist request headers or credentials.
            trace["meta"] = {key: meta[key] for key in ("usage", "model", "response_id") if key in meta}
            return result, meta
        except Exception as exc:
            trace["errorType"] = type(exc).__name__
            raise
        finally:
            trace["latencyMs"] = round((time.perf_counter() - started) * 1000, 2)

    def patches(self):
        guard = self
        async def send(client, request, **kwargs):
            return await guard.guarded_send(client, request, **kwargs)
        return patch.object(httpx.AsyncClient, "send", send), patch.object(structured_llm, "_call_provider", self.capture)


def _matches(item, check, *, displayed=False):
    if not isinstance(item, dict):
        return False
    status = item.get("lifecycleStatus" if displayed else "status", "active")
    if check.get("lifecycle") and status != check["lifecycle"]:
        return False
    if check.get("gateStatus") and item.get("status") != check["gateStatus"]:
        return False
    text = json.dumps(item.get("reason") if check["field"] == "gate" else item.get("value", item.get("text")), ensure_ascii=False)
    if check.get("containsAny") and not any(term in text for term in check["containsAny"]):
        return False
    if displayed:
        return item.get("lifecycleEvidenceAvailable" if check.get("lifecycle") else "evidenceAvailable") is True
    return True


def evaluate_frame(frame, checks):
    """Conservative alias checks, not an LLM judge or semantic accuracy claim."""
    observation = frame.get("observation") or {}
    deltas = observation.get("task_deltas") or []
    tasks = frame["snapshot"].get("tasks") or []
    if isinstance(tasks, dict):
        tasks = list(tasks.values())
    results = []
    for check in checks:
        field, tid = check["field"], check["task"]
        linked = [delta for delta in deltas if delta.get("link_id") == tid]
        proposed = False
        operation_proposed = False
        for delta in linked:
            raw = delta.get("business_state") or {}
            items = raw.get("gates") or [] if field == "gate" else [raw.get(field)]
            operation = any(change.get("field") == field and change.get("operation") == check["operation"]
                            for change in raw.get("changes") or []) if check.get("operation") else None
            operation_proposed |= bool(operation)
            if check.get("lifecycle"):
                proposed |= bool(operation)
            else:
                proposed |= any(_matches(item, check) for item in items)
        record = next((item for item in tasks if item["id"] == tid), {})
        raw = record.get("business_state") or {}
        items = raw.get("gates") or [] if field == "gate" else [raw.get(field)]
        accepted = any(_matches(item, check) for item in items)
        operation_accepted = any(change.get("field") == field and change.get("operation") == check.get("operation")
                                 for event in raw.get("events") or [] if event.get("source_message_id") == frame["message"]["id"]
                                 for change in event.get("changes") or []) if check.get("operation") else None
        node = next((node for node in frame["graph"]["nodes"] if any(ref.get("id") == tid and ref.get("type") == "task" for ref in node.get("data", {}).get("recordRefs", []))), {})
        state = node.get("data", {}).get("businessState") or {}
        items = state.get("gates") or [] if field == "gate" else [(state.get("factLifecycle") or {}).get({"next_step": "nextStep"}.get(field, field))]
        displayed = any(_matches(item, check, displayed=True) for item in items)
        # A retained fact can satisfy current-state checks without a new delta.
        verdict = record.get("business_state_last_verdict") or {}
        diagnosis = "pass" if displayed else "projection_gap" if accepted else "acceptance_or_carry_gap" if proposed else "recognition_or_matching_gap"
        results.append({**check, "proposed": proposed, "accepted": accepted, "displayed": displayed,
                        "operationProposed": operation_proposed if check.get("operation") else None,
                        "operationAccepted": operation_accepted, "acceptanceVerdict": verdict, "diagnosis": diagnosis})
    return results


async def replay_case(case, *, model, transport, on_frame=None):
    engine = GMAgentEngineV6(group_members=deepcopy(MEMBERS))
    engine.selected_model = model
    start = datetime(2026, 9, 11, 9, tzinfo=timezone(timedelta(hours=8)))
    for task in case.get("tasks", []):
        engine.store.tasks[task["id"]] = {**deepcopy(task), "type": "task", "status": "active", "revision": 0,
                                        "owner": "林晨", "evidence_message_ids": [], "created_at": start.isoformat()}
    service = GroupStateGraphService(cache_size=0)
    frames = []
    for number, utterance in enumerate(case["messages"], 1):
        if transport.calls >= transport.max_calls:
            break
        mid = f"{case['id']}_{number:02d}"
        message = {"id": mid, "groupId": case["id"], "author": utterance["author"],
                   "authorId": "lin" if utterance["author"] == "林晨" else "zhou", "text": utterance["text"],
                   "timestamp": (start + timedelta(minutes=number)).isoformat()}
        first_trace, first_call = len(transport.traces), transport.calls
        error = None
        result = {}
        began = time.perf_counter()
        try:
            result = await asyncio.wait_for(engine.ingest_message(message, force_mock=False), timeout=180)
        except Exception as exc:
            error = type(exc).__name__  # Full provider errors can contain private URLs.
        snapshot = engine.snapshot()
        snapshot["group"] = {"groupKey": case["id"], "displayName": case["title"], "members": MEMBERS}
        graph = service.project(snapshot, representation="workstreams", scope="all", include_evidence=True).model_dump(by_alias=True)
        frame = {"turn": number, "message": message, "error": error, "latencyMs": round((time.perf_counter() - began) * 1000, 2),
                 "physicalCalls": transport.calls - first_call, "traces": deepcopy(transport.traces[first_trace:]),
                 "observation": result.get("v6_observation"), "validatedPlan": result.get("validated_plan"),
                 "effectiveOutcome": result.get("effective_outcome"), "snapshot": snapshot, "graph": graph,
                 "execution": "memory_records_only_no_dispatcher_no_external_actions"}
        frame["checks"] = evaluate_frame(frame, [check for check in case.get("checks", []) if check["turn"] == number])
        frames.append(frame)
        if on_frame:
            on_frame(frame)
    return {"id": case["id"], "title": case["title"], "completed": len(frames) == len(case["messages"]), "frames": frames}
