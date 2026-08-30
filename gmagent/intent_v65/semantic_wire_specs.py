from __future__ import annotations

"""Version-specific semantic transport assembly."""

from dataclasses import dataclass
from typing import Any, Callable

from .contracts import UnifiedIntentBatchV65
from .output_budget import semantic_output_budget
from .parser import parse_partial_v65_output
from .prompt import semantic_instructions
from .schema_validation import validate_schema_data
from .semantic_provider_payload_v692 import compact_semantic_provider_payload
from .semantic_schema_scope import scoped_semantic_schema
from .semantic_wire_codec_v693 import compact_semantic_schema, parse_compact_semantic_output
from .semantic_wire_v611 import build_typed_semantic_schema, parse_typed_semantic_output
from .semantic_wire_v69 import build_sparse_semantic_schema, parse_sparse_semantic_output
from .wire_version import semantic_wire_version


@dataclass(frozen=True)
class SemanticWireSpec:
    version: str
    schema: dict[str, Any]
    instructions: str
    output_name: str
    max_output_tokens: int | None
    provider_payload: dict[str, Any]
    parse_output: Callable[[str], UnifiedIntentBatchV65]
    domain_schema: dict[str, Any] | None = None


def semantic_wire_spec(payload: dict[str, Any]) -> SemanticWireSpec:
    version = semantic_wire_version()
    provider_payload = compact_semantic_provider_payload(payload)
    if version == "6.11":
        schema = build_typed_semantic_schema(payload)
        return _spec(
            version, schema, payload, provider_payload,
            "gm_agent_semantic_observation_v611",
            lambda raw: parse_typed_semantic_output(raw, payload, schema),
        )
    if version == "6.9.3":
        domain_schema = build_sparse_semantic_schema(payload)
        schema = compact_semantic_schema(domain_schema)
        return _spec(
            version, schema, payload, provider_payload,
            "gm_agent_semantic_observation_v693",
            lambda raw: parse_compact_semantic_output(raw, payload, domain_schema),
            domain_schema=domain_schema,
        )
    if version == "6.9":
        schema = build_sparse_semantic_schema(payload)
        return _spec(
            version, schema, payload, provider_payload,
            "gm_agent_semantic_observation_v692",
            lambda raw: parse_sparse_semantic_output(raw, payload, schema),
        )
    schema = scoped_semantic_schema(payload)
    item_schema = schema["properties"]["message_results"]["items"]
    return SemanticWireSpec(
        version=version,
        schema=schema,
        instructions=semantic_instructions(version, payload),
        output_name="gm_agent_semantic_observation_v65",
        max_output_tokens=None,
        provider_payload=payload,
        parse_output=lambda raw: parse_partial_v65_output(
            raw, payload,
            item_validator=lambda item: validate_schema_data(
                item, item_schema,
                error_prefix="semantic_provider_schema_mismatch",
            ),
        ),
    )


def _spec(
    version: str,
    schema: dict[str, Any],
    payload: dict[str, Any],
    provider_payload: dict[str, Any],
    output_name: str,
    parse_output: Callable[[str], UnifiedIntentBatchV65],
    domain_schema: dict[str, Any] | None = None,
) -> SemanticWireSpec:
    return SemanticWireSpec(
        version=version,
        schema=schema,
        instructions=semantic_instructions(version, payload),
        output_name=output_name,
        max_output_tokens=semantic_output_budget(payload),
        provider_payload=provider_payload,
        parse_output=parse_output,
        domain_schema=domain_schema,
    )


__all__ = ["SemanticWireSpec", "semantic_wire_spec"]
