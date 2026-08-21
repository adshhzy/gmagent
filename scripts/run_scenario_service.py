from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import uvicorn

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gmagent.scenarios.api import create_scenario_app  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run the standalone GM Agent scenario SOP service.",
    )
    parser.add_argument(
        "--host",
        default=os.getenv("GM_SCENARIO_HOST", "0.0.0.0"),
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.getenv("GM_SCENARIO_PORT", "3050")),
    )
    parser.add_argument(
        "--db-path",
        default=os.getenv(
            "GM_SCENARIO_DB_PATH",
            str(ROOT / "data" / "gmagent-scenarios.db"),
        ),
    )
    parser.add_argument(
        "--disable-scheduler",
        action="store_true",
        help="Disable the embedded daily/weekly scheduler loop.",
    )
    args = parser.parse_args()
    uvicorn.run(
        create_scenario_app(
            sqlite_path=args.db_path,
            scheduler_enabled=not args.disable_scheduler,
        ),
        host=args.host,
        port=args.port,
        log_level=os.getenv("GM_SCENARIO_LOG_LEVEL", "info").lower(),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
