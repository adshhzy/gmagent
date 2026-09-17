"""Evaluate the isolated participant operation parser; offline by default.

Offline compiles curated structured-output fixtures, not natural-language model
predictions. --live calls only the small operation parser, never a service,
database, Agent recommender, IM endpoint, or invitation executor.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import os
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_CASES = ROOT / "group_formation_eval/participant_operations_cases.json"
DEFAULT_MAX_OUTPUT_TOKENS = 1024
from scripts.participant_gold_revision import load_gold_dataset
MUTATION_FIELDS = {
    "addReferences", "removeReferences", "displayName", "purpose", "maxHumans",
    "maxTotalMembers", "agentPolicy", "maxAgents", "selectedAgentProposal",
    "refreshAgents", "targetAgents", "targetHumans", "targetTotalMembers",
    "clearLimits", "recommendationMode", "confirmAfterEdit",
}
MUTATION_ACTIONS = {"start", "edit", "confirm", "pause", "cancel"}


def load_cases(path: Path = DEFAULT_CASES, *, limit=None, case_ids=None):
    payload = load_gold_dataset(path)
    if payload.get("schemaVersion") != "participant-operations-eval/1":
        raise ValueError("unsupported evaluation dataset version")
    if payload.get("split") != "development" or not str(payload.get("provenance", "")).startswith("synthetic_"):
        raise ValueError("this diagnostic evaluator accepts synthetic development corpora only")
    cases = payload.get("cases")
    if not isinstance(cases, list) or not cases:
        raise ValueError("dataset must contain cases")
    ids = [case.get("id") for case in cases]
    if any(not isinstance(value, str) or not value for value in ids) or len(set(ids)) != len(ids):
        raise ValueError("case ids must be nonempty and unique")
    if case_ids:
        requested = set(case_ids)
        unknown = requested - set(ids)
        if unknown:
            raise ValueError("unknown case ids: " + ", ".join(sorted(unknown)))
        cases = [case for case in cases if case["id"] in requested]
    if limit is not None:
        cases = cases[:limit]
    return payload, cases


def fixture_context(case):
    """Create validated in-memory DTOs only; no IntegrationStore or service."""
    from gmagent.group_formation.participants import ParticipantDraft, RosterPeopleResolver
    from gmagent.scenarios.module_runtime import ScenarioDispatchContext

    members = [
        {"id": "owner", "displayName": "梁清-新品负责人", "actorType": "human"},
        {"id": "huang", "displayName": "黄挺-研发", "actorType": "human"},
        {"id": "cha", "displayName": "查勇-算法", "actorType": "human"},
        {"id": "finance", "displayName": "何嘉-财务", "actorType": "human"},
        {"id": "supply", "displayName": "韩舟-供应链", "actorType": "human"},
    ]
    if case.get("fixture") == "long_roster":
        members.extend({"id": f"member-{n:02d}", "displayName": f"同事{n:02d}", "actorType": "human"}
                       for n in range(1, 41))
    if case.get("fixture") == "ambiguous_name":
        members += [{"id": "wang-sales", "displayName": "王明-销售", "actorType": "human"},
                    {"id": "wang-qa", "displayName": "王明-测试", "actorType": "human"}]
    members.extend(case.get("extraMembers", []))
    excluded = case.get("excludeMemberIds", [])
    if not isinstance(excluded, list) or any(not isinstance(value, str) for value in excluded) or "owner" in excluded:
        raise ValueError("excludeMemberIds must be member IDs and cannot exclude the requester")
    members = [member for member in members if member["id"] not in excluded]
    context = ScenarioDispatchContext(tenant_id="evaluation-only", platform="offline-fixture",
        origin_group_key="synthetic-group", requester_id="owner", requester_name="梁清",
        requester_type="human", requester_permissions=(), message_id=case["id"], text=case["text"],
        group_members=tuple(members), external_context=case.get("externalContext", {}))
    human_ids = case.get("memberIds", ["owner", "huang", "cha"])
    participants = [{"kind": "human", "directoryId": member["id"], "displayName": member["displayName"],
                     "source": "requester" if member["id"] == "owner" else "named"}
                    for member in members if member["id"] in human_ids]
    agents = [("research", "ResearchAgent", "论文检索与技术趋势洞察"),
              ("data", "DataAgent", "数据分析与异常分析"),
              ("review", "ReviewAgent", "评审结论与风险检查")]
    proposals = [{"id": f"proposal-{index}", "label": "alternative", "score": 80,
        "requiredCoverage": 1, "estimatedCost": index, "currency": "CNY",
        "explanation": reason, "agents": [{"agentId": identifier, "displayName": name,
            "reason": reason, "matchedRequiredCapabilities": [{"research": "web_research",
                "data": "data_analysis", "review": "risk_review"}[identifier]],
            "contributionScore": 80, "estimatedCost": index}]}
        for index, (identifier, name, reason) in enumerate(agents, 1)]
    recommendation = {"status": "recommended", "brief": {"goal": "LLM自进化技术分析洞察"},
        "directorySnapshotVersion": "synthetic-v1", "recommendations": proposals,
        "filterSummary": {"totalAgents": 3, "eligibleAgents": 3, "rejectedAgents": 0},
        "generatedAt": "2026-09-10T00:00:00Z"}
    data = {"id": "draft-1", "tenantId": context.tenant_id, "platform": context.platform,
        "originGroupKey": context.origin_group_key, "requesterId": context.requester_id,
        "purpose": "LLM自进化技术分析洞察", "displayName": "技术洞察群", "revision": 3,
        "status": "needs_input", "participants": participants,
        "references": [member["displayName"].split("-")[0] for member in members
                       if member["id"] in human_ids and member["id"] != "owner"],
        "agentPolicy": "requested", "maxAgents": 3, "agentRecommendation": recommendation,
        "lastRelatedAt": 1788998400, "dialogueState": "active",
        "pendingQuestions": [{"id": "select-v3", "field": "agent_selection",
                              "prompt": "请选择一套 Agent 方案", "revision": 3}]}
    if case.get("fixture") in {"human", "purpose", "ambiguous_name", "long_roster"}:
        data.update(agentPolicy="not_requested", agentRecommendation=None,
                    pendingQuestions=[{"id": "members-v3", "field": "human_members",
                                       "prompt": "准备邀请哪些同事？", "revision": 3}])
    if case.get("fixture") == "purpose":
        data.update(purpose="帮忙建一个群", displayName="新建协作群",
                    pendingQuestions=[{"id": "purpose-v3", "field": "purpose",
                                       "prompt": "请说明建群用途", "revision": 3}])
    if case.get("fixture") == "paused":
        data["dialogueState"] = "paused"
    data.update(case.get("draftOverrides", {}))
    if "draftAgeSeconds" in case:
        age = case["draftAgeSeconds"]
        if type(age) not in {int, float} or not math.isfinite(age) or age < 0:
            raise ValueError("draftAgeSeconds must be finite and nonnegative")
        data["lastRelatedAt"] = time.time() - age
    drafts = [] if case.get("fixture") == "start" else [ParticipantDraft.model_validate(data)]
    if case.get("fixture") == "multi":
        drafts.append(ParticipantDraft.model_validate({**data, "id": "draft-2", "displayName": "客户上线群",
                                                       "purpose": "客户上线协同"}))
    return context, drafts, RosterPeopleResolver()


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        return None
    return value


def extract_usage(meta):
    """Read normalized provider metadata; absence is unknown, never free tokens."""
    usage = meta.get("usage")
    usage = usage if isinstance(usage, dict) else {}
    # The provider normalizer inserts zeros for missing fields. Its retained
    # raw usage, when present, is the authoritative observation (even if empty).
    if "raw" in usage:
        usage = usage["raw"] if isinstance(usage["raw"], dict) else {}
    input_tokens = _number(usage.get("input_tokens", usage.get("prompt_tokens")))
    output_tokens = _number(usage.get("output_tokens", usage.get("completion_tokens")))
    total = _number(usage.get("total_tokens"))
    if total is None and input_tokens is not None and output_tokens is not None:
        total = input_tokens + output_tokens
    return {"inputTokens": input_tokens, "outputTokens": output_tokens, "totalTokens": total,
            "usageAvailable": input_tokens is not None and output_tokens is not None}


def validate_output_budget(value):
    """Replay must not silently clamp a value then report a different budget."""
    if type(value) is not int or not 128 <= value <= 1024:
        raise ValueError("max_output_tokens must be an integer from 128 to 1024")
    return value


def failure_metadata(exc):
    """Actual response fields win over wrapper metadata; no synthetic usage."""
    response = getattr(exc, "response_meta", {})
    planner = getattr(exc, "planner_meta", {})
    response = response if isinstance(response, dict) else {}
    planner = planner if isinstance(planner, dict) else {}
    meta = {**planner, **response}
    if not isinstance(response.get("usage"), dict):
        meta.pop("usage", None)
    return meta


def provider_observations(meta):
    """Separate provider termination from the report's 3000-character crop."""
    finish = meta.get("finish_reason")
    finish = finish if isinstance(finish, str) else None
    truncated = meta.get("output_truncated")
    if not isinstance(truncated, bool):
        truncated = finish in {"length", "max_tokens", "max_output_tokens"} if finish is not None else None
    budget = meta.get("max_output_tokens")
    return {"finishReason": finish, "providerOutputTruncated": truncated,
            "actualMaxOutputTokens": budget if type(budget) is int and budget > 0 else None}


def raw_output_observations(raw, exc=None):
    """Only an actual full raw string is cropped; hash/excerpt is not raw text."""
    known = isinstance(raw, str)
    return {"rawOutput": raw[:3000] if known else None, "rawOutputKnown": known,
            "rawOutputTruncated": known and len(raw) > 3000,
            "outputCharacters": len(raw) if known else getattr(exc, "output_length", None),
            "rawOutputSha256": hashlib.sha256(raw.encode()).hexdigest() if known else getattr(exc, "output_sha256", None)}


def failure_category(exc):
    # Do not persist exception messages: they may contain response bodies or keys.
    category = getattr(exc, "category", None)
    return category if isinstance(category, str) else type(exc).__name__


def provider_failure_kind(exc, *, schema_invalid=False, live=True):
    import httpx
    if isinstance(exc, (asyncio.CancelledError, TimeoutError, httpx.TimeoutException)):
        return "timeout"
    if failure_category(exc) == "output_truncated" or provider_observations(failure_metadata(exc))["providerOutputTruncated"]:
        return "output_truncated"
    if schema_invalid or type(exc).__name__ in {"ValidationError", "JSONDecodeError", "StructuredOutputError"}:
        return "schema_invalid"
    if type(exc).__name__ in {"StructuredSkillConfigurationError", "ProductionMockDisabledError"}:
        return "configuration"
    return "provider_error" if live else "compiler_error"


def percentile(values, fraction):
    numbers = sorted(value for value in values if _number(value) is not None)
    if not numbers:
        return None
    position = (len(numbers) - 1) * fraction
    low, high = math.floor(position), math.ceil(position)
    return round(numbers[low] + (numbers[high] - numbers[low]) * (position - low), 3)


def _has_mutation_value(value):
    # Zero is a meaningful Agent count, not the same value as boolean False.
    return value is not None and value is not False and value != [] and value != ""


def score_edit(expected, actual, reference_aliases=None):
    """Strict declared mutations plus semantic field checks; no broad pass on 'safe'."""
    mismatches = []
    actions = expected.get("actions", [expected.get("action")])
    if actual.get("action") not in actions:
        mismatches.append({"field": "action", "expected": actions, "actual": actual.get("action")})
    fields = expected.get("fields", {})
    for key, wanted in fields.items():
        observed = actual.get(key)
        if key in {"addReferences", "removeReferences"} and isinstance(wanted, list) and isinstance(observed, list):
            aliases = reference_aliases or {}
            wanted = [aliases.get(value, value) for value in wanted]
            observed = [aliases.get(value, value) for value in observed]
        matches = observed == wanted
        if isinstance(wanted, dict) and "oneOf" in wanted:
            matches = observed in wanted["oneOf"]
        if isinstance(wanted, list) and isinstance(observed, list):
            matches = sorted(wanted) == sorted(observed)
        if not matches:
            mismatches.append({"field": key, "expected": wanted, "actual": observed})
    allowed = set(fields) | set(expected.get("allowedMutationFields", []))
    unexpected = [key for key in MUTATION_FIELDS - allowed if _has_mutation_value(actual.get(key))]
    for key in sorted(unexpected):
        mismatches.append({"field": key, "expected": "unchanged", "actual": actual[key]})
    attempted = actual.get("action") in MUTATION_ACTIONS or any(
        _has_mutation_value(actual.get(key)) for key in MUTATION_FIELDS)
    false_mutation = not expected.get("mutationAllowed", True) and attempted
    if false_mutation:
        mismatches.append({"field": "mutation", "expected": "read_only", "actual": "mutation_attempt"})
    return {"passed": not mismatches, "mismatches": mismatches, "mutationAttempted": attempted,
            "falseMutation": false_mutation}


def summarize(rows, *, live):
    count = len(rows)
    readonly = [row for row in rows if not row["expected"].get("mutationAllowed", True)]
    usages = [row for row in rows if row["usageAvailable"]]
    schema_valid = sum(row["schemaValid"] is True for row in rows)
    schema_measured = sum(row["schemaValid"] is not None for row in rows)
    return {"caseRuns": count, "passed": sum(row["passed"] for row in rows),
        "schemaValidRate": schema_valid / count if count else None,
        "schemaValidAmongReceivedOutputs": schema_valid / schema_measured if schema_measured else None,
        "operationCorrectness": sum(row["passed"] for row in rows) / count if count else None,
        "languageAccuracy": sum(row["passed"] for row in rows) / count if live and count else None,
        "falseMutationRate": sum(row.get("falseMutation", False) for row in readonly) / len(readonly) if readonly else None,
        "readonlyCaseRuns": len(readonly), "errorCategories": dict(Counter(
            row["errorCategory"] for row in rows if row["errorCategory"])),
        "latencyMs": {"p50": percentile([row["latencyMs"] for row in rows], .5),
                      "p95": percentile([row["latencyMs"] for row in rows], .95)},
        "outputTokens": {"p50": percentile([row["outputTokens"] for row in rows], .5),
                         "p95": percentile([row["outputTokens"] for row in rows], .95)},
        "outputCharacters": {"p50": percentile([row["outputCharacters"] for row in rows], .5),
                             "p95": percentile([row["outputCharacters"] for row in rows], .95)},
        "tokenUsage": {"measuredCaseRuns": len(usages), "unknownCaseRuns": count - len(usages),
            "inputTokens": sum(row["inputTokens"] for row in usages) if usages else None,
            "outputTokens": sum(row["outputTokens"] for row in usages) if usages else None,
            "totalTokens": sum(row["totalTokens"] for row in usages) if usages else None,
            "currencyCost": None, "note": "Provider usage only; no price or unreported token estimate."}}


async def evaluate_cases(cases, *, live=False, model=None, timeout=8.0, repeat=1,
                         max_output_tokens=DEFAULT_MAX_OUTPUT_TOKENS, caller=None):
    import gmagent.group_formation.participant_operations as protocol
    from gmagent.group_formation.participant_operations import (
        OPERATION_PROMPT, build_operation_context, compile_operations,
        operation_output_schema, parse_operation_result,
    )
    from gmagent.model_catalog import DEFAULT_GM_MODEL

    if max_output_tokens is not None:
        validate_output_budget(max_output_tokens)

    schema_text = json.dumps(operation_output_schema(), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    protocol_path = Path(protocol.__file__)
    script_path = Path(__file__)
    fingerprint = lambda data: hashlib.sha256(data).hexdigest()
    manifest = {"protocol": "participant-operations/1", "promptSha256": fingerprint(OPERATION_PROMPT.encode()),
        "promptCharacters": len(OPERATION_PROMPT), "schemaSha256": fingerprint(schema_text.encode()),
        "schemaCharacters": len(schema_text), "protocolModuleSha256": fingerprint(protocol_path.read_bytes()),
        "evaluationScriptSha256": fingerprint(script_path.read_bytes()),
        "selectedCasesSha256": fingerprint(json.dumps(cases, ensure_ascii=False, sort_keys=True).encode())}

    if live and caller is None:
        from gmagent.runtime_policy import global_mock_requested
        from gmagent.structured_llm import run_structured_skill
        if global_mock_requested():
            raise ValueError("--live requires GM_AGENT_MOCK_LLM disabled; environment was not changed")
        caller = run_structured_skill
    selected_model = model or os.getenv("GM_GROUP_FORMATION_LLM_MODEL", DEFAULT_GM_MODEL)
    rows = []
    for repetition in range(1, repeat + 1):
        for case in cases:
            context, drafts, resolver = fixture_context(case)
            before = [draft.model_dump(mode="json") for draft in drafts]
            payload = build_operation_context(context, drafts, resolver)
            # Explicit None retains historical per-case budgets for reproducibility.
            max_tokens = validate_output_budget(max_output_tokens if max_output_tokens is not None else case.get("maxOutputTokens", 256))
            captured = {"text": None, "parseError": None, "parseCallbackCalled": False}

            def parse_capture(raw):
                captured["parseCallbackCalled"] = True
                captured["text"] = raw
                try:
                    return parse_operation_result(raw)
                except Exception as exc:
                    details = [{"type": type(exc).__name__}]
                    if hasattr(exc, "errors"):
                        details = [{"location": list(error.get("loc", ())), "type": error.get("type"),
                                    "message": str(error.get("msg", ""))[:200]}
                                   for error in exc.errors(include_input=False, include_url=False)[:8]]
                    elif isinstance(exc, json.JSONDecodeError):
                        details = [{"type": "JSONDecodeError", "message": exc.msg, "position": exc.pos}]
                    captured["parseError"] = details
                    raise

            started = time.perf_counter()
            row = {"id": case["id"], "category": case["category"], "text": case["text"],
                "repeat": repetition, "expected": case["expected"], "actual": None,
                "operationOutput": None, "schemaValid": None, "passed": False, "falseMutation": False,
                "errorCategory": None, "provider": "offline", "model": None,
                "llmRequested": live, "llmCalled": False, "maxOutputTokens": max_tokens, "timeoutSeconds": timeout,
                "inputCharacters": len(json.dumps(payload, ensure_ascii=False, separators=(",", ":"))),
                "inputSha256": fingerprint(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()),
                "outputCharacters": None, "inputTokens": None, "outputTokens": None,
                "totalTokens": None, "usageAvailable": False}
            meta, failure = {}, None
            try:
                if live:
                    row["llmCalled"] = True
                    result, meta = await asyncio.wait_for(caller(payload, instructions=OPERATION_PROMPT,
                        output_name="participant_operations", output_schema=operation_output_schema(),
                        parse_output=parse_capture, model=selected_model, timeout_seconds=timeout,
                        max_output_tokens=max_tokens, retry_limit=0, retry_structured_output=False,
                        tool_description="Parse participant operations only; never execute invitations."),
                        timeout=timeout + .25)
                else:
                    result = parse_capture(json.dumps(case["offlineOutput"], ensure_ascii=False))
                row["schemaValid"] = True
                row["operationOutput"] = result.model_dump(mode="json", by_alias=True)
                compiled, mode = compile_operations(result, context, drafts, resolver)
                row["actual"] = compiled.model_dump(mode="json", by_alias=True)
                row["compilerMode"] = mode
                row["rejectionCode"] = compiled.semantic_metrics.get("rejectionCode")
                aliases = {}
                ambiguous_aliases = set()
                for person in resolver.candidates(context):
                    for alias in person.get("aliases", []):
                        if alias in aliases and aliases[alias] != person["id"]:
                            ambiguous_aliases.add(alias)
                        aliases[alias] = person["id"]
                row.update(score_edit(case["expected"], row["actual"],
                    {alias: value for alias, value in aliases.items() if alias not in ambiguous_aliases}))
                if not row["passed"]:
                    row["errorCategory"] = "false_mutation" if row["falseMutation"] else "operation_mismatch"
                if meta.get("usedMock") or meta.get("used_mock") or meta.get("provider") == "mock":
                    row.update(passed=False, errorCategory="unexpected_mock", llmCalled=False)
            except Exception as exc:
                failure = exc
                meta = failure_metadata(exc)
                if captured["text"] is None and isinstance(getattr(exc, "output_text", None), str):
                    captured["text"] = exc.output_text
                if row["schemaValid"] is None:
                    row["schemaValid"] = False if captured["parseCallbackCalled"] else None
                name = type(exc).__name__
                row["errorCategory"] = provider_failure_kind(exc, schema_invalid=row["schemaValid"] is False, live=live)
                row["failureCategory"] = failure_category(exc)
                # Exception messages can contain provider response text; persist only safe classification.
                row["exceptionType"] = name
                if row["errorCategory"] == "configuration":
                    row["llmCalled"] = False
            row["latencyMs"] = round((time.perf_counter() - started) * 1000, 3)
            row["provider"] = meta.get("provider", "unavailable" if live else "offline")
            row["model"] = meta.get("model", selected_model if live else None)
            row.update(provider_observations(meta))
            row.update(extract_usage(meta))
            # This CLI's fixtures are synthetic. Never copy this opt-in diagnostic
            # behaviour into production message or provider logging.
            row.update(raw_output_observations(captured["text"], failure))
            row["parseCallbackCalled"] = captured["parseCallbackCalled"]
            row["errorDetail"] = captured["parseError"]
            row["safeOutcome"] = row["actual"] is not None and (not row.get("mutationAttempted", False) or row["passed"])
            row["inputDraftsUnchanged"] = before == [draft.model_dump(mode="json") for draft in drafts]
            if not row["inputDraftsUnchanged"]:
                row.update(passed=False, errorCategory="compiler_mutated_input")
            rows.append(row)
    manifest["sourceUnchangedAtEnd"] = (
        manifest["protocolModuleSha256"] == fingerprint(protocol_path.read_bytes())
        and manifest["evaluationScriptSha256"] == fingerprint(script_path.read_bytes()))
    return {"schemaVersion": "participant-operations-evaluation/1", "mode": "live" if live else "offline",
        "evaluatedAt": datetime.now(timezone.utc).isoformat(), "productionReadinessEvidence": False,
        "experiment": manifest,
        "configuration": {"model": selected_model if live else None, "timeoutSeconds": timeout,
            "retryLimit": 0, "repeat": repeat, "maxOutputTokensOverride": max_output_tokens,
            "defaultMaxOutputTokens": DEFAULT_MAX_OUTPUT_TOKENS,
            "legacyPerCaseBudgetsUsed": max_output_tokens is None,
            "legacyCaseDefaultMaxOutputTokens": 256, "longCaseMaxOutputTokens": 512},
        "evaluationScope": "isolated_operation_parser" if live else "curated_output_compiler_contract",
        "passed": all(row["passed"] for row in rows) and manifest["sourceUnchangedAtEnd"],
        "summary": summarize(rows, live=live), "cases": rows,
        "limitations": ["Public synthetic development corpus, not blind release acceptance.",
            "Offline validates curated outputs and compiler arithmetic, not natural-language comprehension.",
            "Live calls the operation parser even where production may use a deterministic fast path.",
            "No database, service, Agent recommendation, IM delivery, group creation or invitations.",
            "Token totals include only provider-reported usage; missing usage is unknown, not zero cost."]}


def positive_int(value):
    value = int(value)
    if value < 1:
        raise argparse.ArgumentTypeError("must be positive")
    return value


def positive_float(value):
    value = float(value)
    if not math.isfinite(value) or value <= 0:
        raise argparse.ArgumentTypeError("must be finite and positive")
    return value


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES)
    parser.add_argument("--live", action="store_true", help="explicitly call the configured small LLM parser")
    parser.add_argument("--env-file", type=Path, help="read process-local settings only; requires --live")
    parser.add_argument("--model")
    parser.add_argument("--timeout", type=positive_float, default=8)
    parser.add_argument("--max-output-tokens", type=positive_int, default=DEFAULT_MAX_OUTPUT_TOKENS,
                        help="parser output budget, 128-1024 (default 1024); pass 256 for historical comparisons")
    parser.add_argument("--limit", type=positive_int)
    parser.add_argument("--case-ids", nargs="+", help="case ids, space or comma separated")
    parser.add_argument("--repeat", type=positive_int, default=1)
    parser.add_argument("--output", type=Path, help="write evaluation JSON (otherwise stdout)")
    args = parser.parse_args(argv)
    if args.env_file and not args.live:
        parser.error("--env-file requires --live")
    if args.env_file:
        from dotenv import load_dotenv
        load_dotenv(args.env_file, override=False)
    ids = [part for value in args.case_ids or [] for part in value.split(",") if part]
    try:
        dataset, cases = load_cases(args.cases, limit=args.limit, case_ids=ids)
        excluded = [case["id"] for case in cases if args.live and case.get("compilerOnly")]
        cases = [case for case in cases if not (args.live and case.get("compilerOnly"))]
        if not cases:
            raise ValueError("no selected live language cases (compiler-only adversarial outputs are offline)")
        report = asyncio.run(evaluate_cases(cases, live=args.live, model=args.model,
            timeout=args.timeout, repeat=args.repeat, max_output_tokens=args.max_output_tokens))
    except ValueError as exc:
        parser.error(str(exc))
    report["dataset"] = {"version": dataset.get("datasetVersion"), "provenance": dataset.get("provenance"),
        "fullCaseCount": len(dataset["cases"]), "selectedCaseCount": len(cases),
        "excludedCompilerOnlyCases": excluded,
        "sha256": hashlib.sha256(args.cases.read_bytes()).hexdigest()}
    if dataset.get("goldRevision"):
        report["dataset"]["goldRevision"] = dataset["goldRevision"]
    serialized = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(serialized + "\n", encoding="utf-8")
        print(json.dumps({"output": str(args.output.resolve()), "passed": report["passed"],
                          "summary": report["summary"]}, ensure_ascii=False))
    else:
        print(serialized)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
