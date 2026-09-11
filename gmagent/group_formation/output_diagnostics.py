from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Callable
from typing import Any, Generic, TypeVar

from pydantic import ValidationError


T = TypeVar("T")
_FINISH_REASONS = {"stop", "length", "tool_calls", "function_call", "content_filter", "incomplete"}


class OutputParseRecorder(Generic[T]):
    """Per-provider-attempt parsing observation with no prompt/output retention.

    A provider call that never reaches its parser is unobserved, not a successful
    structured response. Transport syntax repairs may recover the business result
    but do not count as a valid unmodified first output. Instantiate once per
    attempt; never share a recorder across concurrent requests.
    """

    def __init__(self, parser: Callable[[str], T], schema_version: str) -> None:
        self.parser = parser
        self._observation: dict[str, Any] = {
            "schema_version": schema_version,
            "parse_attempted": False,
            "parse_success": None,
            "syntax_valid": None,
            "schema_valid": None,
            "core_schema_valid": None,
            "business_contract_valid": None,
            "authorization_valid": None,
            "failure_phase": None,
            "rejection_reason_codes": [],
            "authorization_rejections": [],
            "contract_rejections": [],
            "normalization_codes": [],
            "normalization_count": 0,
            "output_character_count": None,
            "output_sha256": None,
            "parse_duration_ms": None,
            "error_position": None,
            "failure_category": None,
            "validation_locations": [],
        }

    def parse(self, output_text: str) -> T:
        started = time.perf_counter()
        self._observation.update(
            parse_attempted=True, parse_success=False, schema_valid=False,
            output_character_count=len(output_text),
            output_sha256=hashlib.sha256(output_text.encode("utf-8")).hexdigest(),
        )
        syntax_position = None
        try:
            wrapped = re.fullmatch(r"\s*```(?:json)?\s*(.*?)\s*```\s*", output_text, re.I | re.S)
            json.loads(wrapped.group(1) if wrapped else output_text)
            self._observation["syntax_valid"] = True
        except json.JSONDecodeError as exc:
            syntax_position = exc.pos
            self._observation["syntax_valid"] = False
        try:
            result = self.parser(output_text)
        except json.JSONDecodeError as exc:
            self._observation.update(failure_category="structured_output_parse", error_position=exc.pos,
                                     failure_phase="syntax", rejection_reason_codes=["invalid_json"])
            raise
        except ValidationError as exc:
            self._observation.update(
                failure_category="structured_output_validation",
                validation_locations=[
                    {"location": [_safe_location(item) for item in issue["loc"]], "type": issue["type"]}
                    for issue in exc.errors(include_input=False, include_url=False, include_context=False)[:12]
                ],
            )
            self._add_protocol_observation(getattr(exc, "protocol_diagnostics", {}))
            if self._observation["core_schema_valid"] is None:
                self._observation.update(core_schema_valid=False, failure_phase="core_schema",
                                         rejection_reason_codes=["invalid_core_shape_or_value"])
            raise
        except Exception as exc:
            # Exception messages may contain user text, credentials or provider
            # payloads. Classification is enough for production diagnostics.
            self._observation["failure_category"] = "structured_output_contract"
            self._add_protocol_observation(getattr(exc, "protocol_diagnostics", {}))
            raise
        else:
            self._observation.update(parse_success=True, schema_valid=self._observation["syntax_valid"])
            self._add_protocol_observation(getattr(result, "_protocol_parse_diagnostics", {}))
            if not self._observation["syntax_valid"]:
                self._observation.update(failure_category="structured_output_repaired", error_position=syntax_position)
            return result
        finally:
            self._observation["parse_duration_ms"] = round((time.perf_counter() - started) * 1000, 3)

    def observation(self) -> dict[str, Any]:
        return {**self._observation, "validation_locations": [dict(item) for item in self._observation["validation_locations"]],
                "normalization_codes": list(self._observation["normalization_codes"]),
                "authorization_rejections": [dict(item) for item in self._observation["authorization_rejections"]],
                "contract_rejections": [{"fields": list(item["fields"]), "reason_code": item["reason_code"]} for item in self._observation["contract_rejections"]],
                "rejection_reason_codes": list(self._observation["rejection_reason_codes"])}

    def _add_protocol_observation(self, diagnostics: dict[str, Any]) -> None:
        for field in ("core_schema_valid", "business_contract_valid", "authorization_valid"):
            if isinstance(diagnostics.get(field), bool):
                self._observation[field] = diagnostics[field]
        if diagnostics.get("failure_phase") in {"core_schema", "business_contract", "authorization"}:
            self._observation["failure_phase"] = diagnostics["failure_phase"]
        # These codes are produced locally, but still whitelist every value:
        # arbitrary exception attributes are not a trusted log source.
        codes = {
            "conflicting_field_operations", "conflicting_list_operations", "inconsistent_count_bounds",
            "relative_requires_session", "readonly_action_with_changes", "selection_action_mismatch", "selection_number_missing",
            "invalid_core_shape_or_value", "evidence_not_in_source", "field_evidence_missing", "hypothetical_edit",
            "consultation_not_authorization", "negated_edit", "unchanged_field", "relative_basis_mismatch",
            "operation_polarity_mismatch", "policy_value_unproven", "policy_value_mismatch", "negated_value", "numeric_target_mismatch",
            "execution_deferred", "reported_instruction_not_authorized",
            "equivalent_action_name", "oversized_advisory_response_discarded", "keep_discarded",
            "redundant_kind_inferred", "current_scalar_noop_discarded",
            "current_selection_echo_discarded",
            "initial_current_scalar_noop_discarded",
            "contradictory_agent_membership", "contradictory_capability_requirements",
            "relative_currency_mismatch", "relative_arithmetic_mismatch", "source_currency_bound",
        }
        for field in ("rejection_reason_codes", "normalization_codes"):
            if isinstance(diagnostics.get(field), list):
                self._observation[field] = sorted({value for value in diagnostics[field] if isinstance(value, str) and value in codes})
        fields = {
            "constraints.minAgents", "constraints.maxAgents", "constraints.maxEstimatedCost", "constraints.currency",
            "constraints.language", "constraints.region", "constraints.networkAccess", "constraints.dataClassification",
            "constraints.maxToolEffect", "maxRecommendations", "optimizationPreference", "goal", "groupNameSuggestion",
            "requiredAgentIds", "excludedAgentIds", "requiredCapabilityIds", "optionalCapabilityIds", "excludedCapabilityIds",
            "deliverables", "preferredRoles",
        }
        rejections = diagnostics.get("authorization_rejections")
        if isinstance(rejections, list):
            self._observation["authorization_rejections"] = [
                {"change_index": item["change_index"], "field": item["field"], "operation": item["operation"], "reason_code": item["reason_code"]}
                for item in rejections[:12] if isinstance(item, dict)
                and isinstance(item.get("change_index"), int) and not isinstance(item["change_index"], bool)
                and 0 <= item["change_index"] < 12 and item.get("field") in fields
                and item.get("operation") in {"set", "add", "remove", "scale", "offset"} and item.get("reason_code") in codes
            ]
        conflicts = diagnostics.get("contract_rejections")
        if isinstance(conflicts, list):
            self._observation["contract_rejections"] = [
                {"fields": list(item["fields"]), "reason_code": item["reason_code"]}
                for item in conflicts[:12] if isinstance(item, dict) and isinstance(item.get("fields"), list)
                and 0 < len(item["fields"]) <= 5 and all(isinstance(field, str) and field in fields for field in item["fields"])
                and item.get("reason_code") in codes
            ]
        count = diagnostics.get("normalization_count")
        if isinstance(count, int) and not isinstance(count, bool) and 0 <= count <= 1000:
            self._observation["normalization_count"] = count


def _safe_location(value: Any) -> str | int:
    if isinstance(value, int):
        return value
    # Pydantic can put a caller-supplied dictionary key in an error location.
    # Keep only short schema-shaped names; never arbitrary text fragments.
    text = str(value)
    return text if re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]{0,63}", text) else "<field>"


def safe_provider_metadata(meta: dict[str, Any] | None) -> dict[str, Any]:
    """Whitelist provider observability; absence remains unknown."""
    meta = meta or {}
    reason = meta.get("finish_reason")
    response_id = meta.get("response_id")
    return {
        "finish_reason": reason if isinstance(reason, str) and reason in _FINISH_REASONS else ("unknown" if reason else None),
        "response_id": response_id if isinstance(response_id, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,200}", response_id) else None,
    }
