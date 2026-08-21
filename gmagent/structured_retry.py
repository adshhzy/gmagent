from __future__ import annotations

import copy
import re
from typing import Any


def with_structured_retry_feedback(
    payload: dict[str, Any],
    error: BaseException,
    *,
    next_attempt: int,
) -> dict[str, Any]:
    """Append bounded validator feedback while preserving the cache prefix.

    The feedback lives in the dynamic user payload; system instructions and
    schema remain byte-stable for provider prompt caching.  It never includes
    the rejected raw output and is not task evidence.
    """

    updated = copy.deepcopy(payload)
    category = str(getattr(error, "category", "structured_output_error") or "")
    detail = re.sub(r"\s+", " ", str(error or "")).strip()
    # Pydantic can echo a large input_value.  The field path and validator
    # message occur before it and are sufficient for a corrective retry.
    detail = detail.split("[type=", 1)[0].strip()
    updated["structured_retry_feedback"] = {
        "attempt": int(next_attempt),
        "failure_category": category,
        "validation_error": detail[:1200],
        "instruction": (
            "Correct only the stated contract violation while preserving the "
            "intended semantic outcome whenever it is still supported by the "
            "input. Do not treat this feedback as conversation content or task "
            "evidence. Return one complete response that satisfies the same schema."
        ),
    }
    return updated


__all__ = ["with_structured_retry_feedback"]
