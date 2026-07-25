from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from .maos_task_graph import graph_sha256


class TaskPlanStore:
    """Atomic, content-addressed storage for generated task graph JSON files."""

    def __init__(self, base_dir: str | Path | None = None) -> None:
        configured = base_dir or os.getenv("GM_TASK_GRAPH_DIR", "data/task_graphs")
        self.base_dir = Path(configured).resolve()

    def save(
        self,
        graph: dict[str, Any],
        *,
        group_key: str,
        source_agent_task_id: str | None,
        source_task_id: str | None,
    ) -> tuple[Path, str]:
        digest = graph_sha256(graph)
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


def _safe_path_segment(value: Any, fallback: str) -> str:
    normalized = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(value or "")).strip("._")
    return (normalized or fallback)[:100]
