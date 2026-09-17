"""Reviewed opt-in I1.4 inverses; no frozen legacy blob is re-baselined."""

I14_CONTRACT_HOOKS = {
    "intent_v65/action_start_consistency.py": [
        ("from ..lifecycle_contract import selected_version\n", ""),
        ('    if selected_version() == "i14":\n'
         '        # An assignment/start hint is not proof that all user conditions are met.\n'
         '        # Choosing whether to act belongs to the Arbiter, not a retry mandate.\n'
         '        return\n', ""),
    ],
    "intent_v65/action_revision_schema.py": [
        ("from ..lifecycle_contract import selected_version\n"
         "from .action_schema_execution import execution_actions, set_execution_actions\n"
         "from .action_revision_affordances import retain_revision_affordances\n"
         "from .action_approval_schema import constrain_approval_schema\n", ""),
        ('    if selected_version() == "i14":\n'
         '        retain_revision_affordances(\n'
         '            schema, graph_confirmation=_requires_graph_confirmation(observation, payload),\n'
         '            authorization_request=requires_authorization_request(payload),\n'
         '            safe_suggestion=requires_safe_suggestion(payload),\n'
         '        )\n'
         '        constrain_approval_schema(schema)\n'
         '        return schema\n', ""),
        ('    if selected_version() == "i14":\n'
         '        allowed = execution_actions(schema) - rejected\n'
         '        set_execution_actions(schema, allowed)\n'
         '        if not allowed:\n'
         '            schema["properties"]["execution"].pop("minItems", None)\n'
         '        return\n', ""),
    ],
    "intent_v65/action_arbiter.py": [
        ("from .action_approval_schema import validate_action_wire_schema\n",
         "from .schema_validation import validate_schema_data\n"),
        ("        validate_action_wire_schema(\n", "        validate_schema_data(\n"),
    ],
    "intent_v65/action_revision_v65.py": [
        ("from .action_approval_schema import validate_action_wire_schema\n",
         "from .schema_validation import validate_schema_data\n"),
        ("        validate_action_wire_schema(\n", "        validate_schema_data(\n"),
    ],
    "intent_v65/action_schema_scope.py": [
        ("from .context_answer_contract import constrain_context_answer_schema\n", ""),
        ("    constrain_context_answer_schema(schema, observation, payload)\n", ""),
        ("from ..lifecycle_contract import selected_version\n", ""),
        ('        # Asking for authority is not invoking an Agent or granting authority.\n'
         '        observed_handoff = selected_version() == "i14" and any(\n'
         '            d.execution_commitment == "agent_handoff" and "explicit_agent_handoff" in d.commitment_evidence\n'
         '            for d in observation.task_deltas)\n', ""),
        ('        if agent_interaction != "agent_execution_request" and not observed_handoff:\n',
         '        if agent_interaction != "agent_execution_request":\n'),
        ("from .action_approval_schema import constrain_approval_schema\n", ""),
        ("    constrain_approval_schema(schema)\n", ""),
    ],
    "intent_v65/action_wire_codec_v693.py": [
        ('    "answer_evidence": "b",\n', ""),
        ("from .action_approval_schema import constrain_approval_schema\n", ""),
        ("    constrain_approval_schema(schema, compact=True)\n", ""),
    ],
    "intent_v65/action_blocker_consistency.py": [
        ("from ..lifecycle_contract import selected_version\n\n", ""),
        ('    if selected_version() == "i14":\n'
         '        # A block event does not establish the absence of human coordination.\n'
         '        return\n', ""),
    ],
    "intent_v65/action_no_agent_scope.py": [
        ("from ..lifecycle_contract import selected_version\n\n", ""),
        ('    if selected_version() == "i14":\n'
         '        # Typed visible events above already exclude blockers from silent-only.\n'
         '        return True\n', ""),
    ],
    "intent_v65/action_payload_builder.py": [
        ('    if selected_version() in {"i13", "i14"}:\n',
         '    if selected_version() == "i13":\n'),
    ],
    "intent_v65/answer_grounding.py": [
        ("from .context_answer_contract import permits_context_answer\n", ""),
        ('        if not (lifecycle_query and bound_query) and not permits_context_answer(interaction, observation, payload or {}):\n',
         '        if not (lifecycle_query and bound_query):\n'),
        ('            if selected_version() in {"i13", "i14"} else bool(envelopes)\n',
         '            if selected_version() == "i13" else bool(envelopes)\n'),
    ],
    "intent_v65/action_wire_v69.py": [
        ('    "source_delta_indexes", "target_agent_refs", "message_draft", "answer_evidence",\n',
         '    "source_delta_indexes", "target_agent_refs", "message_draft",\n'),
    ],
}
