"""Read-only structural evidence for one-shot fixtures; no scoring or LLM calls."""
import argparse
import json
from pathlib import Path


DEFAULT_BUNDLE = Path("D:/dev/MAOS/gmagent-o29-20260914/reports/CAL_20260912_full119_bundle.json")
FIELDS = ("id", "revision", "status", "source_task_id", "source_task_revision", "source_message_id",
          "source_message_revision", "target_agent", "target_agent_id", "required_capabilities",
          "objective", "deliverable", "constraints", "inputs", "evidence_message_ids",
          "authorization_status", "dispatch_ready", "persistence", "oneshot_request")


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def select(item):
    return {key: item[key] for key in FIELDS if key in item}


def snapshot(row):
    return row.get("snapshot_after_ingest_before_fixture_human_action") or {}


def name(member):
    return member.get("displayName") or member.get("name")


def case_directory(root, case_id):
    """Resolve shortened Windows output paths by saved identity, never by position."""
    matches = [p.parent for p in root.glob("*/input.json")
               if read(p).get("case", {}).get("id") == case_id]
    if len(matches) > 1:
        raise ValueError(f"Duplicate measured case identity: {case_id}")
    return matches[0] if matches else root / case_id


def inspect_case(directory, case, contract):
    path = directory / "message_effects.jsonl"
    if not path.exists():
        return {"case_id": case["id"], "status": "not_measured", "directory": str(directory)}
    records, errors = [], []
    for line_no, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        if not line.strip():
            continue
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError as exc:
            errors.append({"line": line_no, "error": str(exc)})
    artifacts = sorted(directory.glob("*/cases/*.json"))
    artifact = None
    if len(artifacts) == 1:
        try:
            artifact = read(artifacts[0])
        except json.JSONDecodeError as exc:
            errors.append({"artifact": str(artifacts[0]), "error": str(exc)})
    final = snapshot(records[-1]) if records else {}
    tasks, agents = final.get("tasks", []), final.get("agent_tasks", [])
    task_by_id = {item["id"]: item for item in tasks}
    windows = contract.get("opportunity_windows", [])
    expected_targets = sorted({w["target_agent"] for w in windows if w.get("target_agent")})
    members = case.get("group_members", [])
    turns = []
    for index, row in enumerate(records):
        snap = snapshot(row)
        calls = [c for c in snap.get("llm_calls", []) if c.get("message_id") == row["runtime_message_id"]]
        public = row.get("public_actions_this_message", [])
        turns.append({"turn": index + 1, "input": row.get("input"),
            "task_changes": [select(x) for x in row.get("formal_task_changes", [])],
            "agent_task_changes": [select(x) for x in row.get("agent_task_changes", [])],
            "public": [{"action": x.get("action"), "external_action": x.get("external_action"),
                        "draft": x.get("message_draft"), "exact_named_targets": [t for t in expected_targets
                        if t in (x.get("message_draft") or "")]} for x in public],
            "model": [{"failed": c.get("call_failed"), "arbitration_reason": c.get("action_arbitration_reason"),
                       "skip_reason": c.get("action_arbiter_skip_reason"),
                       "initial_rejection_codes": c.get("initial_action_violation_codes"),
                       "final_rejection_codes": c.get("final_action_violation_codes")} for c in calls]})
    links = [{"agent_task_id": a.get("id"), "source_task_id": a.get("source_task_id"),
              "source_exists": a.get("source_task_id") in task_by_id,
              "source_revision_matches": a.get("source_task_id") in task_by_id and
              a.get("source_task_revision") == task_by_id[a["source_task_id"]].get("revision"),
              "target_member": next((m for m in members if a.get("target_agent_id")
                                     and m.get("id") == a["target_agent_id"]), None),
              "expected_target_name_matches": a.get("target_agent") in expected_targets} for a in agents]
    output = {"case_id": case["id"], "directory": str(directory),
        "artifact_paths": [str(p) for p in artifacts], "read_errors": errors,
        "complete": bool(artifact) and len(records) == len(case["messages"]) and not errors,
        "model_run_valid": (artifact or {}).get("summary", {}).get("model_run_valid"),
        "expected_message_count": len(case["messages"]), "observed_message_count": len(records),
        "gold_final_expectation": case.get("final_expectation"), "expected_targets": expected_targets,
        "author_directory_records": [m for m in members if name(m) in {x.get("author") for x in case["messages"]}],
        "explicit_requirements_for_semantic_review": [m.get("text") for m in case["messages"]],
        "turns": turns, "final_tasks": [select(t) for t in tasks], "final_agent_tasks": [select(a) for a in agents],
        "link_checks": links, "single_linked_formal_pair": len(tasks) == len(agents) == 1 and
        all(x["source_exists"] and x["source_revision_matches"] for x in links),
        "semantic_review_required": True, "database_or_external_delivery_verified": False}
    if case["id"].endswith("followup_revision") and len(records) >= 2:
        before, after = snapshot(records[0]), snapshot(records[1])
        revision = {}
        for key, rev_key in (("tasks", "revision"), ("agent_tasks", "source_task_revision")):
            old = {x["id"]: x for x in before.get(key, [])}
            new = {x["id"]: x for x in after.get(key, [])}
            revision[key] = {"same_nonempty_ids": bool(old) and old.keys() == new.keys(),
                "before": [select(x) for x in old.values()], "after": [select(x) for x in new.values()],
                "strict_revision_increase": bool(old) and old.keys() == new.keys() and all(
                    isinstance(new[k].get(rev_key), int) and isinstance(old[k].get(rev_key), int)
                    and new[k][rev_key] > old[k][rev_key] for k in old)}
        output["followup"] = {"state_evidence": revision, "second_turn_feedback": turns[1]["public"],
                              "second_turn_model": turns[1]["model"]}
    if not expected_targets:
        output["non_dispatch_control"] = {"no_task_or_agent_effects": not tasks and not agents and not any(
            x["task_changes"] or x["agent_task_changes"] for x in turns),
            "public_count": sum(len(x["public"]) for x in turns),
            "expected": "silence" if case["id"].endswith("human_addressee_silence") else "direct_answer"}
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("evaluation_runs_narrow_n122_focus_20260915"))
    parser.add_argument("--bundle", type=Path, default=DEFAULT_BUNDLE)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    bundle = read(args.bundle)
    ids = bundle["calibration"]["layers"]["one_shot_agent_first11"]["case_ids"]
    data = {"schema": "narrow-focus-structural-evidence.1", "llm_calls": 0, "scores_changed": False,
            "warning": "Saved Engine states are not DB restart or external Agent/IM proof. Exact name checks are not semantic correctness.",
            "cases": {arm: [inspect_case(case_directory(args.root.resolve() / arm, cid), bundle["cases"][cid], bundle["contracts"][cid])
                             for cid in ids] for arm in ("N1", "OFF")}}
    if args.report:
        with args.report.open("x", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
        print(json.dumps({"report": str(args.report), "complete": {
            arm: sum(bool(r.get("complete")) for r in rows) for arm, rows in data["cases"].items()}}))
    else:
        print(json.dumps(data, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
