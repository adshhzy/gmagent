"""Shared withdrawal veto for current and historical visualization evidence."""
from collections.abc import Mapping, Sequence


_REVOKED = {"withdrawn", "deleted", "retracted", "recalled"}


def is_readable_message(record: object) -> bool:
    """Lifecycle/withdrawal markers are independent: one veto wins.

    This tests availability, not semantic support or the presence of message
    text. Callers still bind each fact to its own nonempty source content.
    Delivery statuses (such as sent) are not business lifecycle markers.
    """
    if not isinstance(record, Mapping):
        return False
    metadata = record.get("metadata")
    metadata = metadata if isinstance(metadata, Mapping) else {}
    if any(record.get(flag) or metadata.get(flag)
           for flag in ("withdrawn", "deleted", "is_withdrawn", "is_deleted")):
        return False
    if str(record.get("status") or "").lower() in _REVOKED:
        return False
    for key in ("lifecycleStatus", "lifecycle_status"):
        value = metadata.get(key)
        if value is not None and str(value).strip().lower() not in {"", "active"}:
            return False
    return True


def readable_message_index(records: Sequence[dict]) -> dict[str, dict]:
    """An active duplicate must not resurrect a withdrawn message with that ID."""
    withdrawn = {str(record.get("id")) for record in records
                 if isinstance(record, Mapping) and record.get("id")
                 and not is_readable_message(record)}
    return {str(record["id"]): record for record in records
            if isinstance(record, Mapping) and record.get("id")
            and str(record["id"]) not in withdrawn and is_readable_message(record)}
