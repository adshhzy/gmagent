from __future__ import annotations

"""Evidence bounds shared by rich and sparse semantic transports."""

from typing import Any

from .contracts import SemanticObservation


def expected_message_ids(payload: dict[str, Any]) -> list[str]:
    return [
        str(item.get("message_id") or "")
        for item in payload.get("messages") or []
        if isinstance(item, dict)
    ]


def validate_observation_evidence(
    payload: dict[str, Any],
    observation: SemanticObservation,
) -> None:
    expected = expected_message_ids(payload)
    positions = {message_id: index for index, message_id in enumerate(expected)}
    if observation.message_id not in positions:
        raise ValueError(f"unknown_message_id:{observation.message_id}")
    historical = {
        str(item.get("id") or "")
        for item in [
            *(payload.get("recent_messages") or []),
            *(payload.get("formation_history") or []),
        ]
        if isinstance(item, dict)
    }
    current_position = positions[observation.message_id]
    allowed = {
        *historical,
        *[
            message_id
            for message_id, position in positions.items()
            if position <= current_position
        ],
    }
    proposals = getattr(observation, "proposals", None)
    interaction = getattr(proposals, "interaction", None)
    execution = getattr(proposals, "execution", ())
    evidence_sets = [
        *[item.evidence_message_ids for item in observation.message_acts],
        *[item.evidence_message_ids for item in observation.task_deltas],
        *([interaction.evidence_message_ids] if interaction is not None else []),
        *[item.evidence_message_ids for item in execution],
    ]
    for evidence in evidence_sets:
        if observation.message_id not in evidence:
            raise ValueError(
                f"current_message_missing_from_evidence:{observation.message_id}"
            )
        unknown = set(evidence).difference(allowed)
        if unknown:
            raise ValueError("unknown_or_future_evidence:" + ",".join(sorted(unknown)))


__all__ = ["expected_message_ids", "validate_observation_evidence"]
