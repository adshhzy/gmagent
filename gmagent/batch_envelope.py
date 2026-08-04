from __future__ import annotations

from typing import Any


def canonicalize_batch_envelope(
    payload: dict[str, Any],
    result: Any,
    repairs: list[str],
    *,
    repair_prefix: str,
) -> None:
    """Restore server-owned batch identity metadata without changing semantics.

    The provider interprets message contents; it is not authoritative for the
    input order or sequence numbers.  Reordering and sequence restoration are
    safe only when the provider returned every unique input message ID exactly
    once.  Missing, duplicated, or invented IDs remain validation failures and
    therefore retain the strict-serial safety fallback.
    """
    inputs = [
        item
        for item in payload.get("messages") or []
        if isinstance(item, dict)
    ]
    message_results = list(getattr(result, "message_results", []) or [])
    expected_ids = [str(item.get("message_id") or "") for item in inputs]
    message_results = _deduplicate_equivalent_results(
        message_results,
        expected_ids=expected_ids,
        repairs=repairs,
        repair_prefix=repair_prefix,
    )
    result.message_results = message_results
    actual_ids = [str(getattr(item, "message_id", "") or "") for item in message_results]
    if (
        not expected_ids
        or len(message_results) != len(inputs)
        or len(set(expected_ids)) != len(expected_ids)
        or len(set(actual_ids)) != len(actual_ids)
        or set(actual_ids) != set(expected_ids)
    ):
        return

    by_id = {
        str(getattr(item, "message_id", "") or ""): item
        for item in message_results
    }
    ordered = [by_id[message_id] for message_id in expected_ids]
    if actual_ids != expected_ids:
        result.message_results = ordered
        _record_once(repairs, f"{repair_prefix}:restored_input_order")

    for input_item, output_item in zip(inputs, ordered, strict=True):
        expected_sequence = input_item.get("sequence")
        if getattr(output_item, "sequence", None) != expected_sequence:
            output_item.sequence = expected_sequence
            _record_once(
                repairs,
                f"{repair_prefix}:restored_sequence:{output_item.message_id}",
            )
        _restore_current_message_evidence(
            output_item,
            message_id=str(input_item.get("message_id") or ""),
            repairs=repairs,
            repair_prefix=repair_prefix,
        )


def _restore_current_message_evidence(
    output_item: Any,
    *,
    message_id: str,
    repairs: list[str],
    repair_prefix: str,
) -> None:
    """Restore provenance implied by a verified one-to-one batch envelope.

    Once every unique provider result has been matched to its exact input ID,
    the current message is server-owned provenance for every act/event returned
    in that result. This does not invent task semantics or cross-message links;
    all remaining evidence and ordering checks still run afterwards.
    """
    if not message_id:
        return
    intent_result = getattr(output_item, "intent_result", None)
    events = list(getattr(intent_result, "task_events", []) or [])
    acts = list(getattr(intent_result, "message_acts", []) or [])
    if intent_result is None:
        acts = list(getattr(output_item, "message_acts", []) or [])
    for kind, records in (("event", events), ("act", acts)):
        for index, record in enumerate(records):
            evidence = list(getattr(record, "evidence_message_ids", []) or [])
            if message_id in evidence:
                continue
            record.evidence_message_ids = [*evidence, message_id]
            _record_once(
                repairs,
                f"{repair_prefix}:restored_current_{kind}_evidence:"
                f"{message_id}:{index + 1}",
            )


def _deduplicate_equivalent_results(
    message_results: list[Any],
    *,
    expected_ids: list[str],
    repairs: list[str],
    repair_prefix: str,
) -> list[Any]:
    """Remove only byte-equivalent semantic duplicates for an expected ID.

    Some structured-output providers occasionally repeat an array element while
    still returning every requested message.  Dropping a repeated envelope is
    safe only when its semantic payload is exactly the same; conflicting
    duplicates, missing IDs, and invented IDs continue to fail validation and
    use the strict-serial fallback.
    """
    if len(set(expected_ids)) != len(expected_ids):
        return message_results
    expected = set(expected_ids)
    by_id: dict[str, Any] = {}
    deduplicated: list[Any] = []
    duplicate_ids: list[str] = []
    for item in message_results:
        message_id = str(getattr(item, "message_id", "") or "")
        if message_id not in expected:
            return message_results
        previous = by_id.get(message_id)
        if previous is None:
            by_id[message_id] = item
            deduplicated.append(item)
            continue
        if _semantic_payload(previous) != _semantic_payload(item):
            return message_results
        duplicate_ids.append(message_id)

    if not duplicate_ids or set(by_id) != expected:
        return message_results
    for message_id in dict.fromkeys(duplicate_ids):
        _record_once(
            repairs,
            f"{repair_prefix}:deduplicated_equivalent_result:{message_id}",
        )
    return deduplicated


def _semantic_payload(item: Any) -> Any:
    if hasattr(item, "model_dump"):
        return item.model_dump(exclude={"message_id", "sequence"})
    if isinstance(item, dict):
        return {
            key: value
            for key, value in item.items()
            if key not in {"message_id", "sequence"}
        }
    return item


def _record_once(repairs: list[str], value: str) -> None:
    if value not in repairs:
        repairs.append(value)
