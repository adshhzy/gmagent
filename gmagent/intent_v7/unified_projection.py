from __future__ import annotations

"""Validate and project one V7.3 provider result into native domain facts."""

from typing import Any

from jsonschema import Draft202012Validator
from pydantic import ValidationError

from ..domain_contracts import ObservedTaskDelta, SemanticObservation
from ..domain_contracts.task_contract_v7_operations import (
    NativeTaskContractCompilation,
)
from ..intent_shared.semantic_contracts import UnifiedSemanticBatch
from ..openai_compatible_chat import StructuredOutputError, normalize_json_output
from .boundary import native_contract_boundary, native_contract_work_ref
from .unified_event_projection import (
    append_message_act,
    message_id_for_index,
    project_context_link,
    project_observed_delta,
    split_optional_ref,
    split_required_ref,
)
from .unified_contract import UnifiedNativeContractBodyV73
from .unified_context import directory_refs, native_fact_index, visible_evidence_ids
from .unified_transport import decode_unified_json, normalize_empty_channels
from .validation import validate_native_contract_references


def parse_unified_native_output(
    raw: str,
    payload: dict[str, Any],
    output_schema: dict[str, Any],
) -> UnifiedSemanticBatch:
    data, repairs = decode_unified_json(raw)

    item_schema = dict(output_schema["properties"]["message_results"]["items"])
    item_schema["$defs"] = output_schema.get("$defs") or {}
    validator = Draft202012Validator(item_schema)
    valid: list[SemanticObservation] = []
    invalid: list[dict[str, Any]] = []
    seen: set[int] = set()
    for item_index, source in enumerate(data["message_results"]):
        message_index = source.get("message_index") if isinstance(source, dict) else None
        message_id = message_id_for_index(payload, message_index)
        try:
            if not isinstance(source, dict):
                raise ValueError("message observation must be an object")
            normalized = normalize_empty_channels(
                source, item_schema, repairs, item_index,
            )
            errors = sorted(
                validator.iter_errors(normalized),
                key=lambda item: list(item.path),
            )
            if errors:
                first = errors[0]
                path = ".".join(str(value) for value in first.path)
                raise ValueError(f"{path}:{first.message}" if path else first.message)
            if not isinstance(message_index, int):
                raise ValueError(f"unknown_message_index:{message_index}")
            if message_index in seen:
                raise ValueError(f"duplicate_message_index:{message_index}")
            observation = _project_item(normalized, payload)
        except (ValidationError, ValueError) as exc:
            invalid.append({
                "message_id": message_id,
                "item_index": item_index,
                "category": "unified_native_schema_validation",
                "error": str(exc),
                "invalid_observation": source,
            })
            continue
        seen.add(message_index)
        valid.append(observation)
    return UnifiedSemanticBatch(
        message_results=valid,
        invalid_message_results=invalid,
        transport_repairs=list(dict.fromkeys(repairs)),
    )


def _project_item(
    source: dict[str, Any], payload: dict[str, Any],
) -> SemanticObservation:
    message_index = int(source["message_index"])
    message_id = message_id_for_index(payload, message_index)
    acts = []
    deltas: list[ObservedTaskDelta] = []
    contracts = []
    for event in source.get("ephemeral_events") or []:
        append_message_act(acts, event["act"], message_id)
    for event in source.get("new_work_events") or []:
        append_message_act(acts, event["act"], message_id)
        parent_type, parent_id = split_optional_ref(event.get("parent_work_ref"))
        delta = project_observed_delta(
            event["delta"], message_id,
            event_type="create", link_type="new_intent", link_id=None,
            parent_type=parent_type, parent_id=parent_id,
        )
        deltas.append(delta)
        contracts.append(
            _project_contract(event["delta"]["native_contract"], len(deltas) - 1, delta)
        )
    for event in source.get("existing_work_events") or []:
        append_message_act(acts, event["act"], message_id)
        link_type, link_id = split_required_ref(event["work_ref"])
        delta = project_observed_delta(
            event["delta"], message_id,
            event_type=event["event_type"], link_type=link_type, link_id=link_id,
            parent_type=None, parent_id=None,
        )
        deltas.append(delta)
        contracts.append(
            _project_contract(event["delta"]["native_contract"], len(deltas) - 1, delta)
        )

    compilation = NativeTaskContractCompilation(contracts=tuple(contracts))
    _validate_contract_ownership(payload, deltas, contracts)
    fact_ids, fact_kinds = native_fact_index(payload)
    validate_native_contract_references(
        compilation,
        evidence_ids=visible_evidence_ids(payload),
        fact_ids=fact_ids,
        fact_kinds=fact_kinds,
        member_refs=directory_refs(payload),
    )
    links = tuple(
        project_context_link(item, payload)
        for item in source.get("context_links") or []
    )
    return SemanticObservation(
        message_id=message_id,
        execution_followup=source.get("execution_followup") or "none",
        reference_resolution=source["reference_resolution"],
        human_followup_state=source["human_followup_state"],
        message_acts=tuple(acts),
        task_deltas=tuple(deltas),
        context_links=links,
        native_task_contracts=compilation.contracts,
    )


def _project_contract(
    raw: dict[str, Any], delta_index: int, delta: ObservedTaskDelta,
):
    provider = UnifiedNativeContractBodyV73.model_validate(raw)
    return provider.to_domain(
        delta_index=delta_index,
        boundary=native_contract_boundary(delta),
        event_evidence_message_ids=tuple(delta.evidence_message_ids),
    )


def _validate_contract_ownership(
    payload: dict[str, Any],
    deltas: list[ObservedTaskDelta],
    contracts: list[Any],
) -> None:
    states = payload.get("current_native_contracts") or []
    for delta, contract in zip(deltas, contracts, strict=True):
        if delta.link_type == "new_intent" and not any(
            fact.kind == "title" for fact in contract.facts
        ):
            raise ValueError(
                f"v73_create_requires_native_title:{contract.delta_index}"
            )
        work_ref = native_contract_work_ref(delta)
        allowed = {
            str(item.get("fact_id"))
            for state in states
            if isinstance(state, dict) and work_ref in {
                str(state.get("work_ref") or ""),
                str(state.get("resolved_work_ref") or ""),
            }
            for item in state.get("facts") or []
            if isinstance(item, dict) and item.get("fact_id")
        }
        targets = {
            operation.target_fact_id
            for operation in contract.iter_operations()
            if getattr(operation, "target_fact_id", None)
        }
        unknown = targets - allowed
        if unknown:
            raise ValueError(
                "v73_cross_work_or_unknown_fact_target:"
                + ",".join(sorted(unknown))
            )


def _structured_error(message: str, raw: str) -> StructuredOutputError:
    return StructuredOutputError(
        f"invalid V7.3 schema: {message}",
        category="schema_validation_failed",
        response_meta={},
        output_text=raw,
    )


__all__ = ["parse_unified_native_output"]
