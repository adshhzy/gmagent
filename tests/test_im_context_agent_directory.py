from pathlib import Path

from gmagent.group_formation.directory import IMContextAgentDirectory, JsonAgentDirectory


def test_im_context_directory_scopes_real_bots_and_retains_provisioning_identity(
    tmp_path: Path,
) -> None:
    catalog = tmp_path / "agents.json"
    catalog.write_text('{"version":"base","agents":[]}', encoding="utf-8")
    directory = IMContextAgentDirectory(JsonAgentDirectory(catalog))
    members = ({
        "id": "bot123",
        "displayName": "项目助手",
        "actorType": "agent",
        "roles": ["project_manager"],
        "metadata": {"execution": {"backend": "hermes", "agent_key": "pm"}},
    },)

    with directory.use_members(members):
        scoped = directory.snapshot()
        assert [item.id for item in scoped.agents] == ["bot123"]
        assert scoped.agents[0].metadata["botUserId"] == "bot123"

    assert directory.snapshot().agents[0].id == "bot123"
