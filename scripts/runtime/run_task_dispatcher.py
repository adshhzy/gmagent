from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import uvicorn

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gmagent.runtime_policy import validate_runtime_policy  # noqa: E402
from gmagent.service_runtime import (  # noqa: E402
    configure_service_event_loop_policy,
)
from gmagent.task_dispatcher_api import (  # noqa: E402
    create_task_dispatcher_app,
)


def _load_dotenv() -> None:
    path = ROOT / ".env"
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(
            key.strip(),
            value.strip().strip('"').strip("'"),
        )


def main() -> int:
    _load_dotenv()
    validate_runtime_policy()
    configure_service_event_loop_policy()
    parser = argparse.ArgumentParser(
        description=(
            "Run the durable GM Agent task execution dispatcher service."
        ),
    )
    parser.add_argument(
        "--host",
        default=os.getenv("GM_TASK_DISPATCHER_HOST", "0.0.0.0"),
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.getenv("GM_TASK_DISPATCHER_PORT", "3040")),
    )
    args = parser.parse_args()
    uvicorn.run(
        create_task_dispatcher_app(),
        host=args.host,
        port=args.port,
        log_level=os.getenv(
            "GM_TASK_DISPATCHER_LOG_LEVEL",
            "info",
        ).lower(),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
