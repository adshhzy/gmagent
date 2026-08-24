from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import signal
import socket
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gmagent.outbox_relay import HTTPWebhookTransport, OutboxRelay  # noqa: E402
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


def _headers() -> dict[str, str]:
    raw = os.getenv("GM_IM_RELAY_HEADERS_JSON", "").strip()
    if not raw:
        return {}
    parsed = json.loads(raw)
    if not isinstance(parsed, dict) or not all(
        isinstance(key, str) and isinstance(value, str)
        for key, value in parsed.items()
    ):
        raise ValueError("GM_IM_RELAY_HEADERS_JSON must be a JSON string map")
    return parsed


async def _run(args: argparse.Namespace) -> int:
    store = create_integration_store(
        database_url=os.getenv("GM_AGENT_DATABASE_URL"),
        sqlite_path=os.getenv(
            "GM_AGENT_DB_PATH",
            str(ROOT / "data" / "gmagent.db"),
        ),
    )
    transport = HTTPWebhookTransport(
        args.webhook_url,
        bearer_token=os.getenv("GM_IM_RELAY_BEARER_TOKEN"),
        timeout_seconds=float(os.getenv("GM_IM_RELAY_TIMEOUT_SECONDS", "15")),
        headers=_headers(),
    )
    relay = OutboxRelay(
        store,
        transport,
        consumer=args.consumer,
        channel=args.channel,
        lease_seconds=int(os.getenv("GM_OUTBOX_LEASE_SECONDS", "30")),
        batch_size=int(os.getenv("GM_OUTBOX_BATCH_SIZE", "10")),
        concurrency=int(os.getenv("GM_OUTBOX_RELAY_CONCURRENCY", "8")),
        max_attempts=int(os.getenv("GM_OUTBOX_MAX_ATTEMPTS", "5")),
        retry_base_seconds=float(
            os.getenv("GM_OUTBOX_RETRY_BASE_SECONDS", "1")
        ),
        retry_max_seconds=float(
            os.getenv("GM_OUTBOX_RETRY_MAX_SECONDS", "300")
        ),
        poll_interval_seconds=float(
            os.getenv("GM_OUTBOX_POLL_INTERVAL_SECONDS", "0.5")
        ),
    )
    if args.once:
        try:
            stats = await relay.process_once()
            print(json.dumps(stats, ensure_ascii=False), flush=True)
            return 0
        finally:
            await transport.close()
            store.close()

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
    try:
        await relay.run_forever(stopped)
    finally:
        store.close()
    return 0


def main() -> int:
    _load_dotenv()
    validate_runtime_policy()
    logging.basicConfig(
        level=os.getenv("GM_OUTBOX_LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    parser = argparse.ArgumentParser(
        description="Claim GM Agent outbox rows and deliver them to an IM webhook.",
    )
    parser.add_argument(
        "--webhook-url",
        default=os.getenv("GM_IM_RELAY_WEBHOOK_URL", ""),
    )
    parser.add_argument(
        "--consumer",
        default=(
            os.getenv("GM_OUTBOX_RELAY_CONSUMER")
            or f"gm-im-relay-{socket.gethostname()}"
        ),
    )
    parser.add_argument(
        "--channel",
        default=os.getenv("GM_OUTBOX_RELAY_CHANNEL", "im"),
        choices=("im", "memory", "task"),
    )
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    if not args.webhook_url.strip():
        parser.error(
            "--webhook-url or GM_IM_RELAY_WEBHOOK_URL is required"
        )
    return asyncio.run(_run(args))


if __name__ == "__main__":
    raise SystemExit(main())
