"""Opt-in post-dispatch contracts; legacy is the default comparison arm."""
import os


def selected_version(value: str | None = None) -> str:
    version = (value if value is not None else os.getenv(
        "GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "legacy"
    )).strip().lower()
    if version not in {"legacy", "i12", "i13", "i14"}:
        raise ValueError("GM_AGENT_LIFECYCLE_CONTRACT_VERSION must be legacy or i12 or i13 or i14")
    return version


def enabled() -> bool:
    return selected_version() in {"i12", "i13", "i14"}


__all__ = ["enabled", "selected_version"]
