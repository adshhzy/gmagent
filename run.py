from __future__ import annotations

import os
from pathlib import Path

import uvicorn

from gmagent.service_runtime import configure_service_event_loop_policy


def _load_dotenv() -> None:
    env_path = Path(__file__).resolve().parent / ".env"
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


if __name__ == "__main__":
    _load_dotenv()
    configure_service_event_loop_policy()
    uvicorn.run(
        "server:app",
        host=os.getenv("GM_AGENT_HOST", "127.0.0.1"),
        port=int(os.getenv("GM_AGENT_PORT", "3030")),
    )
