"""Frozen-state Observer contract probe, not a conversation score or production path.

Only the selected Observer contract changes; user payload/state stays byte-identical.
24 posts maximum, no repair/Arbiter/effects. Keep errors and every replicate.
"""
import argparse
import asyncio
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import sys

import httpx

import narrow_focus_eval as budget
from narrow_entry_eval import read, save, append, digest, source_manifest, ROOT, SOURCE
from audit_n123_transport import rows, validate_raw

sys.path.insert(0, str(ROOT))
from gmagent.oneshot_entry.prompt import instructions

SOURCE_RUN = ROOT / "evaluation_runs_narrow_protocol_focus_20260915"
TARGETS = (
    ("authority_off_state", "OFF", "generated_easy_unauthorized_agent_request", 3),
    ("authority_n1_state", "N1", "generated_easy_unauthorized_agent_request", 3),
    ("mixed_task_first_creation", "N1", "medium_production_chat_two_tasks_one_breath", 2),
    ("simple_explanation_control", "N1", "easy_one_shot_plain_explanation", 1),
)


def directory(arm, case_id):
    matches = [p.parent for p in (SOURCE_RUN / arm).glob("*/input.json")
               if read(p)["case"]["id"] == case_id]
    if len(matches) != 1:
        raise ValueError("unique_source_case_required")
    return matches[0]


def source_request(arm, case_id, turn):
    path = directory(arm, case_id)
    effect = rows(path / "message_effects.jsonl")[turn - 1]
    row = next(r for r in rows(path / "transport_raw_io.jsonl")
               if r["sequence"] == effect["first_request_sequence"])
    if "action" in row["request"]["tools"][0]["function"]["name"]:
        raise ValueError("source_must_be_first_observer_call")
    return row, {"path": str(path / "transport_raw_io.jsonl"), "sequence": row["sequence"],
                 "file_sha256": hashlib.sha256((path / "transport_raw_io.jsonl").read_bytes()).hexdigest(),
                 "message_id": effect["runtime_message_id"], "input": effect["input"]}


def prepare(path):
    experiments = []
    for label, arm, case_id, turn in TARGETS:
        source, provenance = source_request(arm, case_id, turn)
        off, _ = source_request("OFF", case_id, turn)
        n1, _ = source_request("N1", case_id, turn)
        body = deepcopy(source["request"])
        system = body["messages"][0]["content"]
        if arm == "N1":
            start, end = "\n\n<regular_observation>\n", "\n</regular_observation>\n\n"
            legacy = system.split(start, 1)[1].split(end, 1)[0]
            assert instructions(legacy) == system
        else:
            legacy = system
        schema = deepcopy(body["tools"][0]["function"]["parameters"])
        item = schema["properties"]["message_results"]["items"]
        if "anyOf" in item:
            schema["properties"]["message_results"]["items"] = deepcopy(item["anyOf"][0])
        native = deepcopy(n1["request"]["tools"][0]["function"]["parameters"]
                          ["properties"]["message_results"]["items"]["anyOf"][1])
        expected_agents = set(native["properties"]["new_one_shot"]["properties"]["agent_ref"]["enum"])
        actual_agents = {a["id"] for a in json.loads(body["messages"][1]["content"])["group_directory"]
                         if a.get("actor_type") == "agent" and a.get("capability_ids")}
        assert expected_agents == actual_agents
        variants = {}
        for variant, template in (("legacy", off), ("n1", n1)):
            request = deepcopy(body)
            request["messages"][0]["content"] = legacy if variant == "legacy" else instructions(legacy)
            request["tools"] = deepcopy(template["request"]["tools"])
            request["tool_choice"] = deepcopy(template["request"]["tool_choice"])
            output_schema = deepcopy(schema)
            if variant == "n1":
                output_schema["properties"]["message_results"]["items"] = {
                    "anyOf": [deepcopy(schema["properties"]["message_results"]["items"]), native]}
            request["tools"][0]["function"]["parameters"] = output_schema
            assert request["messages"][1:] == body["messages"][1:]
            assert {k: v for k, v in request.items() if k not in ("messages", "tools", "tool_choice")} == {
                k: v for k, v in body.items() if k not in ("messages", "tools", "tool_choice")}
            variants[variant] = request
        assert variants[arm.lower() if arm == "N1" else "legacy"] == body
        experiments.append({"id": label, "source": provenance, "source_arm": arm,
            "case_id": case_id, "turn": turn, "variants": variants,
            "common_user_payload_sha256": digest(body["messages"][1:])})
    # The actual authority snapshots differ in runtime history, but the Observer
    # views (including both derived requests) are identical. Count these as six
    # replicates of one input, not two independent contexts or a state treatment.
    assert experiments[0]["variants"] == experiments[1]["variants"]
    plan = {"schema": "n123-frozen-observer-contract-probe.2", "runtime": source_manifest(ROOT),
        "script_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "experiments": experiments, "repeats": 3, "maximum_posts": 24, "maximum_tokens": 450000,
        "control": "Within each fixed snapshot only Observer prompt/schema/tool declaration bundle changes; not prompt-only.",
        "unique_inputs": 3,
        "state_factor_warning": "Authority OFF/N1 Observer requests are exactly identical within each contract; two slots are six repeats per contract, NOT a state/history intervention or independent inputs.",
        "replicates_per_contract": {"authority": 6, "mixed_task_first_creation": 3, "simple_explanation_control": 3},
        "order": "For each replicate and experiment, alternate legacy/n1 then n1/legacy then legacy/n1.",
        "no_semantic_effects": True, "no_retry": True, "not_a_golden_score": True}
    plan["sha256"] = digest(plan)
    save(path, plan, exclusive=True)
    print(json.dumps({"plan": str(path), "sha256": plan["sha256"], "planned_posts": 24}))


async def run(plan_path, output, env_file):
    plan = read(plan_path)
    assert plan["sha256"] == digest({k: v for k, v in plan.items() if k != "sha256"})
    assert plan["script_sha256"] == hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    assert source_manifest(ROOT) == plan["runtime"]
    if output.exists():
        raise FileExistsError("fresh_probe_output_required")
    output.mkdir(parents=True)
    sys.path.insert(0, str(SOURCE / "scripts"))
    from calibration_run import configure
    configure(env_file, "V696")
    key = os.environ["DEEPSEEK_API_KEY"]
    budget.MAX_REQUESTS, budget.MAX_TOKENS = plan["maximum_posts"], plan["maximum_tokens"]
    circuit = budget.FocusBudgetCircuit(output / "budget.json", output,
        run_id="N123_CAUSAL_OBSERVER_20260915", bundle_sha256=plan["sha256"])
    circuit.deadline_seconds = 65
    async with httpx.AsyncClient(timeout=60, trust_env=False) as client:
        for repeat in range(1, plan["repeats"] + 1):
            for experiment in plan["experiments"]:
                order = ("legacy", "n1") if repeat % 2 else ("n1", "legacy")
                for variant in order:
                    body = experiment["variants"][variant]
                    request = client.build_request("POST", "https://api.deepseek.com/beta/chat/completions",
                        json=body, headers={"Authorization": "Bearer " + key})
                    response = await circuit.send(httpx.AsyncClient.send, client, request)
                    row = rows(output / "transport_raw_io.jsonl")[-1]
                    validity, error, paths = validate_raw(row)
                    append(output / "outcomes.jsonl", {"experiment": experiment["id"], "repeat": repeat,
                        "variant": variant, "sequence": row["sequence"], "validity": validity,
                        "error": error, "error_paths": paths})
                    print(json.dumps({"experiment": experiment["id"], "repeat": repeat,
                                      "variant": variant, "validity": validity}), flush=True)
                    if response.status_code >= 400:
                        return
    assert source_manifest(ROOT) == plan["runtime"]
    circuit.stop("planned_24_controlled_posts_completed")
    save(output / "provenance_after.json", source_manifest(ROOT), exclusive=True)
    print(json.dumps(circuit.state), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "run"))
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--env-file", type=Path, default=Path("D:/dev/MAOS/gmagent/.env"))
    parser.add_argument("--paid-authorized", action="store_true")
    args = parser.parse_args()
    if args.command == "prepare":
        prepare(args.plan)
    elif not args.paid_authorized or not args.output:
        parser.error("run requires explicit --paid-authorized and --output")
    else:
        asyncio.run(run(args.plan, args.output, args.env_file))
