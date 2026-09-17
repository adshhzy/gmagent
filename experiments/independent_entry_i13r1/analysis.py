"""Score all R1 first attempts unchanged, separating saved historical outputs."""
import argparse
from pathlib import Path
import subprocess
from unittest.mock import patch

from experiments.independent_entry_i11.common import ROOT, read, save
from experiments.independent_entry_i12 import analysis as reused
from experiments.independent_entry_i13.analysis import review_inventory


def score_command(plan, report):
    suite = plan["suite"]
    if suite not in ("main19", "heldout5"):
        raise ValueError("diagnostics_have_no_frozen_golden_accuracy")
    history = {
        **reused.HISTORY,
        "saved_I12_20260916": ROOT / f"eval_i12_20260916/{suite}/I12_PC1",
        "saved_I12_20260917": ROOT / f"eval_i13_20260917/{suite}/I12_PC1",
        "saved_I13_initial_20260917": ROOT / f"eval_i13_20260917/{suite}/I13_PC1",
    }
    with patch.object(reused, "HISTORY", history):
        command = reused.score_command(plan, report)
    command[command.index("--reference") + 1] = "I13R1_PC1"
    return command


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--score-report", type=Path, required=True)
    parser.add_argument("--stats-report", type=Path, required=True)
    parser.add_argument("--review-report", type=Path, required=True)
    args = parser.parse_args()
    paths = (args.score_report, args.stats_report, args.review_report)
    if any(path.exists() for path in paths) or len({path.resolve() for path in paths}) != len(paths):
        raise ValueError("distinct_fresh_reports_required")
    plan = reused.archived_plan(args.plan)
    if plan["arms"] != {"I13R1_PC1": "i11"}:
        raise ValueError("not_candidate_only_r1")
    subprocess.run(score_command(plan, args.score_report), cwd=ROOT, check=True)
    save(args.stats_report, reused.statistics(plan, read(args.score_report)), exclusive=True)
    save(args.review_report, review_inventory(plan), exclusive=True)


if __name__ == "__main__":
    main()
