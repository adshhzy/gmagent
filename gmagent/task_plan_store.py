from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from .maos_task_graph import graph_sha256


class TaskPlanStore:
    """Content-addressed task graph storage for local or S3-compatible backends."""

    def __init__(
        self,
        base_dir: str | Path | None = None,
        *,
        s3_bucket: str | None = None,
        s3_prefix: str | None = None,
        s3_client: Any | None = None,
    ) -> None:
        configured = base_dir or os.getenv("GM_TASK_GRAPH_DIR", "data/task_graphs")
        self.base_dir = Path(configured).resolve()
        self.s3_bucket = (
            s3_bucket
            if s3_bucket is not None
            else os.getenv("GM_TASK_GRAPH_S3_BUCKET", "")
        ).strip()
        self.s3_prefix = (
            s3_prefix
            if s3_prefix is not None
            else os.getenv("GM_TASK_GRAPH_S3_PREFIX", "task-graphs")
        ).strip("/")
        self._s3_client = s3_client

    def save(
        self,
        graph: dict[str, Any],
        *,
        group_key: str,
        source_agent_task_id: str | None,
        source_task_id: str | None,
    ) -> tuple[Path | str, str]:
        digest = graph_sha256(graph)
        if self.s3_bucket:
            return self._save_s3(
                graph,
                digest=digest,
                group_key=group_key,
                source_agent_task_id=source_agent_task_id,
                source_task_id=source_task_id,
            )
        group_dir = self.base_dir / _safe_path_segment(group_key, "default-group")
        source_dir = group_dir / _safe_path_segment(
            source_agent_task_id or source_task_id or graph.get("id"),
            "task",
        )
        source_dir.mkdir(parents=True, exist_ok=True)
        plan_version = int((graph.get("metadata") or {}).get("plan_version") or 1)
        target = source_dir / f"plan-v{max(1, plan_version)}-{digest[:12]}.json"
        encoded = json.dumps(graph, ensure_ascii=False, indent=2) + "\n"
        if target.exists():
            existing = target.read_text(encoding="utf-8")
            if existing == encoded:
                return target, digest

        temporary_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                newline="\n",
                dir=source_dir,
                prefix=".plan-",
                suffix=".tmp",
                delete=False,
            ) as handle:
                handle.write(encoded)
                handle.flush()
                os.fsync(handle.fileno())
                temporary_path = Path(handle.name)
            os.replace(temporary_path, target)
        finally:
            if temporary_path is not None and temporary_path.exists():
                temporary_path.unlink()
        return target, digest

    def _save_s3(
        self,
        graph: dict[str, Any],
        *,
        digest: str,
        group_key: str,
        source_agent_task_id: str | None,
        source_task_id: str | None,
    ) -> tuple[str, str]:
        client = self._s3_client
        if client is None:
            try:
                import boto3
            except ImportError as exc:  # pragma: no cover - configuration error
                raise RuntimeError(
                    "S3 task graph storage requires boto3; install requirements.txt"
                ) from exc
            endpoint_url = os.getenv("GM_TASK_GRAPH_S3_ENDPOINT") or None
            region_name = os.getenv("GM_TASK_GRAPH_S3_REGION") or None
            client = boto3.client(
                "s3",
                endpoint_url=endpoint_url,
                region_name=region_name,
            )
            self._s3_client = client
        source = _safe_path_segment(
            source_agent_task_id or source_task_id or graph.get("id"),
            "task",
        )
        plan_version = int((graph.get("metadata") or {}).get("plan_version") or 1)
        components = [
            value
            for value in (
                self.s3_prefix,
                _safe_path_segment(group_key, "default-group"),
                source,
                f"plan-v{max(1, plan_version)}-{digest[:12]}.json",
            )
            if value
        ]
        key = "/".join(components)
        encoded = (json.dumps(graph, ensure_ascii=False, indent=2) + "\n").encode(
            "utf-8"
        )
        client.put_object(
            Bucket=self.s3_bucket,
            Key=key,
            Body=encoded,
            ContentType="application/json; charset=utf-8",
            Metadata={
                "sha256": digest,
                "group-key": _safe_metadata(group_key),
                "source-id": _safe_metadata(
                    source_agent_task_id or source_task_id or graph.get("id")
                ),
            },
        )
        return f"s3://{self.s3_bucket}/{key}", digest


def _safe_path_segment(value: Any, fallback: str) -> str:
    normalized = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(value or "")).strip("._")
    return (normalized or fallback)[:100]


def _safe_metadata(value: Any) -> str:
    return re.sub(r"[^\x20-\x7E]+", "_", str(value or ""))[:500]
