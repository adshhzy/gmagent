"""Public, credential-free identity of a visualization build and its data source."""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit


FRONTEND_VERSION = "20260911-4"
PROJECTION_VERSION = "workstreams-1"
_ASSETS = (
    "agent-tasks.html",
    "agent-tasks.css",
    "agent-tasks.js",
    "state-map-panel.js",
    "workstream-layout.js",
    "workstream-brief.js",
    "business-changes.js",
    "business-history-loader.js",
    "visualization-replay.html",
    "visualization-replay.js",
    "visualization-replay.css",
    "group-reading.js",
    "replay-navigation.js",
    "reading-perspective.js",
    "map-split-pane.js",
    "task-center-state.js",
    "vendor/g6.bundle.js",
)


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]


def _source_identity(store: Any) -> tuple[str, str, list[str]]:
    """Hash location, never database contents, user names, passwords, or URL options."""
    database_url = getattr(store, "database_url", None)
    if database_url:
        try:
            parsed = urlsplit(str(database_url))
            if parsed.scheme not in {"postgres", "postgresql"}:
                raise ValueError("unsupported storage scheme")
            query = parse_qs(parsed.query)
            # Only location-affecting libpq options are used. In particular,
            # password, passfile, sslkey and arbitrary options are not hashed.
            host = query.get("host", query.get("hostaddr", [parsed.hostname or "localhost"]))[-1]
            port = query.get("port", [str(parsed.port or 5432)])[-1]
            database = query.get("dbname", [unquote(parsed.path.lstrip("/"))])[-1]
            if not database:
                # libpq defaults the database to the role; do not expose or
                # accidentally identify role-dependent sources as the same DB.
                raise ValueError("explicit database required for public identity")
            host = unquote(host)
            # DNS is case-insensitive; a Unix-domain socket directory is not.
            normalized_host = host if host.startswith("/") else host.casefold()
            location = json.dumps(
                ["postgresql", normalized_host, str(port), database],
                ensure_ascii=False,
                separators=(",", ":"),
            )
            return "postgresql", f"source-{_digest(location)}", []
        except (TypeError, ValueError, UnicodeError):
            return "postgresql", "unavailable", ["source_identity_unavailable"]

    path = getattr(store, "path", None)
    if path is None:
        path = getattr(store, "sqlite_path", None)
    if path is not None:
        try:
            if str(path) == ":memory:":
                return "sqlite-memory", "unavailable", ["source_identity_unavailable"]
            normalized = os.path.normcase(str(Path(path).expanduser().resolve()))
            return "sqlite", f"source-{_digest('sqlite:' + normalized)}", []
        except (OSError, TypeError, ValueError):
            return "sqlite", "unavailable", ["source_identity_unavailable"]
    return "unknown", "unavailable", ["source_identity_unavailable"]


def build_visualization_runtime_info(store: Any, web_root: str | Path) -> dict[str, Any]:
    """Return public build metadata; safe to expose without leaking local paths.

    Compute this once when creating the application/router. The content digest
    has no absolute directory inputs, so identical deployments have one build ID.
    A restart is required after changing application code or assets.
    """
    web_path = Path(web_root)
    storage_kind, source_id, warnings = _source_identity(store)
    build_hash = hashlib.sha256()
    contents: dict[str, str] = {}
    for name in _ASSETS:
        try:
            content = (web_path / name).read_bytes()
        except OSError:
            warnings.append(f"missing_asset:{name}")
            continue
        build_hash.update(f"web/{name}\0".encode("utf-8"))
        build_hash.update(content)
        contents[name] = content.decode("utf-8-sig", errors="replace")

    # These are the executing projection modules, not similarly named files
    # beside a possibly mismatched frontend checkout.
    for module in sorted(Path(__file__).parent.glob("*.py")):
        try:
            build_hash.update(f"visualization/{module.name}\0".encode("utf-8"))
            build_hash.update(module.read_bytes())
        except OSError:
            warnings.append("projection_build_unavailable")

    page = contents.get("agent-tasks.html", "")
    script = contents.get("agent-tasks.js", "")
    marker_patterns = (
        (page, r"agent-tasks\.css\?v=([^\"'\s>&]+)"),
        (page, r"agent-tasks\.js\?v=([^\"'\s>&]+)"),
        (script, r"state-map-panel\.js\?v=([^\"'\s>&]+)"),
        (script, r"task-center-state\.js\?v=([^\"'\s>&]+)"),
        (contents.get("state-map-panel.js", ""), r"workstream-layout\.js\?v=([^\"'\s>&]+)"),
        (contents.get("state-map-panel.js", ""), r"workstream-brief\.js\?v=([^\"'\s>&]+)"),
        (contents.get("state-map-panel.js", ""), r"map-split-pane\.js\?v=([^\"'\s>&]+)"),
        (contents.get("state-map-panel.js", ""), r"business-changes\.js\?v=([^\"'\s>&]+)"),
        (contents.get("state-map-panel.js", ""), r"business-history-loader\.js\?v=([^\"'\s>&]+)"),
        (contents.get("task-center-state.js", ""), r'export const FRONTEND_VERSION\s*=\s*["\']([^"\']+)["\']'),
        (contents.get("workstream-layout.js", ""), r'export const FRONTEND_VERSION\s*=\s*["\']([^"\']+)["\']'),
    )
    markers = [re.search(pattern, content) for content, pattern in marker_patterns]
    actual_versions = {match.group(1) for match in markers if match}
    if any(match is None for match in markers):
        warnings.append("frontend_version_marker_missing")
    if actual_versions != {FRONTEND_VERSION}:
        warnings.append("frontend_version_mismatch")
    actual_frontend = next(iter(actual_versions)) if len(actual_versions) == 1 else "mixed"
    if not actual_versions:
        actual_frontend = "unknown"
    return {
        "frontendVersion": actual_frontend,
        "expectedFrontendVersion": FRONTEND_VERSION,
        "projectionVersion": PROJECTION_VERSION,
        "buildId": f"build-{build_hash.hexdigest()[:16]}",
        "sourceId": source_id,
        "storageKind": storage_kind,
        "status": "warning" if warnings else "ok",
        "warnings": list(dict.fromkeys(warnings)),
    }
