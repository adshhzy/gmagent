from __future__ import annotations

import os

import uvicorn


if __name__ == "__main__":
    uvicorn.run(
        "server:app",
        host=os.getenv("GM_AGENT_HOST", "127.0.0.1"),
        port=int(os.getenv("GM_AGENT_PORT", "3030")),
    )
