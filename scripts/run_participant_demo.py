"""Run the current workspace's isolated, loopback-only participant demo.

Credentials are read from .env, but storage and execution settings are pinned
afterward. No production database, context service or invitation adapter is used.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import socket
import sys

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=3034)
    parser.add_argument("--profile", default="20260911")
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error("port must be between 1024 and 65535")
    if not args.profile or not all(c.isalnum() or c in "-_" for c in args.profile):
        parser.error("profile must contain only letters, digits, hyphens and underscores")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", args.port))
    sys.path.insert(0, str(ROOT))
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env", override=False)
    data_root = ROOT / "data" / "participant-demos"
    state_dir = (data_root / f"{args.profile}-{args.port}").resolve()
    if not state_dir.is_relative_to(data_root.resolve()):
        parser.error("demo state must remain under data/participant-demos")
    state_dir.mkdir(parents=True, exist_ok=True)
    os.environ.update({
        "GM_AGENT_ENVIRONMENT": "development",
        "GM_AGENT_DATABASE_URL": "",
        "GM_AGENT_DB_PATH": str(state_dir / "gmagent.db"),
        "GM_AGENT_DIRECTORY_PATH": str(ROOT / "agent_directory" / "agents.json"),
        "GM_PARTICIPANT_FORMATION_ENABLED": "true",
        "GM_GROUP_PROVISIONING_MODE": "mock",
        "GM_GROUP_PROVISIONING_ASYNC_ENABLED": "true",
        "GM_AGENT_ASYNC_PROCESSING_ENABLED": "true",
        "GM_AGENT_INTENT_BATCHING_ENABLED": "false",
        "GM_AGENT_DEBOUNCE_MS": "0",
        "GM_AGENT_EMBEDDED_WORKERS": "2",
        "GM_AGENT_MOCK_LLM": "false",
        "GM_AGENT_FALLBACK_TO_MOCK": "false",
        "GM_GROUP_FORMATION_LLM_ENABLED": "true",
        "GM_PARTICIPANT_OPERATION_MAX_OUTPUT_TOKENS": "256",
        "GM_PARTICIPANT_CONTINUATION_TIMEOUT_SECONDS": "3",
        "GM_AGENT_ORCHESTRATION_ENABLED": "false",
        "GM_AGENT_ORCHESTRATION_TOKEN": "",
        "GM_CONTEXT_ENGINE_URL": "",
        "GM_SCENARIO_API_BASE": "http://127.0.0.1:1",
        "GM_TASK_DISPATCHER_API_BASE": "http://127.0.0.1:1",
    })
    os.chdir(ROOT)
    from gmagent.service_runtime import configure_service_event_loop_policy
    import uvicorn
    configure_service_event_loop_policy()
    print(json.dumps({"profile": args.profile, "codeRoot": str(ROOT),
                      "database": os.environ["GM_AGENT_DB_PATH"],
                      "url": f"http://127.0.0.1:{args.port}/chat-simulator",
                      "llm": "live", "groupExecution": "mock"}), flush=True)
    uvicorn.run("server:app", host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
