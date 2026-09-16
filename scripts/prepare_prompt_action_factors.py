"""Diagnostic input interventions ONLY; never accepted model output or runtime repair."""
from copy import deepcopy
import hashlib
import json

from narrow_entry_eval import ROOT, digest, read, save, source_manifest
from n123_authority_causal import diff


def prepare():
    historical = read(ROOT / "reports/PROMPT_ISOLATION_EXACT_ACTION_PLAN_20260915.json")["experiments"][0]["variants"]["historical_n1"]
    fresh = read(ROOT / "reports/PROMPT_ISOLATION_ACTION_PLAN_20260915.json")["experiments"][0]["variants"]["full_union_new"]
    original = json.loads(historical["messages"][-1]["content"])
    updated = json.loads(fresh["messages"][-1]["content"])
    assert json.dumps(original, ensure_ascii=False, separators=(",", ":")) == historical["messages"][-1]["content"]
    assert len(diff(original, updated)) == 3
    variants, changes = {}, {}
    for name in ("exact_original", "relation_only", "confidence_only", "intent_key_only", "whitespace_only", "all_semantics_compact"):
        request, payload = deepcopy(historical), deepcopy(original)
        source = updated["semantic_observation"]
        target = payload["semantic_observation"]
        if name in {"relation_only", "all_semantics_compact"}:
            target["context_links"][0]["relation"] = source["context_links"][0]["relation"]
        if name in {"confidence_only", "all_semantics_compact"}:
            target["context_links"][0]["confidence"] = source["context_links"][0]["confidence"]
        if name in {"intent_key_only", "all_semantics_compact"}:
            target["task_deltas"][0]["intent_key"] = source["task_deltas"][0]["intent_key"]
        request["messages"][-1]["content"] = json.dumps(payload, ensure_ascii=False,
            separators=(", ", ": ") if name == "whitespace_only" else (",", ":"))
        assert request["messages"][:-1] == historical["messages"][:-1]
        assert {k: v for k, v in request.items() if k != "messages"} == {k: v for k, v in historical.items() if k != "messages"}
        variants[name], changes[name] = request, diff(original, payload)
    assert variants["exact_original"] == historical
    plan = {"schema": "observer-prompt-isolation.1", "phase": "action_input_factors", "runtime": source_manifest(ROOT),
        "script_hashes": {str(ROOT / "scripts" / f): hashlib.sha256((ROOT / "scripts" / f).read_bytes()).hexdigest()
            for f in ("run_prompt_isolation.py", "prepare_prompt_action_factors.py")},
        "experiments": [{"id": "action_input_factors", "variants": variants, "diagnostic_payload_differences": changes}],
        "execution_order": [{"experiment": "action_input_factors", "variant": v, "repeat": rep}
            for rep in (1, 2, 3) for v in (list(variants) if rep != 2 else list(reversed(variants)))],
        "maximum_posts": 18, "maximum_tokens": 350000,
        "control": "Exact historical action request; individually vary relation, confidence, intent key or JSON whitespace. All-semantic variant retains historical compact encoding.",
        "limits": "Explicit hypothetical input interventions to locate causality; not LLM proposals, not a permitted production correction. No execution, retries, state updates or admission-as-success. Exploratory followup after exact replay reproduced historical suggestion.",
        "runtime_effects": 0}
    plan["sha256"] = digest(plan)
    path = ROOT / "reports/PROMPT_ISOLATION_ACTION_FACTORS_PLAN_20260915.json"
    save(path, plan, exclusive=True)
    print(json.dumps({"path": str(path), "posts": 18, "changes": changes}, ensure_ascii=False))


if __name__ == "__main__":
    prepare()
