"""Start an explicitly selected GM Agent checkout against an existing SQLite DB.

--read-only serves only existing maps without initializing the Agent or schema.
Without it this is the full server. --no-workers disables embedded processing
only; it does not disable HTTP writes or startup schema initialization.
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence


@dataclass(frozen=True)
class LaunchConfig:
    code_root: Path
    db_path: Path
    env_file: Path
    port: int
    no_workers: bool
    read_only: bool
    environment: dict[str, str]


def _absolute_path(value: str | Path, label: str) -> Path:
    path = Path(value)
    if not path.is_absolute():
        raise ValueError(f"{label} must be an absolute path")
    return path.resolve()


def _read_env_file(path: Path, *, required: bool) -> dict[str, str]:
    if not path.is_file():
        if required or path.exists():
            raise ValueError("Selected environment file does not exist or is not a file")
        return {}
    values: dict[str, str] = {}
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except (OSError, UnicodeError):
        raise ValueError("Cannot read selected environment file") from None
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key:
            values[key] = value.strip().strip('"').strip("'")
    return values


def build_launch_config(
    *,
    code_root: str | Path,
    db_path: str | Path,
    port: int = 3030,
    env_file: str | Path | None = None,
    no_workers: bool = False,
    read_only: bool = False,
    inherited_environment: Mapping[str, str] | None = None,
    expected_source_id: str | None = None,
) -> LaunchConfig:
    """Validate without importing the server, connecting, or creating files."""
    root = _absolute_path(code_root, "--code-root")
    database = _absolute_path(db_path, "--db-path")
    if not (root / "server.py").is_file() or not (root / "gmagent").is_dir():
        raise ValueError("--code-root must contain server.py and gmagent/")
    if not (root / "web" / "agent-tasks.html").is_file():
        raise ValueError("--code-root does not contain the visualization frontend")
    if not database.is_file():
        raise ValueError("--db-path must be an existing SQLite file; no database was created")
    try:
        with database.open("rb") as handle:
            if handle.read(16) != b"SQLite format 3\x00":
                raise ValueError("--db-path must be an initialized SQLite database")
    except OSError:
        raise ValueError("Cannot read the explicitly selected SQLite database") from None
    if not 1 <= port <= 65535:
        raise ValueError("--port must be between 1 and 65535")
    if expected_source_id:
        from types import SimpleNamespace
        sys.path.insert(0, str(root))
        from gmagent.visualization.runtime_info import _source_identity
        if _source_identity(SimpleNamespace(path=database))[1] != expected_source_id:
            raise ValueError("Selected database does not match --expected-source-id; refusing startup")
    selected_env = _absolute_path(env_file, "--env-file") if env_file else root / ".env"
    file_environment = _read_env_file(selected_env, required=env_file is not None)
    inherited = dict(os.environ if inherited_environment is None else inherited_environment)
    # PostgreSQL normally wins over DB_PATH. Refuse conflicting selection,
    # including a hidden inherited URL, instead of silently changing databases.
    if any(
        config.get("GM_AGENT_DATABASE_URL", "").strip()
        for config in (inherited, file_environment)
    ):
        raise ValueError(
            "GM_AGENT_DATABASE_URL conflicts with explicit SQLite selection; "
            "unset it in the process and selected environment file before launching"
        )
    environment = {**file_environment, **inherited}
    environment.update({
        "GM_AGENT_ENV_FILE": str(selected_env),
        "GM_AGENT_DATABASE_URL": "",
        "GM_AGENT_DB_PATH": str(database),
        "GM_AGENT_HOST": "127.0.0.1",
        "GM_AGENT_PORT": str(port),
    })
    if no_workers or read_only:
        environment["GM_AGENT_ASYNC_PROCESSING_ENABLED"] = "false"
    return LaunchConfig(root, database, selected_env, port, no_workers, read_only, environment)


def launch(config: LaunchConfig) -> None:
    os.environ.update(config.environment)
    os.chdir(config.code_root)
    sys.path.insert(0, str(config.code_root))
    import uvicorn
    from gmagent.service_runtime import configure_service_event_loop_policy

    configure_service_event_loop_policy()
    if config.read_only:
        from gmagent.visualization.preview import create_visualization_preview_app

        app = create_visualization_preview_app(db_path=config.db_path, web_root=config.code_root / "web")
        uvicorn.run(app, host="127.0.0.1", port=config.port)
        return
    specification = importlib.util.spec_from_file_location("server", config.code_root / "server.py")
    if specification is None or specification.loader is None:
        raise RuntimeError("Cannot load explicitly selected server.py")
    server = importlib.util.module_from_spec(specification)
    sys.modules["server"] = server
    specification.loader.exec_module(server)
    uvicorn.run(server.app, host="127.0.0.1", port=config.port)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--code-root", required=True, help="Absolute GM Agent checkout directory")
    parser.add_argument("--db-path", required=True, help="Absolute existing SQLite database path")
    parser.add_argument("--port", type=int, default=3030)
    parser.add_argument("--env-file", help="Absolute .env file; defaults to selected checkout/.env")
    parser.add_argument("--expected-source-id", help="Fail closed if the explicit database has a different source identity")
    parser.add_argument(
        "--read-only", action="store_true",
        help="Serve only maps via SQLite read-only connections; no Agent or schema initialization",
    )
    parser.add_argument(
        "--no-workers", action="store_true",
        help="Disable embedded workers only (the full server remains writable)",
    )
    args = parser.parse_args(argv)
    try:
        config = build_launch_config(**vars(args))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    launch(config)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
