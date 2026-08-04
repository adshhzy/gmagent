from __future__ import annotations

from pathlib import Path

import pytest

from gmagent.integration_store import IntegrationStore
from gmagent.maos_task_graph import graph_sha256
from gmagent.storage import create_integration_store
from gmagent.task_plan_store import TaskPlanStore


class _FakeS3:
    def __init__(self) -> None:
        self.objects: list[dict] = []

    def put_object(self, **kwargs) -> None:
        self.objects.append(kwargs)


def test_task_graph_can_be_written_to_s3_compatible_storage() -> None:
    client = _FakeS3()
    store = TaskPlanStore(
        s3_bucket="gmagent-artifacts",
        s3_prefix="tenant-a/task-graphs",
        s3_client=client,
    )
    graph = {
        "id": "graph-1",
        "graph_type": "dag",
        "nodes": [],
        "edges": [],
        "metadata": {"plan_version": 3},
    }

    location, digest = store.save(
        graph,
        group_key="tenant-a:test-im:group-a",
        source_agent_task_id="agent-task-1",
        source_task_id=None,
    )

    assert digest == graph_sha256(graph)
    assert location.startswith("s3://gmagent-artifacts/tenant-a/task-graphs/")
    assert f"plan-v3-{digest[:12]}.json" in location
    assert client.objects[0]["ContentType"] == "application/json; charset=utf-8"
    assert client.objects[0]["Metadata"]["sha256"] == digest


def test_storage_factory_defaults_to_sqlite(tmp_path: Path) -> None:
    store = create_integration_store(database_url="", sqlite_path=tmp_path / "gm.db")
    assert isinstance(store, IntegrationStore)
    assert store.overview()["persistence"] == {
        "backend": "sqlite",
        "enabled": True,
        "sharedAcrossReplicas": False,
    }


def test_storage_factory_rejects_unsupported_cloud_database_url() -> None:
    with pytest.raises(ValueError, match="postgresql"):
        create_integration_store(database_url="mysql://db/gmagent")
