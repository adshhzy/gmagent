"""Opt-in, new independent task entry; not a general action observer."""
import os


def enabled() -> bool:
    return os.getenv("GM_AGENT_ONESHOT_ENTRY_VERSION", "legacy") == "n1"
