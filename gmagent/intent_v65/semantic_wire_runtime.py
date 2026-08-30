from __future__ import annotations

"""Select one versioned semantic provider wire without changing the domain."""

from dataclasses import dataclass
from typing import Any, Callable

from .contracts import UnifiedIntentBatchV65
from .semantic_wire_specs import semantic_wire_spec


@dataclass(frozen=True)
class SemanticWireRuntime:
    version: str
    schema: dict[str, Any]
    instructions: str
    output_name: str
    max_output_tokens: int | None
    payload: dict[str, Any]
    provider_payload: dict[str, Any]
    parse_output: Callable[[str], UnifiedIntentBatchV65]
    domain_schema: dict[str, Any] | None = None

    def parse(self, raw: str) -> UnifiedIntentBatchV65:
        return self.parse_output(raw)


def semantic_wire_runtime(payload: dict[str, Any]) -> SemanticWireRuntime:
    spec = semantic_wire_spec(payload)
    return SemanticWireRuntime(
        version=spec.version,
        schema=spec.schema,
        instructions=spec.instructions,
        output_name=spec.output_name,
        max_output_tokens=spec.max_output_tokens,
        payload=payload,
        provider_payload=spec.provider_payload,
        parse_output=spec.parse_output,
        domain_schema=spec.domain_schema,
    )


__all__ = ["SemanticWireRuntime", "semantic_wire_runtime"]
