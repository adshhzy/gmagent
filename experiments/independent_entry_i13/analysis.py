"""Offline I13 profile adapter for unchanged case scoring and raw call statistics."""
import argparse
from pathlib import Path
import subprocess
from unittest.mock import patch

from .profile import ROOT, read, save
from experiments.independent_entry_i12 import analysis as previous
from audit_n123_transport import rows


def review_inventory(plan):
    """Expose review evidence; never infer repeated ACKs from textual keywords."""
    result = {"plan_sha256": plan["sha256"], "semantic_reviews_automatic": False, "runs": {}}
    fields = ("id", "status", "revision", "source_task_id", "source_task_revision",
        "execution_id", "execution_status", "source_update_sync", "pending_source_revision")
    for row in plan["schedule"]:
        entries, prior = [], []
        for effect in rows(Path(row["output"]) / "message_effects.jsonl"):
            snapshot = effect["snapshot_after_ingest_before_fixture_human_action"]
            visible = [action for action in effect.get("public_actions_this_message", []) if action.get("should_speak")]
            if visible:
                entries.append({"message_id": effect["runtime_message_id"], "input": effect["input"],
                    "outward_actions": visible, "prior_visible_actions": list(prior),
                    "execution_envelopes_after": [{key: agent.get(key) for key in fields if key in agent}
                        for agent in snapshot.get("agent_tasks", [])],
                    "review_status": "pending_code_assistant_review_not_automatic_pass",
                    "questions": ["Is an earlier answered or pending decision unnecessarily repeated?",
                        "Does claimed execution state agree with actual envelope, not just collaboration_state?",
                        "Is this a new question/risk/authorization boundary rather than repeated acknowledgement?"]})
                prior.extend({"message_id": effect["runtime_message_id"], "draft": action.get("message_draft")} for action in visible)
        result["runs"].setdefault(row["arm"], {})[row["case_id"]] = {"source": row["output"],
            "visible_turns": len(entries), "visible_actions": sum(len(e["outward_actions"]) for e in entries), "entries": entries}
    return result


def score_command(plan, report):
    history = {**previous.HISTORY,
        "prior_I12_PC1": ROOT / "eval_i12_20260916/main19/I12_PC1",
        "prior_I12_legacy": ROOT / "eval_i12_20260916/main19/I11_SHARED_GUARDS"}
    if plan["suite"] == "heldout5":
        history.update(prior_I12_PC1=ROOT / "eval_i12_20260916/heldout5/I12_PC1",
            prior_I12_legacy=ROOT / "eval_i12_20260916/heldout5/I11_SHARED_GUARDS")
    with patch.object(previous, "HISTORY", history):
        command = previous.score_command(plan, report)
    command[command.index("--reference") + 1] = "I12_PC1"
    return command


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--score-report", type=Path, required=True)
    parser.add_argument("--stats-report", type=Path, required=True)
    parser.add_argument("--review-report", type=Path)
    args = parser.parse_args()
    paths = [path for path in (args.score_report, args.stats_report, args.review_report) if path]
    if any(path.exists() for path in paths) or len({path.resolve() for path in paths}) != len(paths):
        raise ValueError("distinct_fresh_reports_required")
    plan = previous.archived_plan(args.plan)
    subprocess.run(score_command(plan, args.score_report), cwd=ROOT, check=True)
    # Existing statistics definitions remain exactly the same, including failed
    # attempt denominators; schema label names the reused I12 statistics format.
    save(args.stats_report, previous.statistics(plan, read(args.score_report)), exclusive=True)
    if args.review_report:
        save(args.review_report, review_inventory(plan), exclusive=True)


if __name__ == "__main__":
    main()
