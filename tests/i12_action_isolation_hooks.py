"""Reviewed I1.2 Action hook inverses; original frozen blobs remain unchanged.

This is an explicit, finite source-diff allowance, not an auto-updated baseline.
Runtime behavioral equivalence is checked by test_i12_lifecycle_action_contract.
"""

I12_ACTION_HOOKS = {
    "intent_v65/action_arbiter.py": [
        (
            "from .schema_validation import validate_schema_data\nfrom .wire_version import action_wire_version\nfrom ..lifecycle_contract.prompt import lifecycle_instructions\nfrom ..lifecycle_contract.facts import acknowledgement_delta_indexes\n\n\n",
            "from .schema_validation import validate_schema_data\nfrom .wire_version import action_wire_version\n\n\n",
        ),
        (
            "        \"6.9\": ACTION_ARBITER_V69_INSTRUCTIONS,\n    }.get(wire_version, ACTION_ARBITER_V65_INSTRUCTIONS)\n    instructions = lifecycle_instructions(instructions, observation, payload)\n    provider_payload = (\n        compact_action_provider_payload(payload)\n",
            "        \"6.9\": ACTION_ARBITER_V69_INSTRUCTIONS,\n    }.get(wire_version, ACTION_ARBITER_V65_INSTRUCTIONS)\n    provider_payload = (\n        compact_action_provider_payload(payload)\n",
        ),
        (
            "        )\n        result = (\n            project_sparse_action(\n                data, observation,\n                acknowledgement_delta_indexes=acknowledgement_delta_indexes(observation, payload),\n            )\n            if sparse_wire\n            else parse_action_envelope_data(\n                data, acknowledgement_delta_indexes=acknowledgement_delta_indexes(observation, payload),\n            )\n        )\n        if result.message_id != observation.message_id:\n",
            "        )\n        result = (\n            project_sparse_action(data, observation)\n            if sparse_wire\n            else parse_action_envelope_data(data)\n        )\n        if result.message_id != observation.message_id:\n",
        ),
    ],
    "intent_v65/action_arbitration_gate.py": [
        (
            "from .action_ambiguous_execution_scope import has_ambiguous_active_execution_reference\nfrom ..oneshot_entry.action_boundary import agent_interaction_reason\nfrom ..lifecycle_contract.facts import lifecycle_action_scope\n\n\n",
            "from .action_ambiguous_execution_scope import has_ambiguous_active_execution_reference\nfrom ..oneshot_entry.action_boundary import agent_interaction_reason\n\n\n",
        ),
        (
            "    action_payload: dict[str, Any] | None = None,\n) -> str | None:\n    if action_payload and lifecycle_action_scope(observation, action_payload):\n        return \"i12_linked_execution_followup\"\n    if observation.execution_followup in _ACTIONABLE_EXECUTION_FOLLOWUPS:\n        return f\"execution_followup:{observation.execution_followup}\"\n",
            "    action_payload: dict[str, Any] | None = None,\n) -> str | None:\n    if observation.execution_followup in _ACTIONABLE_EXECUTION_FOLLOWUPS:\n        return f\"execution_followup:{observation.execution_followup}\"\n",
        ),
    ],
    "intent_v65/action_coherence.py": [
        (
            "    assessment: ParticipationAssessment,\n    proposals: ActionProposalSet,\n    *, acknowledgement_delta_indexes=frozenset(),\n) -> None:\n    interaction = proposals.interaction\n    validate_effect_exclusivity(\n        proposals, acknowledgement_delta_indexes=acknowledgement_delta_indexes,\n    )\n    actions = {\n        *((interaction.action,) if interaction is not None else ()),\n",
            "    assessment: ParticipationAssessment,\n    proposals: ActionProposalSet,\n) -> None:\n    interaction = proposals.interaction\n    validate_effect_exclusivity(proposals)\n    actions = {\n        *((interaction.action,) if interaction is not None else ()),\n",
        ),
    ],
    "intent_v65/action_effect_coherence.py": [
        (
            "\n\ndef validate_effect_exclusivity(\n    proposals: ActionProposalSet, *, acknowledgement_delta_indexes=frozenset(),\n) -> None:\n    interaction = proposals.interaction\n    if interaction is None:\n",
            "\n\ndef validate_effect_exclusivity(proposals: ActionProposalSet) -> None:\n    interaction = proposals.interaction\n    if interaction is None:\n",
        ),
        (
            "    interaction_work = set(interaction.source_delta_indexes)\n    for execution in proposals.execution:\n        overlap_indexes = interaction_work.intersection(execution.source_delta_indexes)\n        overlaps = bool(overlap_indexes)\n        if interaction.action in {\n            \"suggest_agent_task\", \"propose_execution_plan\",\n",
            "    interaction_work = set(interaction.source_delta_indexes)\n    for execution in proposals.execution:\n        overlaps = bool(\n            interaction_work.intersection(execution.source_delta_indexes)\n        )\n        if interaction.action in {\n            \"suggest_agent_task\", \"propose_execution_plan\",\n",
        ),
        (
            "            \"dispatch_agent\", \"decompose_task\", \"dispatch_execution_graph\",\n        }:\n            if (\n                interaction.action == \"direct_answer\"\n                and interaction.purpose == \"answer_request\"\n                and overlap_indexes.issubset(acknowledgement_delta_indexes)\n            ):\n                continue\n            raise ValueError(\n                \"one work cannot be both outwardly discussed and executed now\"\n",
            "            \"dispatch_agent\", \"decompose_task\", \"dispatch_execution_graph\",\n        }:\n            raise ValueError(\n                \"one work cannot be both outwardly discussed and executed now\"\n",
        ),
    ],
    "intent_v65/action_envelope.py": [
        (
            "\"\"\"Wire envelope for an auditable participation and action decision.\"\"\"\n\nfrom pydantic import BaseModel, ConfigDict, ValidationInfo, model_validator\n\nfrom ..domain_contracts import (\n",
            "\"\"\"Wire envelope for an auditable participation and action decision.\"\"\"\n\nfrom pydantic import BaseModel, ConfigDict, model_validator\n\nfrom ..domain_contracts import (\n",
        ),
        (
            "\n    @model_validator(mode=\"after\")\n    def require_coherent_participation(self, info: ValidationInfo) -> \"ActionDecisionEnvelope\":\n        validate_action_decision_coherence(\n            self.participation, self.proposals,\n            acknowledgement_delta_indexes=(info.context or {}).get(\n                \"acknowledgement_delta_indexes\", frozenset(),\n            ),\n        )\n        return self\n\n",
            "\n    @model_validator(mode=\"after\")\n    def require_coherent_participation(self) -> \"ActionDecisionEnvelope\":\n        validate_action_decision_coherence(self.participation, self.proposals)\n        return self\n\n",
        ),
        (
            "\n\ndef parse_action_envelope_data(\n    data: dict, *, acknowledgement_delta_indexes=frozenset(),\n) -> ActionDecisionEnvelope:\n    \"\"\"Map the flat provider wire contract to the nested domain contract.\"\"\"\n\n    context = {\"acknowledgement_delta_indexes\": acknowledgement_delta_indexes}\n    if \"proposals\" in data:\n        return ActionDecisionEnvelope.model_validate(data, context=context)\n    v64_keys = {\"message_id\", \"participation\", \"interaction\", \"execution\"}\n    v65_keys = {\n",
            "\n\ndef parse_action_envelope_data(data: dict) -> ActionDecisionEnvelope:\n    \"\"\"Map the flat provider wire contract to the nested domain contract.\"\"\"\n\n    if \"proposals\" in data:\n        return ActionDecisionEnvelope.model_validate(data)\n    v64_keys = {\"message_id\", \"participation\", \"interaction\", \"execution\"}\n    v65_keys = {\n",
        ),
        (
            "            \"execution\": execution,\n        },\n    }, context=context)\n__all__ = [\"ActionDecisionEnvelope\", \"mock_action_envelope\", \"parse_action_envelope_data\"]\n",
            "            \"execution\": execution,\n        },\n    })\n__all__ = [\"ActionDecisionEnvelope\", \"mock_action_envelope\", \"parse_action_envelope_data\"]\n",
        ),
    ],
    "intent_v65/action_lifecycle_interaction_scope.py": [
        (
            "\nfrom typing import Any\nfrom ..lifecycle_contract.facts import lifecycle_action_scope\n\n\n",
            "\nfrom typing import Any\n\n\n",
        ),
        (
            "    schema: dict[str, Any], observation: Any, payload: dict[str, Any],\n) -> None:\n    if lifecycle_action_scope(observation, payload):\n        return\n    if (\n        observation.execution_followup\n",
            "    schema: dict[str, Any], observation: Any, payload: dict[str, Any],\n) -> None:\n    if (\n        observation.execution_followup\n",
        ),
    ],
    "intent_v65/action_payload_builder.py": [
        (
            "from .contracts import SemanticObservation\nfrom .execution_envelope_scope import scoped_runtime_facts\nfrom ..lifecycle_contract.facts import attach_lifecycle_facts\n\n\n",
            "from .contracts import SemanticObservation\nfrom .execution_envelope_scope import scoped_runtime_facts\n\n\n",
        ),
        (
            "        ))),\n    )\n    return attach_lifecycle_facts({\n        \"current_message\": message.model_dump(by_alias=True),\n        \"recent_messages\": compact_recent_messages(recent_messages),\n",
            "        ))),\n    )\n    return {\n        \"current_message\": message.model_dump(by_alias=True),\n        \"recent_messages\": compact_recent_messages(recent_messages),\n",
        ),
        (
            "        ),\n        \"semantic_observation\": semantic_observation_payload(observation),\n    }, observation)\n\n\n",
            "        ),\n        \"semantic_observation\": semantic_observation_payload(observation),\n    }\n\n\n",
        ),
    ],
    "intent_v65/action_revision_v65.py": [
        (
            "from ..lifecycle_contract.atomicity import is_atomic_lifecycle_rejection\n",
            "",
        ),
        (
            '    if plan.status == "STALE":\n        return False\n    if plan.status == "REJECT":\n        return is_atomic_lifecycle_rejection(plan)\n',
            '    if plan.status in {"STALE", "REJECT"}:\n        return False\n',
        ),
        (
            "from .action_wire_normalizer import normalize_action_wire_shape\nfrom .schema_validation import validate_schema_data\nfrom ..lifecycle_contract.prompt import lifecycle_instructions\nfrom ..lifecycle_contract.facts import acknowledgement_delta_indexes\n\n\n",
            "from .action_wire_normalizer import normalize_action_wire_shape\nfrom .schema_validation import validate_schema_data\n\n\n",
        ),
        (
            "            data, output_schema, error_prefix=\"action_provider_schema_mismatch\",\n        )\n        result = parse_action_envelope_data(\n            data, acknowledgement_delta_indexes=acknowledgement_delta_indexes(observation, payload),\n        )\n        if result.message_id != observation.message_id:\n            raise ValueError(\"action_revision_message_id_mismatch\")\n",
            "            data, output_schema, error_prefix=\"action_provider_schema_mismatch\",\n        )\n        result = parse_action_envelope_data(data)\n        if result.message_id != observation.message_id:\n            raise ValueError(\"action_revision_message_id_mismatch\")\n",
        ),
        (
            "    result, meta = await invoke_with_compatibility(\n        run_structured_skill, compat_kind=\"action\", compat_delta_count=len(observation.task_deltas), payload=payload,\n        instructions=lifecycle_instructions(INSTRUCTIONS, observation, payload),\n        output_name=\"gm_agent_action_revision_v65\",\n        output_schema=output_schema,\n",
            "    result, meta = await invoke_with_compatibility(\n        run_structured_skill, compat_kind=\"action\", compat_delta_count=len(observation.task_deltas), payload=payload,\n        instructions=INSTRUCTIONS,\n        output_name=\"gm_agent_action_revision_v65\",\n        output_schema=output_schema,\n",
        ),
    ],
    "intent_v65/action_schema_scope.py": [
        (
            "from .action_lifecycle_interaction_scope import constrain_authorized_lifecycle_interaction\nfrom ..oneshot_entry.action_boundary import agent_interaction_reason\nfrom ..lifecycle_contract.facts import lifecycle_action_scope\n\ndef scoped_action_schema(\n",
            "from .action_lifecycle_interaction_scope import constrain_authorized_lifecycle_interaction\nfrom ..oneshot_entry.action_boundary import agent_interaction_reason\n\ndef scoped_action_schema(\n",
        ),
        (
            "    constrain_authorized_lifecycle_interaction(schema, observation, payload)\n    constrain_mixed_active_updates(schema, observation, payload)\n    if (\n        not agent_interaction\n        and is_covered_active_update(observation, payload)\n        and not lifecycle_action_scope(observation, payload)\n    ):\n        constrain_covered_active_update(schema)\n    return schema\n",
            "    constrain_authorized_lifecycle_interaction(schema, observation, payload)\n    constrain_mixed_active_updates(schema, observation, payload)\n    if not agent_interaction and is_covered_active_update(observation, payload):\n        constrain_covered_active_update(schema)\n    return schema\n",
        ),
    ],
    "intent_v65/action_wire_v69.py": [
        (
            "    raw: dict[str, Any],\n    observation: SemanticObservation,\n    *, acknowledgement_delta_indexes=frozenset(),\n) -> ActionDecisionEnvelope:\n    \"\"\"Expand technical audit mirrors without selecting or changing an action.\"\"\"\n",
            "    raw: dict[str, Any],\n    observation: SemanticObservation,\n) -> ActionDecisionEnvelope:\n    \"\"\"Expand technical audit mirrors without selecting or changing an action.\"\"\"\n",
        ),
        (
            "        \"interaction\": interaction,\n        \"execution\": execution,\n    }, acknowledgement_delta_indexes=acknowledgement_delta_indexes)\n\n\n",
            "        \"interaction\": interaction,\n        \"execution\": execution,\n    })\n\n\n",
        ),
    ],
}
