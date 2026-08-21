from __future__ import annotations

import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from gmagent.core_service import GMAgentCoreService
from gmagent.presets import (
    complete_group_members,
    load_preset,
    scenario_group_member_issues,
)
from gmagent.schema import ScenarioContextRequest


ROOT = Path(__file__).resolve().parents[1]


def _scenario_paths() -> list[Path]:
    return [
        *sorted((ROOT / "presets").glob("*.json")),
        *[
            path
            for difficulty in ("easy", "medium", "hard", "extreme")
            for path in sorted((ROOT / "golden_test" / difficulty).glob("*.json"))
        ],
    ]


def _member_name(member: dict) -> str:
    return str(member.get("displayName") or member.get("name") or "")


def test_all_scenario_files_have_complete_group_members() -> None:
    paths = _scenario_paths()
    assert len(paths) == 117
    failures = {}
    for path in paths:
        scenario = json.loads(path.read_text(encoding="utf-8"))
        issues = scenario_group_member_issues(scenario)
        if any(issues.values()):
            failures[str(path.relative_to(ROOT))] = issues
    assert failures == {}


def test_every_loaded_referenced_agent_is_routable() -> None:
    for source, root in (("regular", ROOT / "presets"), ("golden", ROOT / "golden_test")):
        paths = (
            sorted(root.glob("*.json"))
            if source == "regular"
            else [
                path
                for difficulty in ("easy", "medium", "hard", "extreme")
                for path in sorted((root / difficulty).glob("*.json"))
            ]
        )
        for path in paths:
            raw = json.loads(path.read_text(encoding="utf-8"))
            preset = load_preset(str(raw["id"]), source)
            assert scenario_group_member_issues(preset) == {
                "missing_authors": [],
                "missing_agents": [],
            }
            for member in preset["group_members"]:
                name = _member_name(member)
                if not name.endswith("Agent") or name == "GM-Agent":
                    continue
                assert (member.get("actorType") or member.get("actor_type")) == "agent"
                metadata = member.get("metadata") or {}
                assert metadata.get("capabilities")
                assert (metadata.get("execution") or {}).get("agent_name") == name


def test_loader_repairs_future_scenario_without_a_roster() -> None:
    scenario = {
        "messages": [
            {"author": "PM-Alice", "text": "请交给 ResearchAgent 执行。"},
        ],
        "expected_agent_task": {"target_agent": "ResearchAgent"},
    }
    members = complete_group_members(scenario)
    by_name = {_member_name(member): member for member in members}

    assert set(by_name) == {"PM-Alice", "ResearchAgent"}
    assert by_name["PM-Alice"]["metadata"]["decision_authority"] is True
    assert by_name["ResearchAgent"]["actorType"] == "agent"
    assert by_name["ResearchAgent"]["metadata"]["execution"]["agent_key"] == "research"


def test_loader_repairs_chinese_agent_reference_without_a_roster() -> None:
    scenario = {
        "messages": [
            {"author": "负责人-韩", "text": "请让测试用例助手按已确认范围执行。"},
        ],
    }
    members = complete_group_members(scenario)
    by_name = {_member_name(member): member for member in members}

    assert set(by_name) == {"负责人-韩", "测试用例助手"}
    assert by_name["测试用例助手"]["actorType"] == "agent"
    execution = by_name["测试用例助手"]["metadata"]["execution"]
    assert execution["agent_key"] == "test"
    assert execution["agent_name"] == "测试用例助手"


def test_roster_alias_satisfies_raw_im_agent_handle_reference() -> None:
    scenario = {
        "messages": [{"author": "请求人", "text": "@zqq_hermes 请整理群聊。"}],
        "group_members": [
            {"name": "请求人", "role": "requester"},
            {
                "id": "zqq_hermes",
                "displayName": "赫尔墨斯助手",
                "actorType": "agent",
                "aliases": ["zqq_hermes"],
            },
        ],
    }

    assert scenario_group_member_issues(scenario) == {
        "missing_authors": [],
        "missing_agents": [],
    }
    completed = complete_group_members(scenario)
    agents = [
        member for member in completed
        if (member.get("actorType") or member.get("actor_type")) == "agent"
    ]
    assert len(agents) == 1
    assert _member_name(agents[0]) == "赫尔墨斯助手"


def test_loader_does_not_turn_dispatch_verb_into_agent_name() -> None:
    scenario = {
        "messages": [{
            "author": "负责人-韩",
            "text": "周五前完成。@GM 请立即派数据运维助手执行。",
        }],
        "expected_agent_task": {"target_agent": "数据运维助手"},
    }

    names = {_member_name(member) for member in complete_group_members(scenario)}

    assert "数据运维助手" in names
    assert "立即派数据运维助手" not in names


def test_scenario_context_distinguishes_omitted_and_explicit_empty_rosters() -> None:
    assert ScenarioContextRequest().group_members is None
    assert ScenarioContextRequest().reset is False
    assert ScenarioContextRequest(groupMembers=[]).group_members == []


def test_scenario_context_can_atomically_reset_stale_tasks_before_replacing_members() -> None:
    import server

    with tempfile.TemporaryDirectory() as temp_dir:
        core = GMAgentCoreService(db_path=Path(temp_dir) / "gmagent.db")
        runtime = core.ensure_group(
            tenant_id="test",
            platform="web",
            group_id="scenario-reset",
            group_members=[{
                "id": "agent-old",
                "displayName": "OldAgent",
                "actorType": "agent",
            }],
        )
        runtime.engine.store.agent_tasks.append({
            "id": "agent-task-old",
            "title": "旧案例任务",
        })

        with patch.object(server, "core", core):
            with TestClient(server.app) as client:
                response = client.post(
                    "/api/scenario-context",
                    params={"groupKey": runtime.group_key},
                    json={
                        "reset": True,
                        "presetId": "realistic-long-payment-incident",
                        "presetSource": "regular",
                        "presetTitle": "支付抖动联合处置群",
                        "presetDescription": "真实长群聊回归案例",
                        "presetTags": ["realistic-chat", "multi-agent"],
                        "groupMembers": [{
                            "id": "agent-new",
                            "displayName": "NewAgent",
                            "actorType": "agent",
                        }],
                    },
                )

        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["reset"] is True
        assert payload["snapshot"]["agentTasks"] == []
        assert [member["name"] for member in payload["groupMembers"]] == ["NewAgent"]
        assert payload["snapshot"]["group"]["profileId"] == (
            "realistic-long-payment-incident"
        )
        assert payload["snapshot"]["group"]["profileSource"] == "regular"
        assert payload["snapshot"]["group"]["profileTitle"] == (
            "支付抖动联合处置群"
        )
