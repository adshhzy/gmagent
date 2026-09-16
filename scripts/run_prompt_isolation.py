"""Fixed-input, no-effects prompt experiments with a frozen paid-call plan."""
import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import sys

import httpx

import narrow_focus_eval as budget
from narrow_entry_eval import ROOT, SOURCE, append, digest, read, save, source_manifest
from audit_n123_transport import rows
from prompt_isolation_variants import build_variants

FACTORS = [f"{p}_{s}_{t}" for p in ("old", "full") for s in ("regular", "union") for t in ("old", "new")]


def prepare(plan_path, selection=None):
    # Stage A is factorial identification, not eight deployable products.
    phase = "generalization" if selection else "factorial"
    targets = read(selection) if selection else [{"id": "authority", "case_id": "generated_easy_unauthorized_agent_request", "turn": 3,
        "boundary": "Record final task confirmation; execution reserved for later human confirmation. Owner/add-set differences are descriptors, not automatically semantic errors."}]
    variants = ["old_regular_old", "full_union_new", "appendix"] if selection else FACTORS + ["reference", "entry", "legacy_first"]
    repeats = 2 if selection else 3
    experiments = []
    for target in targets:
        bodies, provenance = build_variants(target["case_id"], target["turn"])
        experiments.append({**target, "source": provenance, "variants": {v: bodies[v] for v in variants},
            "common_dynamic_payload_sha256": digest(bodies[variants[0]]["messages"][1:])})
    order = []
    for repeat in range(1, repeats + 1):
        # Rotate/reverse deterministic orders to reduce simple temporal confounding.
        for index, exp in enumerate(experiments):
            rotated = variants[(index + repeat - 1) % len(variants):] + variants[:(index + repeat - 1) % len(variants)]
            if repeat % 2 == 0:
                rotated.reverse()
            order.extend({"experiment": exp["id"], "variant": v, "repeat": repeat} for v in rotated)
    plan = {"schema": "observer-prompt-isolation.1", "phase": phase, "runtime": source_manifest(ROOT),
        "script_hashes": {str(ROOT / "scripts" / name): hashlib.sha256((ROOT / "scripts" / name).read_bytes()).hexdigest()
            for name in ("run_prompt_isolation.py", "prompt_isolation_variants.py")},
        "experiments": experiments, "execution_order": order, "maximum_posts": len(order),
        "maximum_tokens": len(order) * 15000 + 150000,
        "fixed": "Exact captured user payload/state, temperature=0, thinking disabled, model, generation cap. PC-1 fixed for all offline parsing. No retries, task writes, IM messages or runtime prompt edits.",
        "limits": "Factorial cells with new prompt but regular-only schema are diagnostic, not deployable. One frozen context is not a general accuracy estimate. Legacy bare+new union can exploit union semantics; measured separately.",
        "candidate_pre_registered": True, "not_a_conversation_score": True}
    plan["sha256"] = digest(plan)
    save(plan_path, plan, exclusive=True)
    print(json.dumps({"plan": str(plan_path), "posts": len(order), "sha256": plan["sha256"]}))


async def run(plan_path, output, env_file):
    plan = read(plan_path)
    assert plan["sha256"] == digest({k: v for k, v in plan.items() if k != "sha256"})
    for path, expected in plan["script_hashes"].items():
        assert hashlib.sha256(Path(path).read_bytes()).hexdigest() == expected
    assert source_manifest(ROOT) == plan["runtime"]
    if output.exists():
        raise FileExistsError("fresh_isolated_output_required")
    output.mkdir(parents=True)
    sys.path.insert(0, str(SOURCE / "scripts"))
    from calibration_run import configure
    configure(env_file, "V696")
    os.environ["GM_AGENT_PROTOCOL_COMPAT_ENABLED"] = "1"
    key = os.environ["DEEPSEEK_API_KEY"]
    budget.MAX_REQUESTS, budget.MAX_TOKENS = plan["maximum_posts"], plan["maximum_tokens"]
    circuit = budget.FocusBudgetCircuit(output / "budget.json", output,
        run_id="PROMPT_ISOLATION_20260915_" + plan["phase"], bundle_sha256=plan["sha256"])
    circuit.deadline_seconds = 60
    by_id = {x["id"]: x for x in plan["experiments"]}
    completed = False
    try:
        async with httpx.AsyncClient(timeout=55, trust_env=False) as client:
            for item in plan["execution_order"]:
                assert source_manifest(ROOT) == plan["runtime"], "runtime_changed_during_probe"
                body = by_id[item["experiment"]]["variants"][item["variant"]]
                request = client.build_request("POST", "https://api.deepseek.com/beta/chat/completions",
                    json=body, headers={"Authorization": "Bearer " + key})
                response = await circuit.send(httpx.AsyncClient.send, client, request)
                row = rows(output / "transport_raw_io.jsonl")[-1]
                # Persist identity before any posthoc parser/assessment can fail.
                append(output / "outcomes.jsonl", {**item, "sequence": row["sequence"], "http_status": response.status_code})
                print(json.dumps({**item, "sequence": row["sequence"], "http_status": response.status_code}), flush=True)
                if response.status_code >= 400:
                    return
        completed = True
    finally:
        if not circuit.state["stop_reason"]:
            circuit.stop("all_planned_posts_completed" if completed else "interrupted_no_retry")
        save(output / "provenance_after.json", source_manifest(ROOT), exclusive=True)
        print(json.dumps(circuit.state), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "run"))
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--selection", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--env-file", type=Path, default=Path("D:/dev/MAOS/gmagent/.env"))
    parser.add_argument("--paid-authorized", action="store_true")
    args = parser.parse_args()
    if args.command == "prepare":
        prepare(args.plan, args.selection)
    elif not args.paid_authorized or not args.output:
        parser.error("run requires --paid-authorized and fresh --output")
    else:
        asyncio.run(run(args.plan, args.output, args.env_file))
