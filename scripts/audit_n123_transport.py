"""Offline independent raw transport/schema audit; no runtime or scorer imports."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path

import jsonschema
from narrow_entry_eval import percentile, save


def read(path):
    return json.loads(path.read_text("utf-8-sig"))


def rows(path):
    return [json.loads(line) for line in path.read_text("utf-8").splitlines() if line] if path.exists() else []


def validate_raw(row):
    body, response = row["request"], row.get("response")
    if not isinstance(response, dict):
        return "protocol", "response_not_object", []
    choices = response.get("choices")
    if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
        return "protocol", "invalid_choices", []
    message = choices[0].get("message")
    if not isinstance(message, dict) or message.get("refusal"):
        return "protocol", "invalid_message_or_refusal", []
    calls = message.get("tool_calls")
    calls = [calls] if isinstance(calls, dict) else calls
    if not isinstance(calls, list) or len(calls) != 1 or not isinstance(calls[0], dict):
        return "protocol", "invalid_tool_calls", []
    function = calls[0].get("function")
    schemas = {tool["function"]["name"]: tool["function"]["parameters"] for tool in body["tools"]}
    if not isinstance(function, dict) or function.get("name") not in schemas:
        return "protocol", "unexpected_tool_name", []
    value = function.get("arguments")
    try:
        value = json.loads(value) if isinstance(value, str) else value
    except ValueError as exc:
        return "json_arguments", str(exc), []
    schema = schemas[function["name"]]
    errors = list(jsonschema.validators.validator_for(schema)(schema).iter_errors(value))
    if errors:
        return "schema", errors[0].message[:600], [list(error.absolute_path) for error in errors]
    return "valid", None, []


def audit(root, report):
    ledger = read(root / "budget.json")
    result, all_sequences, all_tokens = {}, [], 0
    artifact_refs = []
    for arm in ("OFF", "N1"):
        network, pending, raw, messages, provider = [], [], [], [], []
        for directory in (root / arm).iterdir():
            if not directory.is_dir() or not (directory / "input.json").exists():
                continue  # c07_export contains no transport: never count duplicate HTTP.
            cid = read(directory / "input.json")["case"]["id"]
            for name, target in (("network_audit.jsonl", network), ("pending_request.jsonl", pending),
                                 ("transport_raw_io.jsonl", raw), ("message_effects.jsonl", messages),
                                 ("provider_io.jsonl", provider)):
                for row in rows(directory / name):
                    target.append({**row, "audit_case_id": cid, "audit_directory": str(directory)})
        seqs = [row["sequence"] for row in network]
        assert len(seqs) == len(set(seqs)) == len(pending) == len(raw)
        assert set(seqs) == {row["sequence"] for row in pending} == {row["sequence"] for row in raw}
        all_sequences.extend(seqs)
        raw_by_seq = {row["sequence"]: row for row in raw}
        validation = {row["sequence"]: validate_raw(row) for row in raw}
        stages, phase_first, extra_calls = Counter(), Counter(), Counter()
        for message in messages:
            grouped = defaultdict(list)
            for seq in range(message["first_request_sequence"], message["last_request_sequence"] + 1):
                request = raw_by_seq[seq]["request"]
                name = request["tools"][0]["function"]["name"]
                stage = "action_revision" if "action_revision" in name else "arbiter" if "action_arbiter" in name else "observer"
                stages[name] += 1
                grouped[stage].append(seq)
            for stage, values in grouped.items():
                phase_first[stage + "_observed"] += 1
                phase_first[stage + "_first_raw_schema_valid"] += validation[values[0]][0] == "valid"
                extra_calls[stage] += len(values) - 1
        usages = [row["usage"] for row in network if isinstance(row.get("usage"), dict)]
        totals = {field: sum(usage.get(field, 0) for usage in usages) for field in (
            "prompt_tokens", "completion_tokens", "total_tokens", "prompt_cache_hit_tokens", "prompt_cache_miss_tokens")}
        all_tokens += totals["total_tokens"]
        native, cases, failed_attempts, action_errors, unresolved = Counter(), [], [], [], []
        response_attempt_ids, successful_attempt_ids = set(), set()
        action_rejections = []
        for path in (root / arm).glob("*/*/cases/*.json"):
            artifact = read(path)
            summary, snapshot = artifact["summary"], artifact["snapshot"]
            cid = summary["case_id"]
            assert cid not in cases
            cases.append(cid)
            artifact_refs.append({"arm": arm, "case_id": cid, "path": str(path),
                                  "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
            native["model_valid_cases"] += bool(summary.get("model_run_valid"))
            native["summary_completed_cases"] += summary.get("status") == "completed"
            for key, value in summary.get("reliability", {}).items():
                if type(value) is int:
                    native[key] += value
            for call in snapshot.get("llm_calls", []):
                label = {"case_id": cid, "message_id": call["message_id"]}
                for attempt in call.get("attempts", []):
                    if attempt.get("response_id"):
                        response_attempt_ids.add(attempt["response_id"])
                        if attempt.get("status") == "succeeded":
                            successful_attempt_ids.add(attempt["response_id"])
                    if attempt.get("status") == "failed":
                        failed_attempts.append({**label, **attempt})
                if call.get("action_decision_error"):
                    action_errors.append({**label, "error": call["action_decision_error"],
                        "call_failed": call.get("call_failed"), "provider_call_count": call.get("provider_call_count")})
                if call.get("unresolved_message_count"):
                    unresolved.append({**label, "initial": call.get("initial_invalid_message_observations"),
                                       "unresolved": call.get("unresolved_message_observations")})
                if call.get("initial_action_violation_codes"):
                    action_rejections.append({**label, "initial_codes": call["initial_action_violation_codes"],
                                              "final_codes": call.get("final_action_violation_codes")})
        missing_attempts = [row["sequence"] for row in raw if (row.get("response") or {}).get("id") not in response_attempt_ids]
        protocol_logs = [{"case_id": row["audit_case_id"], "error": row["error"],
                          "evidence": row["response"]["body"]}
                         for row in provider if row.get("response", {}).get("body", {}).get("protocol_error")]
        errors = [{"sequence": row["sequence"], "case_id": row["audit_case_id"],
                   "kind": validation[row["sequence"]][0], "error": validation[row["sequence"]][1],
                   "paths": validation[row["sequence"]][2]}
                  for row in raw if validation[row["sequence"]][0] != "valid"]
        semantic_only = []
        response_validation = {(row.get("response") or {}).get("id"): validation[row["sequence"]] for row in raw}
        for attempt in failed_attempts:
            if response_validation.get(attempt.get("response_id"), (None,))[0] == "valid":
                semantic_only.append({key: attempt.get(key) for key in ("case_id", "message_id", "response_id", "failure_category", "error")})
        result[arm] = {"physical_requests": len(network), "messages": len(messages), "case_artifacts": len(cases),
            "http_status_counts": dict(Counter(row.get("status") for row in network)),
            "transport_exception_counts": dict(Counter(row["exception_type"] for row in network if row.get("exception_type"))),
            "usage_observed_requests": len(usages), "tokens": totals,
            "input_cache_hit_ratio": totals["prompt_cache_hit_tokens"] / totals["prompt_tokens"],
            "native_reliability_sums": dict(native),
            "native_vs_physical_missing_request_count": len(network) - native["provider_requests"],
            "native_vs_physical_missing_tokens": totals["total_tokens"] - native["total_tokens"],
            "raw_validation_counts": dict(Counter(item[0] for item in validation.values())),
            "raw_errors": errors, "provider_protocol_errors": protocol_logs,
            "native_semantic_failures_with_raw_schema_valid": semantic_only,
            "native_action_errors": action_errors, "unresolved_observations": unresolved,
            "initial_action_validation_rejections": action_rejections,
            "raw_invalid_but_native_attempt_succeeded": [row["sequence"] for row in raw
                if (row.get("response") or {}).get("id") in successful_attempt_ids
                and validation[row["sequence"]][0] != "valid"],
            "native_failed_attempt_category_counts": dict(Counter(attempt["failure_category"] for attempt in failed_attempts)),
            "response_ids_not_in_native_attempt_history_sequences": missing_attempts,
            "physical_stage_calls": dict(stages), "phase_first_raw_schema": dict(phase_first),
            "additional_same_phase_physical_calls": dict(extra_calls),
            "additional_call_definition": "Physical calls beyond first observer/arbiter per message; includes recovery and revision, not an inferred retry cause.",
            "request_latency_ms": {"p50": percentile([row["duration_ms"] for row in network], .5),
                                   "p90": percentile([row["duration_ms"] for row in network], .9)},
            "message_latency_ms": {"p50": percentile([row["wall_duration_ms"] for row in messages], .5),
                                   "p90": percentile([row["wall_duration_ms"] for row in messages], .9)}}
    assert sorted(all_sequences) == list(range(1, ledger["physical_requests"] + 1))
    assert all_tokens == ledger["reported_total_tokens"]
    save(report, {"schema": "n123-independent-transport-audit.1", "arms": result,
        "ledger": ledger, "ledger_tokens_match": True, "all_physical_sequences_once": True,
        "artifact_references": artifact_refs, "llm_calls_performed": 0,
        "warning": "Native model_valid may conceal action errors; raw JSON schema valid is not semantic correctness. Exported c07 contributes only its original snapshot/summary, not duplicate HTTP."}, exclusive=True)
    print(json.dumps({arm: {key: row[key] for key in ("physical_requests", "messages", "tokens",
        "native_reliability_sums", "raw_validation_counts", "additional_same_phase_physical_calls", "message_latency_ms")}
        for arm, row in result.items()}, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    audit(args.root.resolve(), args.report.resolve())
