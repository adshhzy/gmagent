"""Exact removable I1.3 retrieval hooks; original frozen blobs stay unchanged."""
I13_HISTORY_HOOKS = {
    "intent_v65/action_arbitration_gate.py": [
        ('    if action_payload and (scope := lifecycle_action_scope(observation, action_payload)):\n'
         '        return f"{scope[\'version\']}_linked_execution_followup"\n',
         '    if action_payload and lifecycle_action_scope(observation, action_payload):\n'
         '        return "i12_linked_execution_followup"\n'),
    ],
    "intent_v65/action_payload_builder.py": [
        ("from ..lifecycle_contract import selected_version\n"
         "from .action_history_retrieval import attach_task_interaction_history\n", ""),
        ('    return attach_task_interaction_history(attach_lifecycle_facts({\n',
         '    return attach_lifecycle_facts({\n'),
        ('    }, observation), observation, work_items, recent_interventions or [])\n',
         '    }, observation)\n'),
        ('    if selected_version() == "i13":\n'
         '        values = [item for item in values if item.get("status") == "open"]\n', ""),
    ],
    "intent_v65/action_provider_payload_v691.py": [
        ('        "open_participation_obligations", "recent_interventions", "task_interaction_history",\n',
         '        "open_participation_obligations", "recent_interventions",\n'),
    ],
    "intent_v65/answer_grounding.py": [
        ("from ..lifecycle_contract import selected_version\n"
         "from ..lifecycle_contract.answer_scope import permits_lifecycle_answer\n", ""),
        ('        bound_query = (\n'
         '            permits_lifecycle_answer(observation, payload or {}, interaction.source_delta_indexes)\n'
         '            if selected_version() == "i13" else bool(envelopes)\n'
         '        )\n'
         '        if not (lifecycle_query and bound_query):\n',
         '        if not (lifecycle_query and envelopes):\n'),
        ('        and not permits_lifecycle_answer(\n'
         '            observation, payload or {}, interaction.source_delta_indexes, explicit_target=True,\n'
         '        )\n', ""),
    ],
}
