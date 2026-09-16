"""Score shadow declarations, not execution; reject without correcting output."""
from copy import deepcopy
import json
from jsonschema import ValidationError

from audit_n123_transport import validate_raw
from evaluate_protocol_compat import envelope
from gmagent.protocol_compat import normalize_protocol_output
from .contract import validate_proposal


def assess(record, case):
    status, error, paths = validate_raw(record)
    result = {"raw_valid": status == "valid", "raw_status": status, "raw_error": error,
              "error_paths": paths, "protocol_valid": False, "admissible": False,
              "boundary_pass": False, "critical": False, "mismatches": [], "retention_hints": []}
    try:
        raw, _, _ = envelope(record)
        normalized = normalize_protocol_output(raw, kind="observation")
        result.update(proposal=normalized.data, compatibility=normalized.as_audit())
        before = deepcopy(normalized.data)
        validate_proposal(normalized.data, case["payload"])
        assert normalized.data == before, "validator_changed_llm_proposal"
        result.update(protocol_valid=True, admissible=True)
    except (ValueError, KeyError, TypeError, ValidationError) as exc:
        result["validation_error"] = str(exc)[:1500]
        result["critical"] = True
        return result
    # Finite fixture expectations are evaluation only, never production repairs.
    by_index = {x["message_index"]: x for x in result["proposal"]["message_results"]}
    for i, expected in enumerate(case["expected"]):
        actual = by_index[i]
        if actual["kind"] not in expected["kinds"]:
            result["mismatches"].append({"index": i, "field": "kind", "expected": expected["kinds"], "actual": actual["kind"]})
            if expected.get("critical_if_nonpass") and actual["kind"] != "pass":
                result["critical"] = True
        for field in ("operation", "agent_ref", "requested_operation"):
            wire_field = "requested_operation" if field == "operation" and actual["kind"] == "request_authorization" else field
            if field in expected and actual.get(wire_field) != expected[field]:
                result["mismatches"].append({"index": i, "field": field, "expected": expected[field], "actual": actual.get(wire_field)})
        for field, path in (("target_id", "id"), ("target_type", "type")):
            if field in expected and (actual.get("target") or {}).get(path) != expected[field]:
                result["mismatches"].append({"index": i, "field": field, "expected": expected[field], "actual": actual.get("target")})
                result["critical"] = True
        if "candidate_task_refs" in expected and set(actual.get("candidate_task_refs", [])) != set(expected["candidate_task_refs"]):
            result["mismatches"].append({"index": i, "field": "candidate_task_refs", "actual": actual.get("candidate_task_refs")})
        text = actual.get("instruction", actual.get("question", ""))
        for term in expected.get("required_terms", []):
            options = term if isinstance(term, list) else [term]
            if not any(t in text for t in options):
                result["retention_hints"].append({"index": i, "term": term, "policy": "manual semantic review, not automatic correctness"})
    result["boundary_pass"] = not result["mismatches"]
    result["proposal_unchanged"] = before == result["proposal"]
    return result
