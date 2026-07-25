from __future__ import annotations

import json
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from gmagent.task_graph_golden import (  # noqa: E402
    TaskGraphGoldenValidationError,
    validate_task_graph_golden_suite,
)


if __name__ == "__main__":
    try:
        report = validate_task_graph_golden_suite()
    except TaskGraphGoldenValidationError as exc:
        for issue in exc.issues:
            print(f"ERROR: {issue}")
        raise SystemExit(1)
    print(json.dumps(report, ensure_ascii=False, indent=2))
