from __future__ import annotations

import argparse
import asyncio
import os
import signal
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gmagent.async_processing import AsyncIMProcessingService  # noqa: E402
from gmagent.core_service import GMAgentCoreService  # noqa: E402
from gmagent.runtime_policy import validate_runtime_policy  # noqa: E402
from gmagent.storage import create_integration_store  # noqa: E402


def _load_dotenv() -> None:
    path = ROOT / ".env"
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


async def _run(workers: int) -> None:
    store = create_integration_store(
        database_url=os.getenv("GM_AGENT_DATABASE_URL"),
        sqlite_path=os.getenv("GM_AGENT_DB_PATH", str(ROOT / "data" / "gmagent.db")),
    )
    core = GMAgentCoreService(store=store)
    service = AsyncIMProcessingService(
        core,
        worker_count=workers,
        debounce_ms=int(os.getenv("GM_AGENT_DEBOUNCE_MS", "1000")),
        poll_interval_ms=int(os.getenv("GM_AGENT_WORKER_POLL_MS", "100")),
        lease_seconds=int(os.getenv("GM_AGENT_JOB_LEASE_SECONDS", "45")),
        max_attempts=int(os.getenv("GM_AGENT_JOB_MAX_ATTEMPTS", "3")),
        worker_prefix=os.getenv("GM_AGENT_WORKER_ID_PREFIX") or None,
        batching_enabled=os.getenv(
            "GM_AGENT_INTENT_BATCHING_ENABLED",
            "true",
        ).lower() not in {"0", "false", "no"},
        batch_max_messages=int(
            os.getenv("GM_AGENT_INTENT_BATCH_MAX_MESSAGES", "8")
        ),
        batch_quiet_window_ms=int(
            os.getenv(
                "GM_AGENT_INTENT_BATCH_QUIET_WINDOW_MS",
                os.getenv("GM_AGENT_DEBOUNCE_MS", "1000"),
            )
        ),
        batch_max_wait_ms=int(
            os.getenv("GM_AGENT_INTENT_BATCH_MAX_WAIT_MS", "3000")
        ),
    )
    stopped = asyncio.Event()
    loop = asyncio.get_running_loop()
    for name in ("SIGINT", "SIGTERM"):
        current = getattr(signal, name, None)
        if current is None:
            continue
        try:
            loop.add_signal_handler(current, stopped.set)
        except NotImplementedError:
            pass
    await service.start()
    print(f"gmagent async worker started with {workers} consumers", flush=True)
    try:
        await stopped.wait()
    finally:
        await service.stop()
        store.close()


def main() -> int:
    _load_dotenv()
    validate_runtime_policy()
    parser = argparse.ArgumentParser(
        description="Run durable GM Agent IM processing workers.",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=int(os.getenv("GM_AGENT_WORKER_COUNT", "4")),
    )
    args = parser.parse_args()
    if args.workers < 1:
        parser.error("--workers must be at least 1")
    asyncio.run(_run(args.workers))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
