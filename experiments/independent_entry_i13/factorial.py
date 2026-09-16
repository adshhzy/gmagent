"""Three archived requests x old/new facts x old/new prompt; no runtime effects."""
import argparse
import asyncio
from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

from .profile import ROOT, sources, checked, digest, file_hash, read, save, sealed, source_manifest
from experiments.independent_entry_i11.common import SOURCE, append, focus
from experiments.independent_entry_i11.budget import DiagnosticCircuit
from audit_n123_transport import rows, validate_raw

ENDPOINT = "https://api.deepseek.com/beta/chat/completions"
SEEDS = (("queued_first_update", "c01", 1), ("queued_repeated_update", "c13", 2),
         ("running_update", "c06", 0))
VARIANTS = ("F12_P12", "F13_P12", "F12_P13", "F13_P13")


def seed_request(directory, turn):
    effects = rows(directory / "message_effects.jsonl")
    effect = effects[turn]
    candidates = [row for row in rows(directory / "transport_raw_io.jsonl")
        if effect["first_request_sequence"] <= row["sequence"] <= effect["last_request_sequence"]
        and "action_arbiter" in str(row["request"].get("tool_choice"))]
    first = candidates[0]  # Fixed first attempt; never select a better response or retry.
    calls = effect["snapshot_after_ingest_before_fixture_human_action"]["llm_calls"]
    call = next(call for call in calls if call["message_id"] == effect["runtime_message_id"])
    return deepcopy(first["request"]), call["observation"], first["sequence"], effect["runtime_message_id"]


def variants(request, observation_data):
    from gmagent.intent_v65.contracts import SemanticObservation
    from gmagent.intent_v65.action_arbiter_prompt_v65 import ACTION_ARBITER_V69_INSTRUCTIONS
    from gmagent.lifecycle_contract.facts import attach_lifecycle_facts
    from gmagent.lifecycle_contract.prompt import lifecycle_instructions
    from gmagent.prompt_cache import serialize_prompt_payload
    observation = SemanticObservation.model_validate(observation_data)
    payload = json.loads(request["messages"][-1]["content"])
    with patch.dict(os.environ, {"GM_AGENT_LIFECYCLE_CONTRACT_VERSION": "i12"}):
        old_prompt = lifecycle_instructions(ACTION_ARBITER_V69_INSTRUCTIONS, observation, payload)
    if old_prompt != request["messages"][0]["content"]:
        raise ValueError("captured_I12_prompt_no_longer_exactly_reproducible")
    with patch.dict(os.environ, {"GM_AGENT_LIFECYCLE_CONTRACT_VERSION": "i13"}):
        new_payload = attach_lifecycle_facts(payload, observation)
        new_prompt = lifecycle_instructions(ACTION_ARBITER_V69_INSTRUCTIONS, observation, new_payload)
    old_other, new_other = deepcopy(payload), deepcopy(new_payload)
    for value in (old_other, new_other):
        value["trusted_action_facts"].pop("lifecycle_contract", None)
    if old_other != new_other or payload == new_payload or old_prompt == new_prompt:
        raise ValueError("factorial_facts_scope_not_exact_or_factor_unchanged")
    result = {}
    for label in VARIANTS:
        body = deepcopy(request)
        if label.startswith("F13"):
            body["messages"][-1]["content"] = serialize_prompt_payload(new_payload)
        if label.endswith("P13"):
            body["messages"][0]["content"] = new_prompt
        result[label] = body
    return result


def prepare(path, output):
    runtime = source_manifest(ROOT)
    if runtime["status"]:
        raise ValueError("freeze_runtime_before_plan")
    if output.exists() and any(output.iterdir()):
        raise ValueError("fresh_output_required")
    cases, source_hashes = [], sources()
    for cid, short, turn in SEEDS:
        directory = ROOT / "eval_i12_20260916/main19/I12_PC1" / short
        for filename in ("message_effects.jsonl", "transport_raw_io.jsonl", "run_receipt.json"):
            source_hashes[str(directory / filename)] = file_hash(directory / filename)
        request, observation, sequence, message_id = seed_request(directory, turn)
        requests = variants(request, observation)
        cases.append({"id": cid, "source": str(directory), "turn_index": turn,
            "source_sequence": sequence, "message_id": message_id, "original_request_sha256": digest(request),
            "requests": requests, "request_hashes": {key: digest(value) for key, value in requests.items()},
            "schema_sha256": digest(request["tools"]), "observation_sha256": digest(observation),
            "review": "Review actual interaction, repeated confirmation, status truth and missing obligations; no keyword or schema-valid semantic pass."})
    result = sealed({"schema": "independent-entry-i13-factorial.1", "created_at": datetime.now(timezone.utc).isoformat(),
        "runtime": runtime, "source_hashes": source_hashes, "cases": cases,
        "schedule": [{"case_id": case["id"], "variant": version} for index, case in enumerate(cases)
            for version in (VARIANTS if index % 2 == 0 else tuple(reversed(VARIANTS)))],
        "maximum_posts": 16, "maximum_tokens": 200000, "planned_posts": 12, "repeats": 1,
        "output": str(output.resolve()), "endpoint": ENDPOINT, "paid_calls_in_prepare": 0,
        "scope": "Replays complete captured provider request, not full internal runtime. Only lifecycle_contract facts and system instruction vary; schema, output cap, directory, observation, prior replies and all other context held fixed. New I13 history retrieval/obligation fixes are NOT tested by this diagnostic.",
        "cross_cells": "F12_P13 and F13_P12 intentionally mix contract shapes; their conflict is diagnostic evidence, not deployment configurations.",
        "acceptance": "No runtime state effects or PC1 normalization. Archive raw schema outcome and response verbatim, then code-assistant semantic review. All 12 first attempts run despite model invalidity; network/provider/source/budget failure hard-stops without automatic retry."})
    save(path, result, exclusive=True)
    return result


def validate(path):
    plan = checked(path)
    if (plan["maximum_posts"], plan["maximum_tokens"], plan["planned_posts"]) != (16, 200000, 12):
        raise ValueError("factorial_budget_changed")
    if source_manifest(ROOT) != plan["runtime"]:
        raise ValueError("factorial_runtime_changed")
    for path, sha in plan["source_hashes"].items():
        if file_hash(Path(path)) != sha:
            raise ValueError("factorial_source_changed:" + path)
    wanted = {(cid, version) for cid, _, _ in SEEDS for version in VARIANTS}
    actual = [(row["case_id"], row["variant"]) for row in plan["schedule"]]
    if len(actual) != 12 or set(actual) != wanted:
        raise ValueError("factorial_schedule_changed")
    for case in plan["cases"]:
        for variant, body in case["requests"].items():
            if digest(body) != case["request_hashes"][variant] or digest(body["tools"]) != case["schema_sha256"]:
                raise ValueError("registered_request_changed")
    return plan


async def run(args):
    import httpx
    plan = validate(args.plan)
    if not args.paid_authorized:
        raise ValueError("paid_authorization_required")
    output = Path(plan["output"])
    if output.exists():
        raise FileExistsError("no_factorial_rerun_or_uncertain_resume")
    output.mkdir(parents=True)
    sys.path.insert(0, str(SOURCE / "scripts"))
    from calibration_run import configure
    configure(args.env_file, "V696")
    focus.MAX_REQUESTS, focus.MAX_TOKENS = plan["maximum_posts"], plan["maximum_tokens"]
    circuit = DiagnosticCircuit(output / "budget.json", output,
        run_id="I13_FACTORIAL_" + plan["sha256"][:12], bundle_sha256=plan["sha256"])
    save(output / "plan_ref.json", {"sha256": plan["sha256"], "path": str(args.plan.resolve())}, exclusive=True)
    save(output / "runtime_before.json", source_manifest(ROOT), exclusive=True)
    results, complete = [], False
    try:
        async with httpx.AsyncClient(timeout=55, trust_env=False) as client:
            for row in plan["schedule"]:
                validate(args.plan)
                case = next(case for case in plan["cases"] if case["id"] == row["case_id"])
                request = client.build_request("POST", ENDPOINT, json=case["requests"][row["variant"]],
                    headers={"Authorization": "Bearer " + os.environ["DEEPSEEK_API_KEY"]})
                response = await circuit.send(httpx.AsyncClient.send, client, request)
                raw = rows(output / "transport_raw_io.jsonl")[-1]
                status, error, paths = validate_raw(raw)
                result = {**row, "sequence": raw["sequence"], "http_status": response.status_code,
                    "raw_structure": status, "error": error, "error_paths": paths,
                    "semantic_review": "pending_not_automatic_pass", "business_effects": 0}
                results.append(result)
                append(output / "outcomes.jsonl", result)
                print(json.dumps(result, ensure_ascii=False), flush=True)
                if circuit.state["stop_reason"]:
                    return 20
        validate(args.plan)
        complete = True
        return 0
    finally:
        save(output / "runtime_after.json", source_manifest(ROOT), exclusive=True)
        save(output / "result.json", sealed({"plan_sha256": plan["sha256"], "results": results,
            "complete": complete and len(results) == 12 and not circuit.state["stop_reason"], "ledger": circuit.state,
            "raw_source_sha256": {p.name: file_hash(p) for p in output.glob("*.jsonl")}}), exclusive=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "run"))
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--env-file", type=Path, default=Path("D:/dev/MAOS/gmagent/.env"))
    parser.add_argument("--paid-authorized", action="store_true")
    args = parser.parse_args()
    if args.command == "prepare":
        if not args.output:
            parser.error("prepare requires --output")
        print(prepare(args.plan, args.output)["sha256"])
    else:
        raise SystemExit(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
