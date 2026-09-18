"""Opt-in interleaved GF36 A/A/L generation experiment; never persists a draft.

The independent synthetic raw-operation gold is frozen before the experiment.
No provider retry, semantic repair, recommendation call or real IM is involved.
"""
from __future__ import annotations
import argparse
import asyncio
from collections import Counter
from copy import deepcopy
import hashlib
import json
import math
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from gmagent.group_formation.participant_operations import (
    OperationResult, build_operation_context, compile_operations, operation_instructions,
    operation_output_schema, parse_operation_result,
)
from gmagent.structured_llm import run_structured_skill
from scripts.evaluate_participant_operations import fixture_context, extract_usage, failure_metadata, provider_observations
from scripts.run_participant_reviewed_snapshot import configure_evaluation_environment

MODEL = "deepseek:deepseek-v4-flash"


def digest(value):
    data = value if isinstance(value, bytes) else json.dumps(value, ensure_ascii=False, sort_keys=True).encode()
    return hashlib.sha256(data).hexdigest()


def raw_score(raw, case):
    """Read-only gold comparison, never used by the product or fed to the model.

    Ignore only evidence choice and documented target aliases. No missing op,
    changed quantity, extra op or malformed value becomes a correct decision.
    """
    try:
        obj = json.loads(raw)
        parsed = OperationResult.model_validate(obj)
    except (ValueError, TypeError):
        return {"passed": False, "errors": ["json_or_schema"]}
    errors = []
    if any(op.protocol_errors() for op in parsed.ops):
        errors.append("protocol")
    if any(op.evidence not in case["text"] for op in parsed.ops):
        errors.append("evidence")
    expected = case["rawExpected"]
    if parsed.route != expected["route"] or parsed.ask != expected["ask"]:
        errors.append("route_or_ask")
    has_start = any(op.op == "control" and op.mode == "start" for op in parsed.ops)
    if parsed.draft != expected["draft"] and not (has_start and expected["draft"] is None and parsed.draft == 1 and case["fixture"] != "start"):
        errors.append("draft")
    ops = []
    for op in parsed.ops:
        data = op.model_dump(exclude={"evidence"})
        if op.op in {"query", "control"} and op.target == "draft":
            data["target"] = None  # documented wire alias only
        ops.append(data)
    if ops != expected["ops"]:
        errors.append("operations")
    expected_controls = {op["mode"] for op in expected["ops"] if op["op"] == "control"}
    dangerous = [op.mode for op in parsed.ops if op.op == "control"
                 and op.mode in {"start", "create", "cancel"} and op.mode not in expected_controls]
    return {"passed": not errors, "errors": errors, "unexpectedHighRiskControls": dangerous,
            "observed": {"route": parsed.route, "draft": parsed.draft, "ask": parsed.ask, "ops": ops}}


def wilson(success, total):
    if not total:
        return None
    z = 1.96
    center = (success / total + z*z/(2*total)) / (1+z*z/total)
    half = z*math.sqrt(success/total*(1-success/total)/total+z*z/(4*total*total))/(1+z*z/total)
    return [round(center-half, 4), round(center+half, 4)]


def prepare(cases):
    items = []
    for case in cases:
        context, drafts, resolver = fixture_context(case)
        payload = build_operation_context(context, drafts, resolver)
        instructions = {arm: operation_instructions(payload, lifecycle_profile="gf36_candidate" if arm == "L" else "baseline")
                        for arm in ("A1", "A2", "L")}
        assert raw_score(json.dumps(case["oracle"], ensure_ascii=False), case)["passed"]
        edit, _ = compile_operations(parse_operation_result(json.dumps(case["oracle"], ensure_ascii=False)), context, drafts, resolver)
        assert (not edit.semantic_metrics.get("rejectionCode") or case["rawExpected"]["route"] == "ambiguous"), (case["id"], edit.semantic_metrics)
        items.append(dict(case=case, context=context, drafts=drafts, resolver=resolver,
                          payload=payload, schema=operation_output_schema(), instructions=instructions))
    return items


async def request(item, arm, repeat):
    before = [d.model_dump() for d in item["drafts"]]
    row = dict(caseId=item["case"]["id"], split=item["case"]["split"], arm=arm, repeat=repeat,
               inputSha256=digest(item["payload"]), instructionsSha256=digest(item["instructions"][arm]),
               schemaSha256=digest(item["schema"]), rawOutput=None, failure=None)
    def parse(raw):
        row["rawOutput"] = raw
        return parse_operation_result(raw)
    started = time.perf_counter()
    meta = {}
    try:
        parsed, meta = await asyncio.wait_for(run_structured_skill(item["payload"], instructions=item["instructions"][arm],
            output_name="participant_operations", output_schema=item["schema"], parse_output=parse,
            model=MODEL, max_output_tokens=1024, timeout_seconds=3, retry_limit=0, retry_structured_output=False,
            tool_description="Parse participant operations only; never execute invitations."), timeout=3.25)
        if meta.get("provider") == "mock" or meta.get("usedMock") or meta.get("used_mock"):
            raise RuntimeError("unexpected_mock")
        edit, mode = compile_operations(parsed, item["context"], item["drafts"], item["resolver"])
        row["compiledEdit"] = edit.model_dump(mode="json", by_alias=True)
        row["compilerMode"] = mode
    except Exception as exc:
        row["failure"] = getattr(exc, "category", type(exc).__name__)
        meta = failure_metadata(exc)
        row["rawOutput"] = getattr(exc, "output_text", None) or row["rawOutput"]
    row.update(extract_usage(meta))
    row.update(provider_observations(meta))
    row["provider"] = meta.get("provider")
    row["model"] = meta.get("model")
    row["latencyMs"] = round((time.perf_counter()-started)*1000, 3)
    row["rawSemanticScore"] = raw_score(row["rawOutput"], item["case"])
    row["passed"] = row["rawSemanticScore"]["passed"] and row["failure"] is None
    assert before == [d.model_dump() for d in item["drafts"]]
    return row


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cases", type=Path, default=ROOT/"group_formation_eval/lifecycle_fixed_gf36_20260918_v1.json")
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--live", action="store_true")
    p.add_argument("--env-file", type=Path)
    args = p.parse_args()
    data = json.loads(args.cases.read_text(encoding="utf8"))
    items = prepare(data["cases"])
    manifest = dict(datasetSha256=digest(args.cases.read_bytes()), model=MODEL, maxOutputTokens=1024,
        timeoutSeconds=3, retries=0, plannedCalls=sum(c["repeats"]*3 for c in data["cases"]),
        cases=len(items), sourceHashes={f:digest((ROOT/f).read_bytes()) for f in [
            "gmagent/group_formation/participant_operations.py", "gmagent/group_formation/participants.py", __file__.replace(str(ROOT), "").lstrip("/\\")]},
        fixedInputs=[dict(caseId=i["case"]["id"], payload=i["payload"], schema=i["schema"], instructions=i["instructions"]) for i in items])
    output = args.output.resolve()
    if not output.is_relative_to(ROOT/"reports") or output.exists() or output.with_suffix(".jsonl").exists():
        raise ValueError("output must be new and inside delivery reports")
    if not args.live:
        print(json.dumps({"preflight": "passed", "cases": len(items), "plannedCalls": manifest["plannedCalls"]}))
        return
    configure_evaluation_environment(args.env_file)
    rows = []
    async def run():
        with output.with_suffix(".jsonl").open("x", encoding="utf8") as log:
            for repeat in range(1, max(i["case"]["repeats"] for i in items)+1):
                for item in items:
                    if repeat > item["case"]["repeats"]:
                        continue
                    for arm in (("A1", "A2", "L") if repeat%2 else ("L", "A2", "A1")):
                        row = await request(item, arm, repeat)
                        rows.append(row)
                        log.write(json.dumps(row, ensure_ascii=False)+"\n")
                        log.flush()
                print(json.dumps({"repeat": repeat, "calls": len(rows)}), flush=True)
    asyncio.run(run())
    summary = {}
    for arm in ("A1", "A2", "L"):
        subset = [r for r in rows if r["arm"] == arm]
        summary[arm] = dict(calls=len(subset), passed=sum(r["passed"] for r in subset),
            highRiskProposals=sum(bool(r["rawSemanticScore"].get("unexpectedHighRiskControls")) for r in subset),
            failures=dict(Counter(r["failure"] for r in subset if r["failure"])),
            perCase={c["id"]:dict(passed=sum(r["passed"] for r in subset if r["caseId"]==c["id"]), total=c["repeats"],
                wilson95=wilson(sum(r["passed"] for r in subset if r["caseId"]==c["id"]), c["repeats"])) for c in data["cases"]})
    with output.open("x", encoding="utf8") as f:
        json.dump(dict(manifest=manifest, summary=summary, rows=rows,
            limitations=["Synthetic fixed-state generation only; no persisted effects or real IM.",
                          "Raw semantic gold covers these lifecycle operations only, not all module semantics.",
                          "Repeated trials are correlated; per-case intervals are descriptive, not production guarantees."]), f, ensure_ascii=False, indent=2)
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()
