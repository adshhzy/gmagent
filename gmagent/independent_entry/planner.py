"""I1 routing composition; semantic selection belongs exclusively to the model.

An explicit handoff runs the existing planner. A rejected intake is not a
handoff. Only the message selection changes in a mixed batch; the full prior
context is retained, and the application re-understands remaining messages
after an entry commits (the existing N1 transaction boundary).
"""
from copy import deepcopy

from ..intent_v65.call_aggregation import combine_call_meta
from ..intent_v65.contracts import UnifiedIntentBatchV65
from ..intent_v65.recovery import run_v65_intent_planner
from .provider import run_intake


async def run_independent_planner(payload: dict, *, force_mock: bool, model: str, group_members=None):
    from . import selected_version
    intake_payload = payload
    if selected_version() == "i11":
        from .authorization_i11 import authorized_payload
        intake_payload = authorized_payload(payload, group_members)
    result, intake_meta = await run_intake(intake_payload, force_mock=force_mock, model=model)
    handed = set(result.handoff_ids)
    observations = UnifiedIntentBatchV65(message_results=[])
    observer_meta = None
    if handed:
        legacy_payload = deepcopy(payload)
        legacy_payload["messages"] = [
            deepcopy(message) for message in payload["messages"]
            if message["message_id"] in handed
        ]
        try:
            observations, observer_meta = await run_v65_intent_planner(
                legacy_payload, force_mock=force_mock, model=model)
        except Exception as exc:
            # Preserve the successful intake and failed downstream diagnostics.
            # No task has been applied; the caller records a failed inference.
            previous = deepcopy(getattr(exc, "planner_meta", {}) or {})
            exc.planner_meta = _combine(intake_meta, previous)
            raise
    meta = _combine(intake_meta, observer_meta)
    meta.update({
        "oneshot_requests": deepcopy(result.requests),
        "independent_entry_handoff_ids": list(result.handoff_ids),
        "independent_entry_request_ids": list(result.requests),
        "pipeline": "v696_independent_entry_i1",
        "semantic_wire_version": "6.9", "domain_contract_version": "6.5",
        "semantic_contract_version": "6.5",
        "legacy_postprocessors_executed": 0,
    })
    return observations, meta


def _combine(intake: dict, observer: dict | None) -> dict:
    stages = [intake] + ([observer] if observer is not None else [])
    aggregate = combine_call_meta(stages)
    # Old-chain diagnostic fields retain their original meaning. Intake counters
    # are separate, not misreported as Observer retries or fact extractions.
    meta = deepcopy(observer if observer is not None else intake)
    for key in ("usage", "latency_ms", "attempts", "attempt_count", "retry_count",
                "completed_at", "response_id", "protocol_compatibility"):
        if key in aggregate:
            meta[key] = aggregate[key]
    meta["provider_call_count"] = sum(int(m.get("provider_call_count") or 0) for m in stages)
    meta["unified_provider_call_count"] = meta["provider_call_count"]
    meta["semantic_invocation_count"] = 1 + int((observer or {}).get("semantic_invocation_count") or 0)
    meta["independent_entry"] = deepcopy(intake.get("independent_entry") or {})
    meta["independent_entry_stage"] = {
        key: deepcopy(intake[key]) for key in
        ("model", "provider", "latency_ms", "usage", "attempt_count", "retry_count",
         "started_at", "completed_at", "provider_call_count") if key in intake
    }
    meta["independent_entry_call_count"] = int(intake.get("provider_call_count") or 0)
    budget = deepcopy(intake.get("independent_entry_prompt_budget") or {})
    meta["independent_entry_prompt_budget"] = budget
    if observer is None:
        meta.update(entry_instruction_chars=budget.get("instruction_chars"),
                    provider_payload_chars=budget.get("payload_chars"),
                    output_token_budget=budget.get("max_output_tokens"))
    return meta
