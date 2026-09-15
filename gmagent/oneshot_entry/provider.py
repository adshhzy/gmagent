"""One shared Observer call. Recovery uses raw messages and frozen fact-only code."""
from copy import deepcopy
import json

from ..intent_v65.call_aggregation import combine_call_meta
from ..intent_v65.contracts import UnifiedIntentBatchV65
from ..intent_v65.provider_transport import _mock_v65_result
from ..intent_v65.transport_recovery import failure_meta, transport_diagnostic
from ..intent_v65.retry_guidance import build_contract_retry_feedback
from ..intent_v65.semantic_identity_recovery import identity_options
from ..openai_compatible_chat import StructuredOutputError
from ..structured_llm import run_structured_skill
from ..protocol_compat.journal import invoke_with_compatibility
from ..protocol_compat import protocol_compat_enabled
from ..protocol_compat.recovery_context import rejected_proposal_context
from .wire import EntryResult, EntryWire
from .recovery import invoke_regular_recovery


async def run_entry_planner(payload: dict, *, force_mock: bool, model: str):
    wire = EntryWire(payload)
    if not wire.agents:
        from ..intent_v65.recovery import run_v65_intent_planner
        return await run_v65_intent_planner(payload, force_mock=force_mock, model=model)
    metas = []
    initial_diagnostics = []
    rejected_output = None
    try:
        result, meta = await invoke_with_compatibility(
            run_structured_skill, compat_kind="observation",
            payload=wire.legacy.provider_payload, instructions=wire.instructions,
            output_name="gm_agent_observer_narrow_n1", output_schema=wire.schema,
            parse_output=wire.parse, model=model, force_mock=force_mock,
            mock_factory=lambda p: EntryResult(_mock_v65_result(payload), {}),
            tool_description="Return original observations or one explicit new standalone task request.",
            retry_limit=0, retry_structured_output=False,
            max_output_tokens=wire.legacy.max_output_tokens,
        )
        initial_diagnostics = deepcopy(result.batch.invalid_message_results)
        if initial_diagnostics and (audit := (meta.get("protocol_compatibility") or {}).get("attempts")):
            rejected_output = audit[-1].get("original_output")
    except StructuredOutputError as exc:
        rejected_output = getattr(exc, "protocol_original_output", exc.output_text)
        result = EntryResult(UnifiedIntentBatchV65(message_results=[]), {})
        meta = failure_meta(exc, model)
        initial_diagnostics = [{"message_id": v["message_id"], "category": exc.category,
                                "error": str(exc)} for v in payload["messages"]]
    metas.append(meta)
    observations = {v.message_id: v for v in result.batch.message_results}
    valid = len(observations) + len(result.requests)
    unresolved = []
    # No effects have been applied. Failed messages are re-understood once;
    # failed request fields are never converted into purported observed facts.
    for source in payload["messages"]:
        msg_id = source["message_id"]
        if msg_id in observations or msg_id in result.requests:
            continue
        single = {**deepcopy(payload), "messages": [deepcopy(source)]}
        diagnostic = next((v for v in initial_diagnostics if v.get("message_id") == msg_id),
                          {"message_id": msg_id, "error": "missing_observation"})
        single["structured_retry_feedback"] = build_contract_retry_feedback(
            msg_id, diagnostic, identity_options=identity_options(payload))
        if protocol_compat_enabled():
            single["structured_retry_feedback"].update(rejected_proposal_context(
                rejected_output, payload["messages"], msg_id))
        try:
            recovered, retry_meta = await invoke_regular_recovery(
                single, force_mock=force_mock, model=model, retry_limit=0)
            observations.update({v.message_id: v for v in recovered.message_results})
            diagnostic = next((v for v in recovered.invalid_message_results
                               if v.get("message_id") == msg_id), diagnostic)
        except StructuredOutputError as exc:
            retry_meta = failure_meta(exc, model)
            diagnostic = transport_diagnostic(msg_id, exc)
        retry_meta["serial_fallback_for_message_id"] = msg_id
        metas.append(retry_meta)
        if msg_id not in observations:
            unresolved.append({**deepcopy(diagnostic), "message_id": msg_id,
                               "recovery_status": "narrow_entry_recovery_failed"})
    combined = combine_call_meta(metas)
    actual = 0 if combined.get("usedMock") or combined.get("used_mock") else sum(
        int(m.get("attempt_count") or 1) for m in metas)
    combined.update(semantic_wire_version="6.9", domain_contract_version="6.5",
        semantic_contract_version="6.5", pipeline="v696_narrow_entry_n1",
        semantic_source="observation_or_new_task", oneshot_requests=result.requests,
        provider_call_count=actual, unified_provider_call_count=actual,
        semantic_invocation_count=len(metas), serial_fallback_count=len(metas)-1,
        initial_valid_message_count=valid, initial_invalid_message_count=len(payload["messages"])-valid,
        initial_invalid_message_observations=initial_diagnostics,
        recovered_message_count=len(observations)+len(result.requests)-valid,
        unresolved_message_count=len(unresolved), unresolved_message_observations=unresolved,
        entry_instruction_chars=len(wire.instructions), output_token_budget=wire.legacy.max_output_tokens,
        provider_payload_chars=len(json.dumps(wire.legacy.provider_payload, ensure_ascii=False, separators=(",", ":"))),
        legacy_postprocessors_executed=0)
    return UnifiedIntentBatchV65(message_results=list(observations.values()),
                               invalid_message_results=unresolved), combined
