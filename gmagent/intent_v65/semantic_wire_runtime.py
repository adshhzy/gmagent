from __future__ import annotations

"""Select one versioned semantic provider wire without changing the domain."""

from dataclasses import dataclass
from typing import Any

from .contracts import UnifiedIntentBatchV65
from .output_budget import semantic_output_budget
from .parser import parse_partial_v65_output
from .prompt import semantic_instructions
from .semantic_provider_payload_v692 import compact_semantic_provider_payload
from .schema_validation import validate_schema_data
from .semantic_schema_scope import scoped_semantic_schema
from .semantic_wire_v69 import (
    build_sparse_semantic_schema, parse_sparse_semantic_output,
)
from .semantic_wire_codec_v693 import (
    compact_semantic_schema, parse_compact_semantic_output,
)
from .wire_version import semantic_wire_version


@dataclass(frozen=True)
class SemanticWireRuntime:
    version: str
    schema: dict[str, Any]
    instructions: str
    output_name: str
    max_output_tokens: int | None
    payload: dict[str, Any]
    provider_payload: dict[str, Any]
    domain_schema: dict[str, Any] | None = None

    def parse(self, raw: str) -> UnifiedIntentBatchV65:
        if self.version == "6.9.3":
            return parse_compact_semantic_output(
                raw,
                self.payload,
                self.domain_schema or {},
            )
        if self.version == "6.9":
            return parse_sparse_semantic_output(raw, self.payload, self.schema)
        return parse_partial_v65_output(
            raw,
            self.payload,
            item_validator=lambda item: validate_schema_data(
                item,
                self.schema["properties"]["message_results"]["items"],
                error_prefix="semantic_provider_schema_mismatch",
            ),
        )


def semantic_wire_runtime(payload: dict[str, Any]) -> SemanticWireRuntime:
    version = semantic_wire_version()
    from ..lifecycle_contract.instruction_context import marked_ids
    if marked_ids(payload) and version not in {"6.9", "6.9.3"}:
        raise ValueError("complete_instruction_requires_sparse_semantic_wire")
    if version == "6.9.3":
        domain_schema = build_sparse_semantic_schema(payload)
        return SemanticWireRuntime(
            version=version,
            schema=compact_semantic_schema(domain_schema),
            instructions=semantic_instructions(version, payload),
            output_name="gm_agent_semantic_observation_v693",
            max_output_tokens=semantic_output_budget(payload),
            payload=payload,
            provider_payload=compact_semantic_provider_payload(payload),
            domain_schema=domain_schema,
        )
    if version == "6.9":
        return SemanticWireRuntime(
            version=version,
            schema=build_sparse_semantic_schema(payload),
            instructions=semantic_instructions(version, payload),
            output_name="gm_agent_semantic_observation_v692",
            max_output_tokens=semantic_output_budget(payload),
            payload=payload,
            provider_payload=compact_semantic_provider_payload(payload),
        )
    return SemanticWireRuntime(
        version=version,
        schema=scoped_semantic_schema(payload),
        instructions=semantic_instructions(version, payload),
        output_name="gm_agent_semantic_observation_v65",
        max_output_tokens=None,
        payload=payload,
        provider_payload=payload,
    )


__all__ = ["SemanticWireRuntime", "semantic_wire_runtime"]
