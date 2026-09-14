"""User-approved GF-24 negative proposal checks; never a language scorer."""


def assert_no_execution(edit, action="clarify"):
    assert edit.action == action
    assert not edit.semantic_operations
    assert not edit.add_references and not edit.remove_references
    assert not edit.refresh_agents and not edit.confirm_after_edit
    assert edit.target_agents is None and edit.max_agents is None
    assert edit.display_name is None and edit.purpose is None
    audit = edit.semantic_metrics["decisionAudit"]
    assert audit["effectiveOperations"] == []
    assert audit["outcome"] == ("unrelated" if action == "ignore" else "rejected")
