"""Reviewed opt-in I1.4 inverses; no frozen legacy blob is re-baselined."""

I14_CONTRACT_HOOKS = {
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
        ('            if selected_version() in {"i13", "i14"} else bool(envelopes)\n',
         '            if selected_version() == "i13" else bool(envelopes)\n'),
    ],
}
