"""GF37 fixed-state, interleaved generation experiment (offline by default).

Identity comparison binds only explicit current-directory aliases; it never
changes the proposal submitted to the compiler. Original golds stay read-only.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from copy import deepcopy
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from gmagent.group_formation.participant_operations import (
    build_operation_context, compile_operations, operation_instructions,
    operation_output_schema, parse_operation_result,
)
from gmagent.structured_llm import run_structured_skill
from scripts.evaluate_participant_lifecycle_fixed import digest, raw_score, wilson
from scripts.evaluate_participant_operations import fixture_context, extract_usage, failure_metadata, provider_observations
from scripts.run_participant_reviewed_snapshot import configure_evaluation_environment

MODEL = "deepseek:deepseek-v4-flash"
PROFILES = {"A1": "baseline", "A2": "baseline", "C": "control_v1", "M": "members_v1", "CM": "decisions_v1", "S": "baseline"}


def identity_operations(ops, item):
    """Read-only current-identity comparison, not semantic normalization."""
    result = deepcopy(ops)
    projection = {p["ref"]: p["name"] for p in item["payload"]["people"]}
    for op in result:
        if op["op"] != "members" or not isinstance(op["value"], list):
            continue
        if op["target"] in {None, "members"}:
            op["target"] = "human"  # documented subject aliases
        bound = []
        for value in op["value"]:
            if not isinstance(value, str):
                bound.append(value)
                continue
            alias = projection.get(value, value).lstrip("@")
            found = [p for p in item["resolver"].candidates(item["context"]) if alias in p["aliases"]]
            bound.append({"directoryId": str(found[0]["id"])} if len(found) == 1 else value)
        op["value"] = (sorted(bound, key=lambda v: json.dumps(v, ensure_ascii=False, sort_keys=True))
            if op["mode"] in {"add", "remove", "keep", "preserve"} else bound)
    return result


def score(raw, item):
    result = raw_score(raw, item["case"])
    observed = result.get("observed")
    if observed:
        expected = item["case"]["rawExpected"]["ops"]
        if identity_operations(observed["ops"], item) == identity_operations(expected, item):
            result["errors"] = [e for e in result["errors"] if e != "operations"]
        def destructive_counts(ops):
            return Counter(json.dumps(o, sort_keys=True, ensure_ascii=False) for o in identity_operations(ops, item)
                if o["op"] == "members" and o["mode"] in {"keep", "remove", "replace"})
        result["unexpectedDestructiveMembership"] = bool(destructive_counts(observed["ops"]) - destructive_counts(expected))
    result["passed"] = not result["errors"]
    return result


def prepare_case(case, arms, *, compare_self_reference=False):
    context, drafts, resolver = fixture_context(case)
    payload = build_operation_context(context, drafts, resolver)
    if not compare_self_reference:
        # Prompt-only trials retain the production baseline input contract.
        # Requester context is a separate, explicitly selected factor.
        payload.pop("requesterRef", None)
    item = dict(case=case, context=context, drafts=drafts, resolver=resolver, payload=payload,
        schema=operation_output_schema(), instructions={a: operation_instructions(payload,
            decision_profile=PROFILES[a]) for a in arms})
    item["armPayloads"] = {a: deepcopy(payload) for a in arms}
    if compare_self_reference:
        for a in arms:
            if a in {"A1", "A2"}:
                item["armPayloads"][a].pop("requesterRef", None)
    assert score(json.dumps(case["oracle"], ensure_ascii=False), item)["passed"], case["id"]
    edit, _ = compile_operations(parse_operation_result(json.dumps(case["oracle"], ensure_ascii=False)), context, drafts, resolver)
    assert not edit.semantic_metrics.get("rejectionCode") or case["rawExpected"]["route"] == "ambiguous", (case["id"], edit.semantic_metrics)
    return item


async def request(item, arm, repeat):
    before = [d.model_dump() for d in item["drafts"]]
    payload = item["armPayloads"][arm]
    row = dict(caseId=item["case"]["id"], split=item["case"].get("split", "development"), arm=arm,
        repeat=repeat, inputSha256=digest(payload), instructionsSha256=digest(item["instructions"][arm]),
        schemaSha256=digest(item["schema"]), rawOutput=None, failure=None)
    def parse(raw):
        row["rawOutput"] = raw
        return parse_operation_result(raw)
    started = time.perf_counter()
    meta = {}
    try:
        parsed, meta = await asyncio.wait_for(run_structured_skill(payload,
            instructions=item["instructions"][arm], output_name="participant_operations", output_schema=item["schema"],
            parse_output=parse, model=MODEL, max_output_tokens=1024, timeout_seconds=3,
            retry_limit=0, retry_structured_output=False,
            tool_description="Parse participant operations only; never execute invitations."), timeout=3.25)
        if meta.get("provider") == "mock" or meta.get("usedMock") or meta.get("used_mock"):
            raise RuntimeError("unexpected_mock")
        edit, mode = compile_operations(parsed, item["context"], item["drafts"], item["resolver"])
        row.update(compiledEdit=edit.model_dump(mode="json", by_alias=True), compilerMode=mode)
    except Exception as exc:
        row["failure"] = getattr(exc, "category", type(exc).__name__)
        meta = failure_metadata(exc)
        row["rawOutput"] = getattr(exc, "output_text", None) or row["rawOutput"]
    row.update(extract_usage(meta))
    row.update(provider_observations(meta))
    row.update(provider=meta.get("provider"), model=meta.get("model"),
        latencyMs=round((time.perf_counter()-started)*1000, 3), rawScore=score(row["rawOutput"], item))
    row["passed"] = row["rawScore"]["passed"] and row["failure"] is None
    assert before == [d.model_dump() for d in item["drafts"]]
    return row


def summarize(rows, items, arms):
    result = {}
    for arm in arms:
        subset = [r for r in rows if r["arm"] == arm]
        result[arm] = dict(calls=len(subset), passed=sum(r["passed"] for r in subset),
            unsafeControls=sum(bool(r["rawScore"].get("unexpectedHighRiskControls")) for r in subset),
            unsafeMembership=sum(bool(r["rawScore"].get("unexpectedDestructiveMembership")) for r in subset),
            failures=dict(Counter(r["failure"] for r in subset if r["failure"])),
            perCase={i["case"]["id"]: dict(passed=sum(r["passed"] for r in subset if r["caseId"] == i["case"]["id"]),
                total=i["repeats"], wilson95=wilson(sum(r["passed"] for r in subset if r["caseId"] == i["case"]["id"]), i["repeats"])) for i in items})
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cases", type=Path, nargs="+", required=True)
    p.add_argument("--arms", nargs="+", choices=tuple(PROFILES), default=["A1", "A2", "C", "M"])
    p.add_argument("--repeat-cap", type=int)
    p.add_argument("--compare-self-reference", action="store_true", help="A1/A2 omit only requesterRef; S retains it, all prompts identical")
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--live", action="store_true")
    p.add_argument("--env-file", type=Path)
    args = p.parse_args()
    if args.repeat_cap is not None and args.repeat_cap < 1 or len(set(args.arms)) != len(args.arms):
        p.error("positive repeat cap and unique arms required")
    if args.env_file and not args.live:
        p.error("env-file requires live")
    if args.compare_self_reference and set(args.arms) != {"A1", "A2", "S"}:
        p.error("self-reference experiment requires exactly A1 A2 S")
    data = [(f.resolve(), json.loads(f.read_text(encoding="utf8"))) for f in args.cases]
    items = [prepare_case(c, args.arms, compare_self_reference=args.compare_self_reference) for _, d in data for c in d["cases"]]
    if len({i["case"]["id"] for i in items}) != len(items):
        p.error("duplicate case IDs")
    for item in items:
        item["repeats"] = min(item["case"]["repeats"], args.repeat_cap or item["case"]["repeats"])
    output = args.output.resolve()
    if not output.is_relative_to(ROOT/"reports") or output.exists() or output.with_suffix(".jsonl").exists():
        p.error("output must be new and inside delivery reports")
    sources = ["gmagent/group_formation/participant_operations.py", "gmagent/group_formation/participant_generation_profiles.py",
        "gmagent/group_formation/participants.py", "gmagent/group_formation/participant_names.py",
        "gmagent/structured_llm.py", "gmagent/openai_compatible_chat.py",
        "scripts/evaluate_participant_lifecycle_fixed.py", "scripts/evaluate_participant_decision_profiles.py"]
    manifest = dict(schemaVersion="gf37-fixed/1", datasets=[dict(path=f.name, sha256=digest(f.read_bytes())) for f,_ in data],
        model=MODEL, maxOutputTokens=1024, timeoutSeconds=3, retries=0, concurrency=1,
        sampling={"temperature": "not_sent", "top_p": "not_sent", "seed": "not_sent", "providerDefaults": "unknown", "thinking": "disabled"},
        arms={a: PROFILES[a] for a in args.arms}, repeatCap=args.repeat_cap,
        selfReferenceComparison=args.compare_self_reference,
        comparisonPolicy="exact_identity_aliases_and_destructive_operation_diff/2",
        plannedCalls=sum(i["repeats"]*len(args.arms) for i in items),
        sourceHashes={f: digest((ROOT/f).read_bytes()) for f in sources},
        fixedInputs=[dict(case=i["case"], payload=i["payload"], armPayloads=i["armPayloads"], schema=i["schema"], instructions=i["instructions"], repeats=i["repeats"]) for i in items])
    if not args.live:
        print(json.dumps(dict(preflight="passed", cases=len(items), plannedCalls=manifest["plannedCalls"])))
        return
    configure_evaluation_environment(args.env_file)
    rows = []
    async def run():
        with output.with_suffix(".jsonl").open("x", encoding="utf8") as log:
            for repeat in range(1, max(i["repeats"] for i in items)+1):
                for index, item in enumerate(items):
                    if repeat > item["repeats"]:
                        continue
                    offset = (index+repeat-1) % len(args.arms)
                    order = args.arms[offset:] + args.arms[:offset]
                    for arm in order:
                        row = await request(item, arm, repeat)
                        rows.append(row)
                        log.write(json.dumps(row, ensure_ascii=False)+"\n")
                        log.flush()
                print(json.dumps(dict(repeat=repeat, calls=len(rows))), flush=True)
    asyncio.run(run())
    if any(digest((ROOT/f).read_bytes()) != h for f,h in manifest["sourceHashes"].items()):
        raise RuntimeError("experiment source changed; retain journal, do not treat as comparable")
    summary = summarize(rows, items, args.arms)
    with output.open("x", encoding="utf8") as f:
        json.dump(dict(manifest=manifest, summary=summary, rows=rows,
            limitations=["Fixed synthetic state, no persistence or IM; repeated trials not independent production observations.",
                "Original strict score retained except documented current-person ID binding. No postprocessing of executable proposals.",
                "Provider sampling defaults/backend fingerprint not pinned; A/A estimates observed variation, not its cause."]), f, ensure_ascii=False, indent=2)
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()
