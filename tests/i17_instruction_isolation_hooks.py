"""Exact I17 opt-in inverses. Frozen legacy hashes remain unchanged.

See docs/v696-i17-current-instruction.md. Only marked native tasks gain these
context/schema instructions; unmarked behavior has dedicated equivalence tests.
"""
I17_INSTRUCTION_HOOKS = {
    'intent_shared/work_projection.py': [(
        '    from ..lifecycle_contract.instruction_context import attach_work_contract\n'
        '    return attach_work_contract(view, record)\n', '    return view\n')],
    'intent_shared/work_retrieval.py': [(
        '                "revision", "title", "text_instruction_contract", "current_instruction",\n',
        '                "revision", "title",\n')],
    'intent_v65/prompt.py': [(
        '    from ..lifecycle_contract.instruction_context import instructions\n'
        '    base = instructions(base, payload)\n', '')],
    'intent_v65/semantic_wire_schema_v69.py': [(
        '    from ..lifecycle_contract.instruction_wire import constrain\n'
        '    return constrain(schema, payload)\n', '    return schema\n')],
}
