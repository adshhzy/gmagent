"""Opt-in independent narrow intake; never enables N1's legacy-chain hooks."""
import os

VERSIONS = ("off", "i1a", "i1b", "i11")


def selected_version(value: str | None = None) -> str:
    version = (value if value is not None else os.getenv(
        "GM_AGENT_INDEPENDENT_ENTRY_VERSION", "off")).strip().lower()
    if version not in VERSIONS:
        raise ValueError("independent_entry_unknown_version")
    if version != "off" and os.getenv("GM_AGENT_ONESHOT_ENTRY_VERSION", "legacy").strip().lower() == "n1":
        raise ValueError("independent_entry_and_n1_are_mutually_exclusive")
    return version


__all__ = ["selected_version", "VERSIONS"]
