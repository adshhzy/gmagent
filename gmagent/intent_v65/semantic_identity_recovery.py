from __future__ import annotations

"""Small recovery projection for an invalid provider-owned work reference."""

from copy import deepcopy
from typing import Any

from .contract_diagnostic import contract_error_code


def is_identity_diagnostic(diagnostic: dict[str, Any] | None) -> bool:
    if not diagnostic:
        return False
    return contract_error_code(
        str(diagnostic.get("error") or "").casefold()
    ) == "invalid_work_identity"


def identity_options(payload: dict[str, Any]) -> list[dict[str, str]]:
    options: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for collection in ("work_items", "active_work_index"):
        for item in payload.get(collection) or []:
            if not isinstance(item, dict):
                continue
            work_type = str(item.get("type") or "")
            work_id = str(item.get("id") or "")
            key = (work_type, work_id)
            if work_type not in {"goal", "candidate", "task"} or not work_id:
                continue
            if key in seen:
                continue
            seen.add(key)
            option = {"type": work_type, "id": work_id}
            title = str(item.get("title") or "").strip()
            if title:
                option["title"] = title[:240]
            options.append(option)
    return options


def recovery_payload(
    payload: dict[str, Any],
    message_payload: dict[str, Any],
    diagnostic: dict[str, Any] | None,
) -> dict[str, Any]:
    value = deepcopy(payload)
    value["messages"] = [deepcopy(message_payload)]
    if not is_identity_diagnostic(diagnostic):
        return value

    options = identity_options(payload)
    value["work_items"] = [dict(item) for item in options]
    value["active_work_index"] = []
    value["formation_history"] = []
    value["identity_repair_context"] = {
        "mode": "choose_exact_identity_or_omit_link",
        "options": options,
    }
    return value


__all__ = ["identity_options", "is_identity_diagnostic", "recovery_payload"]
