from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gmagent.historical_rescoring import rescore_historical_jobs


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Rescore saved GM Agent golden evaluation snapshots with the "
            "current scorer. This command never invokes an LLM."
        )
    )
    parser.add_argument(
        "--evaluation-root",
        type=Path,
        default=ROOT / "evaluation_runs",
    )
    parser.add_argument(
        "--job-id",
        action="append",
        dest="job_ids",
        help="Limit rescoring to one historical job; may be supplied repeatedly.",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Replace an existing sidecar for the current evaluation version.",
    )
    parser.add_argument(
        "--report",
        type=Path,
        help="Consolidated report path (defaults inside the evaluation root).",
    )
    args = parser.parse_args()

    report = rescore_historical_jobs(
        args.evaluation_root,
        job_ids=args.job_ids,
        overwrite=args.overwrite,
    )
    report_path = (
        args.report
        or args.evaluation_root
        / f"historical_rescore_v{report['evaluation_schema_version']}.json"
    )
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(
        json.dumps(
            {
                "report": str(report_path),
                "evaluation_schema_version": report["evaluation_schema_version"],
                "jobs_considered": report["jobs_considered"],
                "jobs_rescored": report["jobs_rescored"],
                "jobs_skipped": report["jobs_skipped"],
                "saved_snapshots_rescored": report["saved_snapshots_rescored"],
                "llm_calls_performed": report["llm_calls_performed"],
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
