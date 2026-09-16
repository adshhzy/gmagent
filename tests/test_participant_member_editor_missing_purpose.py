"""Manual directory browsing must not infer a missing model/user purpose."""
from dataclasses import replace

import pytest

from gmagent.group_formation.member_editor import candidates, editor_brief
from test_participant_member_editor import setup, edit


@pytest.mark.parametrize("purpose", ["", " ", "学"])
def test_directory_and_manual_selection_allow_unset_or_short_purpose(tmp_path, monkeypatch, purpose):
    core, context, draft = setup(tmp_path, monkeypatch)
    service = core.participant_formation_service
    def unset(prior):
        prior.purpose = purpose
        return prior
    draft = service.repository.mutate(replace(context, message_id="unset-purpose"), unset, draft_id=draft.id)
    before = draft.model_dump()
    result = candidates(service, context, draft.id, kind="agent")
    assert result["items"]
    assert result["draft"]["purpose"] == purpose
    assert service.repository.load(context, draft.id).model_dump() == before
    brief = editor_brief(draft)
    assert brief.required_capabilities == [] and brief.optional_capabilities == []
    if not purpose.strip():
        assert brief.constraint_sources["goal"] == "system_manual_directory_without_purpose"
    selected = edit(service, context, draft, add=[{"kind": "agent", "id": result["items"][0]["id"]}])
    assert selected.purpose == purpose
    assert selected.selected_agent_ids == [result["items"][0]["id"]]
    assert selected.manual_agent_brief.constraint_sources == brief.constraint_sources
    assert selected.custom_agent_summary["requiredCoverage"] is None


def test_missing_purpose_directory_still_applies_agent_status_policy(tmp_path, monkeypatch):
    core, context, draft = setup(tmp_path, monkeypatch)
    service = core.participant_formation_service
    assert draft.purpose == ""
    directory = service.agent_resolver.service.directory
    agent = directory.snapshot().agents[0]
    monkeypatch.setattr("gmagent.group_formation.member_editor.agent_hard_filter_reason",
        lambda candidate, brief, **kwargs: "test_unavailable" if candidate.id == agent.id else None)
    result = candidates(service, context, draft.id, kind="agent")
    assert agent.id not in {row["id"] for row in result["items"]}
    assert service.repository.load(context, draft.id).purpose == ""
