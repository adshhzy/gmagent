"""Freeze exact historical action request repeats; no semantic reconstruction."""
import argparse
import hashlib
import json
from pathlib import Path

from narrow_entry_eval import ROOT, digest, read, save, source_manifest
from audit_n123_transport import rows
from n123_observer_probe import directory


def prepare(path):
    causal = read(ROOT / "reports/N123_CAUSAL_AUTHORITY.json")
    seq = next(x["sequence"] for x in causal["actual_action_schema_checks"]
               if x["arm"] == "N1" and x["message_number"] == 3)
    source = directory("N1", "generated_easy_unauthorized_agent_request") / "transport_raw_io.jsonl"
    original = next(x for x in rows(source) if x["sequence"] == seq)
    plan = {"schema": "observer-prompt-isolation.1", "phase": "exact_historical_action", "runtime": source_manifest(ROOT),
        "script_hashes": {str(ROOT / "scripts" / f): hashlib.sha256((ROOT / "scripts" / f).read_bytes()).hexdigest()
            for f in ("run_prompt_isolation.py", "prepare_prompt_exact_action_replay.py")},
        "experiments": [{"id": "exact_historical_action", "variants": {"historical_n1": original["request"]},
            "source": {"path": str(source), "sequence": seq, "sha256": hashlib.sha256(source.read_bytes()).hexdigest()}}],
        "execution_order": [{"experiment": "exact_historical_action", "variant": "historical_n1", "repeat": i} for i in (1, 2, 3)],
        "maximum_posts": 3, "maximum_tokens": 150000,
        "control": "Exact historical parsed JSON request object including original serialized user string, prompt/schema/tool/model/temperature/thinking, no reconstruction, no retries or effects.",
        "limits": "HTTP serialization and service-side infrastructure may differ across dates. At most a repeatability probe of one request, not quantified provider variance or accuracy."}
    plan["sha256"] = digest(plan)
    save(path, plan, exclusive=True)
    print(json.dumps({"plan": str(path), "historical_sequence": seq, "posts": 3}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    prepare(parser.parse_args().plan)
