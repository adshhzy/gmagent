from __future__ import annotations

"""One bounded JSON loader shared by versioned provider-wire codecs."""

import json
from typing import Any

from ..openai_compatible_chat import StructuredOutputError, normalize_json_output
from ..structured_output_normalizer import repair_common_structured_json_syntax


def load_wire_json(
    raw: str,
    *,
    version: str,
    repair_missing_property_separators: bool = False,
) -> Any:
    try:
        text = normalize_json_output(raw)
    except (json.JSONDecodeError, ValueError):
        text = repair_common_structured_json_syntax(
            raw,
            repair_missing_property_separators=repair_missing_property_separators,
        )
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise StructuredOutputError(
            f"invalid {version} JSON: {exc}", category="invalid_json",
            response_meta={}, output_text=raw, error_position=exc.pos,
        ) from exc


__all__ = ["load_wire_json"]
