from __future__ import annotations

"""Offline isolation gates for the opt-in N1 one-shot entry candidate.

The legacy semantic/action contract is frozen at fb1451c1. These object IDs
are evidence, not a baseline to regenerate when a check fails. Git blob hashes
allow the same test to run from a source archive without a Git subprocess;
only platform line endings are normalized.

N1.2 explicitly changes two opt-in scheduling/schema hooks. Their exact diff
is removed below before checking the SAME original blobs; this is not a new
accepted baseline. All remaining bytes and every original Prompt stay frozen.
OFF equivalence and N1 behavior are tested in test_oneshot_entry_action_boundary.

The 2026-09-15 terminal Arbiter failure diagnostic hook is separately allowed below.
It only records failed calls and their available physical-call metadata; no
Prompt, decision, retry, or scheduling changes are permitted. Its exact bytes
are stripped before verifying the SAME original action_deliberation blob.

The 2026-09-15 user-authorized PC-1 protocol compatibility contract permits only
the three exact hooks below: Arbiter/revision calls gain lossless wire adaptation
and audit, while enabled PC-1 stops the legacy zero-delta readiness overwrite.
This deliberately changes malformed-output acceptance, not model decisions or
frozen gold labels. Removing these reviewed hooks must recover the SAME original
blobs; these exceptions do not authorize any Prompt, routing or action rewrite.

I1.2 lifecycle contracts add explicit, opt-in pre-inference hooks and pass trusted
exact-reference acknowledgement context to validation. Their reviewed inverses
live in separate files below; no historical blob or Prompt constant is replaced.
Legacy/inapplicable behavioral equivalence is separately covered by I1.2 tests.

I1.3 adds opt-in history context and typed lifecycle query affordances. Their
exact hooks are stripped before I1.2 hooks; the original blob hashes stay fixed.
"""

import hashlib
from pathlib import Path

import pytest
from i12_action_isolation_hooks import I12_ACTION_HOOKS
from i12_observation_isolation_hooks import I12_OBSERVATION_HOOKS
from i13_history_isolation_hooks import I13_HISTORY_HOOKS
from i14_contract_isolation_hooks import I14_CONTRACT_HOOKS
from i14r9_control_isolation_hooks import I14R9_CONTROL_HOOKS
from i17_instruction_isolation_hooks import I17_INSTRUCTION_HOOKS


BASELINE_COMMIT = "fb1451c1ecf4270c7d9c849205a56a458d9febad"
ROOT = Path(__file__).resolve().parents[1]
FROZEN_LEGACY_BLOBS = {
    "intent_shared/context.py": "c18808ad2c59b4d1dd951837929b9a77c6275b9b",
    "intent_shared/context_messages.py": "0652601225805fc06f99b6257576566f880c190b",
    "intent_shared/session_execution_context.py": "1e0e570c5664d92b2518b6f795ed95766b1dfcea",
    "intent_shared/work_fact_view.py": "1bfb5fcd12c9e40cba4b5c3e1fc68425a176c58c",
    "intent_shared/work_projection.py": "ce9b50ac568702be9c14d19803f103852a532b93",
    "intent_shared/work_ranking.py": "f282655cf99d17b345e3404068cbd68c55b065d7",
    "intent_shared/work_retrieval.py": "b2154beb2519a6a53cc0ecdf273f6e262086129a",
    "intent_v65/action_active_execution_consistency.py": "2b7ed9f8a0ce67463f4127a9748620cb3053bebd",
    "intent_v65/action_active_update_scope.py": "a20d1d2a7ea0b440555cc7ebe8511c1550936bad",
    "intent_v65/action_ambiguous_execution_scope.py": "e5e4cdb4d17bd1d09aba0baaf080ef748aeda479",
    "intent_v65/action_arbiter.py": "b80b90905dd36c76202a0865531a9c1217ede25e",
    "intent_v65/action_arbiter_prompt_v65.py": "e4e97e6cc1c9fd7f24bb3587381ca25b96105159",
    "intent_v65/action_arbitration_gate.py": "f6c42a6600197bc3249750fe4eb2ca0220d82cd0",
    "intent_v65/action_audit_wire_v694.py": "1d862a2541657c0bde2067a6c11baf04f8a006f0",
    "intent_v65/action_blocker_consistency.py": "29a3dc860ba65318f182062555e939ad4c93b171",
    "intent_v65/action_coherence.py": "3202992289832b24ab21beb536800e874db3328d",
    "intent_v65/action_context.py": "c1421f18fa14a1dbf824b7ac7dde412d53105608",
    "intent_v65/action_decision_validation.py": "8ab3dba2a7b2221d51988b67a4e81b2d466087c6",
    "intent_v65/action_deliberation.py": "2e3e68cecdaaa16e4d90a521228da12744d8373d",
    "intent_v65/action_effect_coherence.py": "936ef8220ff4ad220f616aa27d974bd3d3bdc23c",
    "intent_v65/action_envelope.py": "0516716bf0375d48e215646bd1012429cd1732e0",
    "intent_v65/action_evidence.py": "99bb79c765975462e219b253f44c3b59ef2cdf97",
    "intent_v65/action_execution_coverage.py": "7dd374707c53deb7562233af7eb0afc06dff82a5",
    "intent_v65/action_grounding.py": "1262be1bf0f71b1f12eb4bf16d34728190ee7994",
    "intent_v65/action_human_coverage_scope.py": "a13f188639dc88ccda63d3365c848d8093bbb6a7",
    "intent_v65/action_interaction_schema.py": "6c1ee4e513fb7853b95d8c587bb7477fc6d52bb1",
    "intent_v65/action_lifecycle_interaction_scope.py": "8fef462d433dd41e810c6fa865a6601827e44ac9",
    "intent_v65/action_lifecycle_prompt.py": "dd982ea96523639055c4c4d3c77b8025a83f8ba5",
    "intent_v65/action_lifecycle_schema.py": "3fc18dd10a84a3d01ff68969651f4333ab467774",
    "intent_v65/action_mixed_active_scope.py": "bff3d9ca0197fcc9709a988705ea3b5f3af95954",
    "intent_v65/action_no_agent_scope.py": "25d08ab9032a382d24be65af32f62ae39c7624c9",
    "intent_v65/action_noop_scope.py": "710c29c67393dd0cdbda121a069a1c3660e1861c",
    "intent_v65/action_payload_builder.py": "b65e0779bebde9ac1d05eb15bb161c63397f9e4a",
    "intent_v65/action_pipeline.py": "699d2537ebad4200531714f3626364c195fb8b66",
    "intent_v65/action_provider_payload_v691.py": "678f90bc8ddf46de16edc8490c210a4c541ba8d9",
    "intent_v65/action_provider_schema.py": "14979f8664d1fdad7b2de14873a130e1b0450398",
    "intent_v65/action_readiness_consistency.py": "839f01e6262226ff1c10642aea44f9d8fd73401b",
    "intent_v65/action_recovery_context.py": "460ab05702a6cd6ad252873de874c62e3913e7e7",
    "intent_v65/action_rejection_facts.py": "41b1454f93ef9d889ce8a2901ab6aa5302f7a11a",
    "intent_v65/action_repeat_consistency.py": "c43475446f09283ecafcfb67604990804e04da3d",
    "intent_v65/action_request_consistency.py": "6c4d039f3666342a749c40530fb81cae1efee6ce",
    "intent_v65/action_retry_context.py": "a44b558a32bd2039a0b00deffed447c31d90086e",
    "intent_v65/action_retry_schema.py": "d9bf1b8237361922e99bcadc59dd3a962a6b1849",
    "intent_v65/action_revision_authorization.py": "89d4ef4384f7a13a3dc3128e249c8398a00cee95",
    "intent_v65/action_revision_schema.py": "2e6315f0da507aad5a78678eae08d2e3fba9d82c",
    "intent_v65/action_revision_suggestion.py": "22e9081c5a59f95fa5304f4e71a557f80d3022bb",
    "intent_v65/action_revision_v65.py": "bd330650fe429e6d579b7ef54e9598ad11e886fc",
    "intent_v65/action_schema_access.py": "5b5deab8588300e1c11490d22f4a05f28f23df00",
    "intent_v65/action_schema_execution.py": "e6cc000f6145ba661ea788703c050169189e92e3",
    "intent_v65/action_schema_scope.py": "2b271b17fde78d38f8e85fe2e1fbc8cb4d0a633d",
    "intent_v65/action_semantic_coverage_scope.py": "8f03ac57af617a45f5c6a04695b31cfd2e0ae295",
    "intent_v65/action_start_consistency.py": "c3ac85b5e9e57cab042a6399623b45be933ff97c",
    "intent_v65/action_timing_consistency.py": "3b4ace0e05c7407dc08bb37944413cea1a76252c",
    "intent_v65/action_timing_schema.py": "9c090be2005f538fec2096772525ef3a4764cea6",
    "intent_v65/action_wire_codec_v693.py": "7c3c85b19a771a16d5650c93f272ae3c1ecb531f",
    "intent_v65/action_wire_contract.py": "dac3b75c4335e92742417689523e43530ff2fbd9",
    "intent_v65/action_wire_normalizer.py": "08ec9920f64ca6f447a381755de4f3c5aef2280e",
    "intent_v65/action_wire_v69.py": "b41696b843f3a50c70ca4038596c11175dd7effe",
    "intent_v65/contracts.py": "f7ddccc97c248e68d5a1e4daedeeb0471cefb146",
    "intent_v65/prompt.py": "87eba2a63940e72589d6f9fb81bd1675b14f9b43",
    "intent_v65/semantic_wire_schema_v69.py": "6f53a55f3083184506b8314a2116b25e02a4a061",
}

N12_OPT_IN_HOOKS = {
    "intent_v65/action_arbitration_gate.py": [
        ("from ..oneshot_entry.action_boundary import agent_interaction_reason\n", ""),
        ("    if action_payload and (reason := agent_interaction_reason(observation, action_payload)):\n"
         "        return reason\n", ""),
    ],
    "intent_v65/action_schema_scope.py": [
        ("from ..oneshot_entry.action_boundary import agent_interaction_reason\n", ""),
        ("    agent_interaction = agent_interaction_reason(observation, payload)\n", ""),
        ('        if agent_interaction != "agent_execution_request":\n'
         '            allowed_interaction.discard("request_authorization")\n',
         '        allowed_interaction.discard("request_authorization")\n'),
        ("    if not agent_interaction and is_covered_active_update(observation, payload):\n",
         "    if is_covered_active_update(observation, payload):\n"),
    ],
}

CALL_FAILURE_DIAGNOSTIC_HOOKS = {
    "intent_v65/action_deliberation.py": [
        ('            failure_meta = getattr(exc, "planner_meta", None)\n'
         '            if isinstance(failure_meta, dict):\n'
         '                merge_revision_meta(call_meta, failure_meta, phase="action_arbiter")\n'
         '            call_meta["action_call_failure"] = {\n'
         '                "phase": "action_arbiter", "type": type(exc).__name__,\n'
         '                "category": getattr(exc, "category", type(exc).__name__),\n'
         '                "usage_complete": bool(failure_meta.get("usage_complete",\n'
         '                    failure_meta.get("usage_available", False)))\n'
         '                    if isinstance(failure_meta, dict) else False,\n'
         '                "diagnostics": failure_meta if isinstance(failure_meta, dict) else None,\n'
         '            }\n', ""),
    ],
}


PROTOCOL_COMPATIBILITY_HOOKS = {
    "intent_v65/action_arbiter.py": [
        ("from ..protocol_compat.journal import invoke_with_compatibility\n", ""),
        ("    result, meta = await invoke_with_compatibility(\n"
         '        run_structured_skill, compat_kind="action", compat_delta_count=len(observation.task_deltas),\n'
         "        payload=provider_payload,\n",
         "    result, meta = await run_structured_skill(\n"
         "        provider_payload,\n"),
    ],
    "intent_v65/action_revision_v65.py": [
        ("from ..protocol_compat.journal import invoke_with_compatibility\n", ""),
        ("    result, meta = await invoke_with_compatibility(\n"
         '        run_structured_skill, compat_kind="action", compat_delta_count=len(observation.task_deltas), payload=payload,\n',
         "    result, meta = await run_structured_skill(\n"
         "        payload,\n"),
    ],
    "intent_v65/action_wire_normalizer.py": [
        ("from ..protocol_compat import protocol_compat_enabled\n", ""),
        ("    if task_delta_count == 0 and not protocol_compat_enabled():\n",
         "    if task_delta_count == 0:\n"),
    ],
}


@pytest.mark.parametrize("relative_path,expected_blob", FROZEN_LEGACY_BLOBS.items())
def test_n1_keeps_legacy_action_and_context_contracts_at_baseline(
    relative_path: str, expected_blob: str,
) -> None:
    data = (ROOT / "gmagent" / relative_path).read_bytes().replace(b"\r\n", b"\n")
    for hooks in (I17_INSTRUCTION_HOOKS, I14R9_CONTROL_HOOKS, I14_CONTRACT_HOOKS, I13_HISTORY_HOOKS, I12_ACTION_HOOKS, I12_OBSERVATION_HOOKS):
        for hook, original in hooks.get(relative_path, []):
            assert data.count(hook.encode()) == 1, "Reviewed lifecycle hook changed; explicit review required"
            data = data.replace(hook.encode(), original.encode(), 1)
    for hook, original in N12_OPT_IN_HOOKS.get(relative_path, []):
        assert data.count(hook.encode()) == 1, "N1.2 hook changed; explicit review required"
        data = data.replace(hook.encode(), original.encode(), 1)
    for hook, original in CALL_FAILURE_DIAGNOSTIC_HOOKS.get(relative_path, []):
        assert data.count(hook.encode()) == 1, "Call failure diagnostic hook changed; explicit review required"
        data = data.replace(hook.encode(), original.encode(), 1)
    for hook, original in PROTOCOL_COMPATIBILITY_HOOKS.get(relative_path, []):
        assert data.count(hook.encode()) == 1, "PC-1 compatibility hook changed; explicit review required"
        data = data.replace(hook.encode(), original.encode(), 1)
    header = f"blob {len(data)}\0".encode("ascii")
    actual_blob = hashlib.sha1(header + data).hexdigest()
    assert actual_blob == expected_blob, (
        f"gmagent/{relative_path} changed from the frozen {BASELINE_COMMIT} "
        "legacy contract. Keep N1 logic isolated; do not update the baseline."
    )
