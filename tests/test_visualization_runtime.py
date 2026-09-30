from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from gmagent.visualization.runtime_info import (
    FRONTEND_VERSION,
    PROJECTION_VERSION,
    build_visualization_runtime_info,
)
from scripts.run_visualization import build_launch_config


def _frontend(root: Path, version: str = FRONTEND_VERSION) -> Path:
    web = root / "web"
    web.mkdir(parents=True)
    (web / "agent-tasks.html").write_text(
        f'<link href="/agent-tasks.css?v={version}">'
        f'<script src="/agent-tasks.js?v={version}"></script>', encoding="utf-8",
    )
    (web / "agent-tasks.js").write_text(
        f'import "./state-map-panel.js?v={version}";'
        f'import "./task-center-state.js?v={version}";', encoding="utf-8",
    )
    (web / "agent-tasks.css").write_text("body {}", encoding="utf-8")
    (web / "state-map-panel.js").write_text(
        f'import "./workstream-layout.js?v={version}";'
        f'import "./workstream-brief.js?v={version}";'
        f'import "./business-changes.js?v={version}";'
        f'import "./business-history-loader.js?v={version}";'
        f'import "./map-split-pane.js?v={version}";', encoding="utf-8",
    )
    for name in (
        "workstream-layout.js", "workstream-brief.js", "task-center-state.js", "map-split-pane.js", "business-changes.js",
        "business-history-loader.js", "visualization-replay.html", "visualization-replay.js", "visualization-replay.css",
        "group-reading.js", "replay-navigation.js", "reading-perspective.js",
    ):
        (web / name).write_text("export {};", encoding="utf-8")
    for name in ("workstream-layout.js", "task-center-state.js"):
        (web / name).write_text(f'export const FRONTEND_VERSION = "{version}";', encoding="utf-8")
    (web / "vendor").mkdir()
    (web / "vendor" / "g6.bundle.js").write_text("// graph renderer fixture", encoding="utf-8")
    return web


def _checkout(tmp_path: Path) -> tuple[Path, Path]:
    root = tmp_path / "checkout"
    _frontend(root)
    (root / "gmagent").mkdir()
    (root / "server.py").write_text("# fixture, never executed", encoding="utf-8")
    database = tmp_path / "existing.db"
    database.write_bytes(b"SQLite format 3\x00" + bytes(84))
    return root, database


def test_public_runtime_identity_is_path_and_credential_free(tmp_path: Path) -> None:
    web = _frontend(tmp_path)
    secret_path = tmp_path / "private-customer-name" / "private-database.db"
    info = build_visualization_runtime_info(SimpleNamespace(path=secret_path), web)
    assert info["status"] == "ok"
    assert info["frontendVersion"] == FRONTEND_VERSION
    assert info["projectionVersion"] == PROJECTION_VERSION
    assert info["storageKind"] == "sqlite"
    assert info["sourceId"].startswith("source-")
    assert "private-" not in json.dumps(info)
    assert str(tmp_path) not in json.dumps(info)
    assert not secret_path.exists()


@pytest.mark.parametrize("name", ["workstream-layout.js", "task-center-state.js"])
def test_runtime_detects_a_stale_frontend_constant_even_with_fresh_import_urls(tmp_path: Path, name: str):
    web = _frontend(tmp_path)
    (web / name).write_text('export const FRONTEND_VERSION = "old";', encoding="utf-8")
    info = build_visualization_runtime_info(SimpleNamespace(path=tmp_path / "db"), web)
    assert info["status"] == "warning"
    assert "frontend_version_mismatch" in info["warnings"]


def test_database_fingerprint_is_location_not_contents(tmp_path: Path) -> None:
    web = _frontend(tmp_path)
    database = tmp_path / "state.db"
    database.write_bytes(b"before")
    first = build_visualization_runtime_info(SimpleNamespace(path=database), web)
    database.write_bytes(b"after")
    second = build_visualization_runtime_info(SimpleNamespace(path=database), web)
    assert first["sourceId"] == second["sourceId"]
    other = build_visualization_runtime_info(SimpleNamespace(path=tmp_path / "other.db"), web)
    assert first["sourceId"] != other["sourceId"]


def test_postgres_identity_ignores_secrets_but_distinguishes_database(tmp_path: Path) -> None:
    web = _frontend(tmp_path)
    first = build_visualization_runtime_info(SimpleNamespace(
        database_url="postgres://alice:secret-password@DB.EXAMPLE/app?sslkey=private.pem&password=secret"
    ), web)
    rotated = build_visualization_runtime_info(SimpleNamespace(
        database_url="postgresql://bob:different@db.example:5432/app?sslmode=require"
    ), web)
    other = build_visualization_runtime_info(SimpleNamespace(
        database_url="postgresql://bob:different@db.example:5432/other"
    ), web)
    assert first["storageKind"] == "postgresql"
    assert first["sourceId"] == rotated["sourceId"]
    assert first["sourceId"] != other["sourceId"]
    assert not any(word in json.dumps(first) for word in ("alice", "secret", "DB.EXAMPLE", "private.pem"))


def test_postgres_location_query_is_honored_without_hashing_credentials(tmp_path: Path) -> None:
    web = _frontend(tmp_path)
    direct = build_visualization_runtime_info(SimpleNamespace(
        database_url="postgresql://u:p@other:5433/selected"
    ), web)
    options = build_visualization_runtime_info(SimpleNamespace(
        database_url="postgresql://x:token@ignored/base?host=other&port=5433&dbname=selected&password=hide"
    ), web)
    assert direct["sourceId"] == options["sourceId"]


def test_postgres_socket_directory_case_is_significant(tmp_path: Path) -> None:
    web = _frontend(tmp_path)
    first = build_visualization_runtime_info(SimpleNamespace(
        database_url="postgresql:///selected?host=/var/DATA/postgresql"
    ), web)
    second = build_visualization_runtime_info(SimpleNamespace(
        database_url="postgresql:///selected?host=/var/data/postgresql"
    ), web)
    assert first["sourceId"] != second["sourceId"]


@pytest.mark.parametrize("store", [
    SimpleNamespace(), SimpleNamespace(path=":memory:"),
    SimpleNamespace(database_url="postgres://user:very-secret@host:not-a-port/db"),
    SimpleNamespace(database_url="postgres://user:very-secret@host"),
])
def test_unknown_sources_are_explicit_and_redacted(tmp_path: Path, store: object) -> None:
    info = build_visualization_runtime_info(store, _frontend(tmp_path))
    assert info["status"] == "warning"
    assert info["sourceId"] == "unavailable"
    assert "source_identity_unavailable" in info["warnings"]
    assert "very-secret" not in json.dumps(info)


def test_build_fingerprint_tracks_actual_asset_contents(tmp_path: Path) -> None:
    first_web = _frontend(tmp_path / "one")
    second_web = _frontend(tmp_path / "two")
    store = SimpleNamespace(path=tmp_path / "db")
    first = build_visualization_runtime_info(store, first_web)
    second = build_visualization_runtime_info(store, second_web)
    assert first["buildId"] == second["buildId"]
    (second_web / "workstream-layout.js").write_text("export const updated = true;", encoding="utf-8")
    changed = build_visualization_runtime_info(store, second_web)
    assert first["buildId"] != changed["buildId"]
    (second_web / "vendor" / "g6.bundle.js").write_text("// revised intent card renderer", encoding="utf-8")
    changed_cards = build_visualization_runtime_info(store, second_web)
    assert changed["buildId"] != changed_cards["buildId"]
    (second_web / "map-split-pane.js").write_text("export const updatedSplitter = true;", encoding="utf-8")
    changed_splitter = build_visualization_runtime_info(store, second_web)
    assert changed_cards["buildId"] != changed_splitter["buildId"]
    assert changed_splitter["sourceId"] == first["sourceId"]


@pytest.mark.parametrize("replacement,warning", [
    ('import "./map-split-pane.js?v=old";', "frontend_version_mismatch"),
    ("", "frontend_version_marker_missing"),
])
def test_split_pane_dependency_version_is_part_of_release_contract(
    tmp_path: Path, replacement: str, warning: str,
) -> None:
    web = _frontend(tmp_path)
    panel = web / "state-map-panel.js"
    panel.write_text(
        panel.read_text(encoding="utf-8").replace(
            f'import "./map-split-pane.js?v={FRONTEND_VERSION}";', replacement,
        ), encoding="utf-8",
    )
    info = build_visualization_runtime_info(SimpleNamespace(path=tmp_path / "db"), web)
    assert info["status"] == "warning"
    assert warning in info["warnings"]


def test_missing_split_pane_asset_is_not_reported_as_a_complete_build(tmp_path: Path) -> None:
    web = _frontend(tmp_path)
    (web / "map-split-pane.js").unlink()
    info = build_visualization_runtime_info(SimpleNamespace(path=tmp_path / "db"), web)
    assert info["status"] == "warning"
    assert "missing_asset:map-split-pane.js" in info["warnings"]


def test_mismatched_frontend_markers_are_not_reported_as_current(tmp_path: Path) -> None:
    info = build_visualization_runtime_info(SimpleNamespace(path=tmp_path / "db"), _frontend(tmp_path, "old"))
    assert info["frontendVersion"] == "old"
    assert info["expectedFrontendVersion"] == FRONTEND_VERSION
    assert info["status"] == "warning"
    assert "frontend_version_mismatch" in info["warnings"]


def test_missing_assets_do_not_expose_paths(tmp_path: Path) -> None:
    info = build_visualization_runtime_info(SimpleNamespace(path=tmp_path / "db"), tmp_path / "missing")
    assert info["frontendVersion"] == "unknown"
    assert info["status"] == "warning"
    assert str(tmp_path) not in json.dumps(info)


def test_launcher_pins_database_and_selected_env_without_writes(tmp_path: Path) -> None:
    root, database = _checkout(tmp_path)
    selected = tmp_path / "selected.env"
    selected.write_text("EXAMPLE=selected\nGM_AGENT_DB_PATH=wrong.db\n", encoding="utf-8")
    (root / ".env").write_text("ROOT_ONLY=should-not-load", encoding="utf-8")
    before = database.read_bytes()
    config = build_launch_config(
        code_root=root, db_path=database, env_file=selected, port=3040,
        no_workers=True, inherited_environment={"INHERITED": "retained"},
    )
    assert config.environment["GM_AGENT_DB_PATH"] == str(database.resolve())
    assert config.environment["GM_AGENT_DATABASE_URL"] == ""
    assert config.environment["GM_AGENT_ENV_FILE"] == str(selected.resolve())
    assert config.environment["EXAMPLE"] == "selected"
    assert config.environment["GM_AGENT_PORT"] == "3040"
    assert config.environment["GM_AGENT_ASYNC_PROCESSING_ENABLED"] == "false"
    assert "ROOT_ONLY" not in config.environment
    assert database.read_bytes() == before


@pytest.mark.parametrize("location", ["process", "file"])
def test_launcher_rejects_conflicting_postgres_without_secret_disclosure(tmp_path: Path, location: str) -> None:
    root, database = _checkout(tmp_path)
    url = "postgresql://sensitive:top-secret@private/db"
    inherited = {"GM_AGENT_DATABASE_URL": url} if location == "process" else {}
    if location == "file":
        (root / ".env").write_text(f"GM_AGENT_DATABASE_URL={url}", encoding="utf-8")
    with pytest.raises(ValueError) as raised:
        build_launch_config(code_root=root, db_path=database, inherited_environment=inherited)
    assert "conflicts" in str(raised.value)
    assert "top-secret" not in str(raised.value)


def test_launcher_rejects_missing_or_relative_database(tmp_path: Path) -> None:
    root, _ = _checkout(tmp_path)
    missing = tmp_path / "missing.db"
    for database in (missing, Path("relative.db")):
        with pytest.raises(ValueError):
            build_launch_config(code_root=root, db_path=database, inherited_environment={})
    assert not missing.exists()


def test_launcher_rejects_empty_database_and_invalid_checkout(tmp_path: Path) -> None:
    root, database = _checkout(tmp_path)
    database.write_bytes(b"")
    with pytest.raises(ValueError, match="initialized SQLite"):
        build_launch_config(code_root=root, db_path=database, inherited_environment={})
    with pytest.raises(ValueError, match="server.py"):
        build_launch_config(code_root=tmp_path, db_path=database, inherited_environment={})
    assert database.stat().st_size == 0


def test_launcher_rejects_missing_explicit_environment_file(tmp_path: Path) -> None:
    root, database = _checkout(tmp_path)
    with pytest.raises(ValueError, match="environment file"):
        build_launch_config(
            code_root=root, db_path=database, env_file=tmp_path / "absent.env", inherited_environment={},
        )


@pytest.mark.parametrize("port", [0, 65536])
def test_launcher_rejects_invalid_port(tmp_path: Path, port: int) -> None:
    root, database = _checkout(tmp_path)
    with pytest.raises(ValueError, match="--port"):
        build_launch_config(code_root=root, db_path=database, port=port, inherited_environment={})
