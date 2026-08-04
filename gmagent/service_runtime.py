from __future__ import annotations

import asyncio
import sys
from typing import Any


def configure_service_event_loop_policy(
    *,
    platform: str | None = None,
    asyncio_module: Any = asyncio,
) -> str:
    """Select a resilient event-loop policy for long-running HTTP services.

    Uvicorn only switches Windows to the selector policy when it starts child
    processes.  Our services run in a single process, so Python otherwise uses
    the IOCP proactor.  A reset client connection can leave that proactor's
    socket accept coroutine permanently failed (WinError 64), while the process
    itself remains alive.  The selector implementation keeps accepting later
    connections and is sufficient for the network-only GM service workloads.

    Returning the selected policy name makes startup behavior observable and
    keeps this small platform boundary independently testable.
    """
    current_platform = platform or sys.platform
    if current_platform != "win32":
        return "platform_default"

    policy_factory = getattr(
        asyncio_module,
        "WindowsSelectorEventLoopPolicy",
        None,
    )
    if policy_factory is None:
        return "platform_default"

    asyncio_module.set_event_loop_policy(policy_factory())
    return "windows_selector"


__all__ = ["configure_service_event_loop_policy"]
