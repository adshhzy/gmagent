"""Opt-in post-dispatch contracts; legacy is the default comparison arm."""
import os


def selected_version(value: str | None = None) -> str:
    version = (value if value is not None else os.getenv(
        "GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "legacy"
    )).strip().lower()
    if version not in {"legacy", "i12"}:
        raise ValueError("GM_AGENT_LIFECYCLE_CONTRACT_VERSION must be legacy or i12")
    return version


def enabled() -> bool:
    return selected_version() == "i12"


__all__ = ["enabled", "selected_version"]
