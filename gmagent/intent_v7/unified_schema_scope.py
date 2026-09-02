from __future__ import annotations

"""Runtime enum scoping for V7.3 native contract schemas."""

from typing import Any


def scope_directory_values(
    definitions: dict[str, Any], refs: set[str],
) -> None:
    allowed = sorted(refs) or ["__no_directory_ref__"]
    scalar = definitions.get("UnifiedNativeContractBodyV73") or {}
    for key in ("accountable_owner", "execution_owner"):
        value = (scalar.get("properties") or {}).get(key) or {}
        for option in value.get("anyOf") or []:
            if option.get("type") == "string":
                option["enum"] = allowed
    for key in (
        "participants", "reviewers", "approvers", "delivery_recipients",
    ):
        value = (scalar.get("properties") or {}).get(key) or {}
        value["items"] = {"type": "string", "enum": allowed}


__all__ = ["scope_directory_values"]
