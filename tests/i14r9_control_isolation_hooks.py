"""Reviewed opt-in schema inverses; never replace historical blob hashes."""
I14R9_CONTROL_HOOKS = {
    'intent_v65/action_lifecycle_schema.py': [(
        '        from ..execution_control import enabled\n'
        '        allowed.intersection_update({"dispatch_agent", "decompose_task"} | (\n'
        '            {"stop_execution", "request_approval"} if enabled() and intent == \'reassign\' else set()))\n',
        '        allowed.intersection_update({"dispatch_agent", "decompose_task"})\n')],
    'intent_v65/action_schema_scope.py': [
        ('    from ..execution_control import enabled as controls_enabled\n', ''),
        ("        or (controls_enabled() and observation.execution_followup == 'reassign')\n", '')],
}
