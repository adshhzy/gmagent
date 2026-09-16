"""Explicit I1.2 opt-in hook removal; original frozen blobs stay unchanged."""

I12_OBSERVATION_HOOKS = {
    "intent_v65/prompt.py": [
        ('    from ..lifecycle_contract.observation import UPDATE_INSTRUCTIONS, applies\n'
         '    if applies(payload):\n'
         '        base = f"{base}\\n\\n{UPDATE_INSTRUCTIONS}"\n', ""),
    ],
    "intent_v65/semantic_wire_schema_v69.py": [
        ('"field_ops": array_schema(_field_operation_schema(payload), max_items=24),',
         '"field_ops": array_schema(_field_operation_schema(), max_items=24),'),
        ('def _field_operation_schema(payload: dict[str, Any] | None = None) -> dict[str, Any]:',
         'def _field_operation_schema() -> dict[str, Any]:'),
        ('    from ..lifecycle_contract.observation import field_operation_schema\n'
         '    return field_operation_schema(result, payload or {}, _SCALAR_FIELDS, _COLLECTION_FIELDS)\n',
         '    return result\n'),
    ],
}
