"""Offline same-response/same-captured-schema parser counterfactual; no LLM calls."""
from __future__ import annotations

import argparse
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from jsonschema import Draft202012Validator
from gmagent.intent_v65.schema_validation import validate_schema_data
from gmagent.intent_v65.semantic_wire_runtime import SemanticWireRuntime
from gmagent.intent_v65.semantic_wire_v69 import parse_sparse_semantic_output
from gmagent.oneshot_entry.wire import EntryWire


ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "evaluation_runs_narrow_protocol_focus_20260915"
STATE_FIELDS = ("title", "status", "revision", "objective", "deliverable", "scope", "owner",
    "participants", "deadline", "constraints", "dependencies", "required_capabilities",
    "dispatch_ready", "source_task_revision", "execution_status")


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def rows(path):
    return [json.loads(x) for x in path.read_text(encoding="utf-8-sig").splitlines() if x.strip()]


def digest(value):
    return hashlib.sha256((value if isinstance(value, str) else
        json.dumps(value, ensure_ascii=False, sort_keys=True)).encode()).hexdigest()


def regular_schema(schema):
    schema = deepcopy(schema)
    item = schema["properties"]["message_results"]["items"]
    if "anyOf" in item:
        schema["properties"]["message_results"]["items"] = item["anyOf"][0]
    return schema


def parser_payload(request):
    # The recorded provider view retains all parser-read work/evidence objects.
    # Restore only the exact message ID mirror omitted for token compression;
    # use the CAPTURED Schema, never regenerate identities from a new state.
    payload = json.loads(request["messages"][-1]["content"])
    for message in payload["messages"]:
        message["message_id"] = message["current_message"]["id"]
    return payload


def parsed(call):
    try:
        batch = call()
        if hasattr(batch, "batch"):
            requests, batch = batch.requests, batch.batch
        else:
            requests = {}
        return {"accepted": not batch.invalid_message_results,
            "valid_count": len(batch.message_results), "requests": requests,
            "invalid": [{k: v.get(k) for k in ("category", "error")} for v in batch.invalid_message_results],
            "observations": [v.model_dump(mode="json") for v in batch.message_results]}
    except (ValueError, KeyError, TypeError) as exc:
        return {"accepted": False, "exception": type(exc).__name__, "error": str(exc)[:1000]}


def replay(record):
    request = record["request"]
    selected = request.get("tool_choice", {}).get("function", {}).get("name", "")
    if not any(s in selected for s in ("semantic_observation", "observer_narrow")):
        return None
    tools = record.get("response", {}).get("choices", [])
    if len(tools) != 1:
        return None
    calls = tools[0].get("message", {}).get("tool_calls", [])
    if len(calls) != 1 or not isinstance(calls[0].get("function", {}).get("arguments"), str):
        return None
    raw = calls[0]["function"]["arguments"]
    schema = request["tools"][0]["function"]["parameters"]
    domain_schema, payload = regular_schema(schema), parser_payload(request)
    legacy = lambda: parse_sparse_semantic_output(raw, payload, domain_schema)
    wire = EntryWire.__new__(EntryWire)
    wire.payload, wire.schema = payload, schema
    wire.agents = {str(a["id"]): a for a in payload.get("group_directory", [])
        if a.get("actor_type") == "agent" and a.get("id") and a.get("capability_ids")}
    wire.legacy = SemanticWireRuntime("6.9", domain_schema, "", "captured", None, payload, payload)

    def strict_regular():
        validate_schema_data(json.loads(raw), domain_schema, error_prefix="captured_regular_schema")
        return legacy()

    try:
        data = json.loads(raw)
    except ValueError:
        data = None
    native = bool(isinstance(data, dict) and any("new_one_shot" in m for m in data.get("message_results", [])))
    old = parsed(legacy) if not native else {"not_applicable": "new branch absent from old contract"}
    strict = parsed(lambda: wire.parse(raw)) if "observer_narrow" in selected else parsed(strict_regular)
    errors = []
    if data is not None and not native:
        errors = [{"path": "/".join(map(str, e.absolute_path)), "message": e.message[:400]}
                  for e in Draft202012Validator(domain_schema).iter_errors(data)]
    return {"sequence": record["sequence"], "tool": selected, "raw_sha256": digest(raw),
        "schema_sha256": digest(schema), "regular_schema_sha256": digest(domain_schema),
        "message_id": payload["messages"][0]["message_id"], "branch": "new_one_shot" if native else "regular",
        "raw": data, "legacy": old, "strict": strict, "raw_schema_errors": errors,
        "legacy_accepts_strict_rejects": bool(old.get("accepted") and not strict.get("accepted"))}


def work_state(row):
    snapshot = row.get("snapshot_after_ingest_before_fixture_human_action") or {}
    return {k: sorted([{f: item.get(f) for f in STATE_FIELDS if f in item}
                      for item in snapshot.get(k, [])], key=lambda v: json.dumps(v, sort_keys=True))
            for k in ("tasks", "candidates", "agent_tasks")}


def shape(state):
    return {k: sorted(v.get("status") or "" for v in values) for k, values in state.items()}


def short(result):
    return {k: v for k, v in result.items() if k not in ("observations", "requests")}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "reports/N123_CAUSAL_OBSERVER.json")
    args = parser.parse_args()
    bundle = read(ROOT / "reports/NARROW_N123_PROTOCOL_20260915_bundle.json")
    ids = bundle["calibration"]["layers"]["full95"]["case_ids"]
    directories = {arm: {read(p / "input.json")["case"]["id"]: p for p in (DATA / arm).iterdir()
                        if p.is_dir() and (p / "input.json").exists()} for arm in ("OFF", "N1")}
    output = {"kind": "offline_parser_counterfactual", "paid_calls": 0,
        "method": "Same recorded raw output, captured per-request dynamic Schema and work/evidence context; restore exact current_message.id mirror only. Strict EntryWire.parse for initial N1; strict schema then original parse for recovery/OFF counterfactual. No generated replacement output or state replay.",
        "limits": "Acceptance is structural, not semantic correctness. Whole-run arm differences after first diverging state are confounded; string differences alone are not quality regressions. This does not measure causal LLM effect of prompt vs anyOf without model ablation.",
        "runtime_source_hashes": {f: hashlib.sha256((ROOT/f).read_bytes()).hexdigest() for f in (
            "gmagent/oneshot_entry/wire.py", "gmagent/oneshot_entry/prompt.py",
            "gmagent/oneshot_entry/recovery.py", "gmagent/intent_v65/semantic_wire_v69.py")},
        "cases": [], "c11_details": [], "summary": {}}
    totals = {a: {"observer_responses": 0, "raw_schema_invalid": 0,
        "legacy_accepts_strict_rejects": 0, "new_one_shot": 0} for a in ("OFF", "N1")}
    for cid in ids:
        case = bundle["cases"][cid]
        arms, traces = {}, {}
        for arm in ("OFF", "N1"):
            path = directories[arm][cid]
            effects = rows(path / "message_effects.jsonl")
            captures = rows(path / "transport_raw_io.jsonl")
            trace = [r for r in (replay(c) for c in captures) if r is not None]
            traces[arm] = trace
            for r in trace:
                totals[arm]["observer_responses"] += 1
                totals[arm]["raw_schema_invalid"] += bool(r["raw_schema_errors"])
                totals[arm]["legacy_accepts_strict_rejects"] += r["legacy_accepts_strict_rejects"]
                totals[arm]["new_one_shot"] += r["branch"] == "new_one_shot"
            turns = []
            for index, effect in enumerate(effects):
                samples = [r for r in trace if r["message_id"] == effect["runtime_message_id"]]
                turns.append({"source_message_id": case["messages"][index]["id"],
                    "text": case["messages"][index]["text"], "state": work_state(effect),
                    "public": [{k: p.get(k) for k in ("action", "external_action", "message_draft")}
                               for p in effect["public_actions_this_message"]],
                    "branches": [r["branch"] for r in samples],
                    "attempts": [{"sequence": r["sequence"], "legacy": short(r["legacy"]),
                        "strict": short(r["strict"]), "raw_schema_errors": r["raw_schema_errors"]} for r in samples]})
                if cid == "medium_production_chat_two_tasks_one_breath" and turns[-1]["source_message_id"] in ("ptb_002", "ptb_003", "ptb_005"):
                    output["c11_details"].append({"arm": arm, "source_message_id": turns[-1]["source_message_id"],
                        "artifact": str(path / "transport_raw_io.jsonl"), "state_after": turns[-1]["state"],
                        "requests": samples})
            arms[arm] = turns
        diff = {"case_id": cid, "new_one_shot_turns": [r for r in arms["N1"] if "new_one_shot" in r["branches"]],
            "first_state_shape_difference": None, "first_state_content_difference": None,
            "parser_discrepancies": {a: [{"message": r["source_message_id"], "attempts": r["attempts"]}
                for r in turns if any(x["legacy"].get("accepted") and not x["strict"].get("accepted") for x in r["attempts"])]
                for a, turns in arms.items()}}
        for off, new in zip(arms["OFF"], arms["N1"], strict=True):
            for key, fn in (("first_state_shape_difference", shape), ("first_state_content_difference", lambda x: x)):
                if diff[key] is None and fn(off["state"]) != fn(new["state"]):
                    diff[key] = {"source_message_id": new["source_message_id"], "text": new["text"], "OFF": off, "N1": new}
        first_requests = [rows(directories[a][cid]/"transport_raw_io.jsonl")[0]["request"] for a in ("OFF", "N1")]
        old, new = first_requests
        n_prompt = new["messages"][0]["content"]
        embedded = n_prompt.split("<regular_observation>\n",1)[-1].split("\n</regular_observation>",1)[0]
        diff["initial_same_state_request_comparison"] = {
            "provider_payload_equal": old["messages"][-1]["content"] == new["messages"][-1]["content"],
            "embedded_original_prompt_equal": embedded == old["messages"][0]["content"],
            "regular_schema_equal": regular_schema(old["tools"][0]["function"]["parameters"]) == regular_schema(new["tools"][0]["function"]["parameters"]),
            "OFF_prompt_chars": len(old["messages"][0]["content"]), "N1_prompt_chars": len(n_prompt)}
        output["cases"].append(diff)
    output["summary"] = totals
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(output, stream, ensure_ascii=False, indent=2)
    print(json.dumps({"report": str(args.output), "summary": totals}, ensure_ascii=False))


if __name__ == "__main__":
    main()
