from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gmagent.task_graph_historical_rescoring import rescore_task_graph_history


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Rescore task-graph golden reports without rerunning models.",
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=ROOT / "evaluation_runs" / "task_graph",
    )
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    report = rescore_task_graph_history(args.root, dry_run=args.dry_run)
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
