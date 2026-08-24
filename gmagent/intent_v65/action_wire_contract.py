from __future__ import annotations

"""Lossless Action Decision 6.1 wire-to-domain projection.

The provider owns collaboration semantics through ``disposition``, ``basis``
and ``human_coverage``.  This module only translates the non-redundant wire
contract into legacy audit fields and derives presentation/index mirrors from
the concrete proposals.  It never changes one action or semantic basis into
another.
"""


def project_wire_participation(
    raw: dict,
    interaction: dict | None,
    execution: list[dict],
) -> dict:
    value = dict(raw)
    # Retired prediction fields are not part of either contract. Dropping
    # them keeps stored 6.0 envelopes readable without changing a semantic
    # decision made by the model.
    value.pop("deferred_action", None)
    value.pop("deferred_delta_indexes", None)
    disposition = value.pop("disposition", None)
    if disposition is not None:
        _project_disposition(value, str(disposition))
    elif not {"necessity", "timing"}.issubset(value):
        raise ValueError("participation requires disposition")

    actions = [
        *([interaction["action"]] if interaction is not None else []),
        *[item["action"] for item in execution],
    ]
    indexes = [
        *(interaction.get("source_delta_indexes") or [] if interaction else []),
        *[
            index
            for item in execution
            for index in item.get("source_delta_indexes") or []
        ],
    ]
    value["preferred_actions"] = list(dict.fromkeys(actions))
    value["work_delta_indexes"] = list(dict.fromkeys(indexes))
    value["presentation"] = (
        "quiet_suggestion"
        if interaction is not None
        and interaction.get("action") in {
            "suggest_agent_task", "propose_execution_plan",
        }
        else "group_message"
        if interaction is not None
        else "internal_execution"
        if execution
        else "none"
    )
    return value


def _project_disposition(value: dict, disposition: str) -> None:
    basis = str(value.get("basis") or "")
    if disposition == "act_now":
        value["necessity"] = (
            "beneficial" if basis == "handoff_ready" else "required"
        )
        value["timing"] = "now"
    elif disposition in {"defer", "wait_human"}:
        value["necessity"] = (
            "beneficial" if basis == "handoff_ready" else "required"
        )
        value["timing"] = disposition
    elif disposition == "silent":
        value["necessity"] = "none"
        value["timing"] = "not_applicable"
    else:
        raise ValueError(f"unknown participation disposition: {disposition}")


def preserve_interaction(raw: dict | None) -> dict | None:
    return dict(raw) if raw is not None else None


def preserve_execution(raw: list[dict]) -> list[dict]:
    return [dict(item) for item in raw]


__all__ = [
    "preserve_execution",
    "preserve_interaction",
    "project_wire_participation",
]
