from __future__ import annotations

import json
import os

from gmagent.group_formation.capability_cache import CapabilitySummaryCache, get_capability_summary_cache
from gmagent.group_formation.directory import JsonAgentDirectory
from gmagent.group_formation.schema import DirectoryAgent, GroupBrief
from gmagent.group_formation.recommender import agent_hard_filter_reason


def _agent(**overrides):
    return DirectoryAgent.model_validate({
        "id": "public-agent", "displayName": "Public Analyst", "visibility": "public",
        "capabilities": [{"id": "data_analysis", "name": "Analysis", "description": "Static capability"}],
        **overrides,
    })


def test_same_version_content_change_invalidates_and_projection_cannot_be_mutated():
    cache = CapabilitySummaryCache()
    agent = _agent()
    first = cache.summarize([agent], directory_version="same")
    first["agents"][0]["description"] = "caller mutation"
    assert cache.summarize([agent], directory_version="same")["agents"][0]["description"] == ""
    assert cache.stats()["hits"] == 1
    updated = agent.model_copy(deep=True)
    updated.capabilities[0].description = "New capability description"
    result = cache.summarize([updated], directory_version="same")
    assert result["cache_metrics"]["misses"] == 1
    assert result["capability_catalog"][0]["description"] == "New capability description"
    assert cache.summarize([updated], directory_version="next")["cache_metrics"]["misses"] == 1


def test_dynamic_data_not_cached_and_authorization_checked_every_time():
    cache = CapabilitySummaryCache()
    agent = _agent(metadata={"privateToken": "do-not-cache"}, execution={"secret": "hidden"})
    brief = GroupBrief(goal="analyze")
    def eligible(item, permissions):
        return [item] if agent_hard_filter_reason(item, brief, tenant_id="tenant-a",
            platform="generic", requester_id="alice", requester_permissions=permissions) is None else []
    result = cache.summarize(eligible(agent, []), directory_version="same")
    serialized = str(result)
    assert "do-not-cache" not in serialized and "hidden" not in serialized
    assert "status" not in result["agents"][0]
    restricted = agent.model_copy(update={"required_permissions": ["private.read"]})
    denied = cache.summarize(eligible(restricted, []), directory_version="same")
    assert denied["agents"] == [] and denied["capability_catalog"] == []
    permitted = cache.summarize(eligible(restricted, ["private.read"]), directory_version="same")
    assert permitted["cache_metrics"]["bypassed"] == 1


def test_private_agents_bypass_without_scope_and_tenant_partitions_do_not_hit():
    cache = CapabilitySummaryCache()
    private = _agent(visibility="private", allowedRequesterIds=["alice"])
    assert cache.summarize([private], directory_version="v")["cache_metrics"]["bypassed"] == 1
    assert cache.stats()["entries"] == 0
    first = cache.summarize([private], directory_version="v", tenant_id="tenant-a")
    second = cache.summarize([private], directory_version="v", tenant_id="tenant-b")
    assert first["cache_metrics"]["misses"] == second["cache_metrics"]["misses"] == 1
    assert cache.summarize([private], directory_version="v", tenant_id="tenant-a")["cache_metrics"]["hits"] == 1


def test_cache_ttl_lru_entry_and_byte_limits_are_enforced():
    clock = [0.0]
    cache = CapabilitySummaryCache(ttl_seconds=10, max_entries=2, max_bytes=4096, clock=lambda: clock[0])
    agents = [_agent(id=f"agent-{index}") for index in range(3)]
    for agent in agents:
        cache.summarize([agent], directory_version="v")
    assert cache.stats()["entries"] == 2
    assert cache.stats()["evictions"] == 1
    assert cache.summarize([agents[0]], directory_version="v")["cache_metrics"]["misses"] == 1
    clock[0] = 11
    assert cache.stats()["entries"] == 0 and cache.stats()["bytes"] == 0
    tiny = CapabilitySummaryCache(max_bytes=1)
    assert tiny.summarize([agents[0]], directory_version="v")["agents"]
    assert tiny.stats()["entries"] == 0


def test_cached_subset_never_reintroduces_an_agent_not_in_current_candidates():
    cache = CapabilitySummaryCache()
    agents = [_agent(id="first"), _agent(id="second")]
    cache.summarize(agents, directory_version="v")
    result = cache.summarize([agents[1]], directory_version="v")
    assert [item["id"] for item in result["agents"]] == ["second"]
    assert result["cache_metrics"] == {"hits": 1, "misses": 0, "bypassed": 0}


def test_same_version_and_file_timestamp_cannot_hide_directory_content_change(tmp_path):
    path = tmp_path / "agents.json"
    payload = {"version": "unchanged", "agents": [_agent().model_dump(mode="json")]}
    path.write_text(json.dumps(payload), encoding="utf-8")
    directory = JsonAgentDirectory(path)
    cache = CapabilitySummaryCache()
    first = directory.snapshot()
    cache.summarize(first.agents, directory_version=first.version)
    stat = path.stat()
    payload["agents"][0]["capabilities"][0]["description"] = "Changed despite identical version/timestamp"
    path.write_text(json.dumps(payload), encoding="utf-8")
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    current = directory.snapshot()
    result = cache.summarize(current.agents, directory_version=current.version)
    assert result["cache_metrics"]["misses"] == 1
    assert "Changed despite" in result["capability_catalog"][0]["description"]


def test_invalid_optional_cache_configuration_does_not_block_projection(monkeypatch):
    monkeypatch.setenv("GM_GROUP_FORMATION_CAPABILITY_CACHE_TTL_SECONDS", "invalid")
    monkeypatch.setenv("GM_GROUP_FORMATION_CAPABILITY_CACHE_MAX_ENTRIES", "invalid")
    monkeypatch.setenv("GM_GROUP_FORMATION_CAPABILITY_CACHE_MAX_BYTES", "invalid")
    assert get_capability_summary_cache().summarize([_agent()], directory_version="v")["agents"]
