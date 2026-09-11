"""Read-only deployment checks. Configuration and Mock tests are not live IM acceptance."""
from __future__ import annotations

import argparse
from datetime import UTC, datetime
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sys
from typing import Mapping


def _flag(value: str, default: bool = False) -> bool:
    return value.strip().lower() in {"1", "true", "yes"} if value.strip() else default


def check_readiness(config: Mapping[str, str], *, check_database: bool = False) -> dict:
    url = config.get("GM_AGENT_DATABASE_URL", "").strip()
    postgres_url = url.startswith(("postgresql://", "postgres://"))
    mode = config.get("GM_GROUP_PROVISIONING_MODE", "mock").strip().lower()
    dependencies = {
        "psycopg": importlib.util.find_spec("psycopg") is not None,
        "psycopg_pool": importlib.util.find_spec("psycopg_pool") is not None,
    }
    checks = {
        "postgresConfiguration": "configured" if postgres_url else "missing_or_invalid",
        "postgresDependencies": "available" if all(dependencies.values()) else "missing",
        "postgresReadOnlyProbe": "not_checked",
        "provisioningSchema": "not_checked",
        "backgroundWorker": "configured" if _flag(config.get("GM_GROUP_PROVISIONING_ASYNC_ENABLED", "true")) else "disabled",
        "externalIMAdapter": "mock_only" if mode == "mock" else "host_injection_unverified",
        "liveIMAcceptance": "not_verified",
    }
    database_details: dict[str, object] = {}
    if check_database and postgres_url and dependencies["psycopg"]:
        try:
            import psycopg
            # Do not instantiate PostgresIntegrationStore here: its constructor
            # may auto-create schema. This connection and every query are read-only.
            with psycopg.connect(url, connect_timeout=5) as connection:
                # Preserve URL search_path/SSL options. Read-only transaction
                # properties are set before the first query, and timeout is
                # local to this diagnostic transaction.
                connection.read_only = True
                connection.execute("SET LOCAL statement_timeout = '5s'")
                connection.execute("SELECT 1").fetchone()
                checks["postgresReadOnlyProbe"] = "passed"
                tables = ("group_provisioning_plan", "group_provisioning_event", "group_provisioning_job", "outbox")
                existing = {name: connection.execute("SELECT to_regclass(%s)", (name,)).fetchone()[0] is not None
                            for name in tables}
                database_details["requiredTables"] = existing
                checks["provisioningSchema"] = "present" if all(existing.values()) else "missing_tables"
        except Exception as exc:
            checks["postgresReadOnlyProbe"] = "failed"
            # Exception text can contain endpoints or connection strings. Only
            # the category is surfaced; credentials are never printed.
            database_details["errorCategory"] = type(exc).__name__
    elif check_database:
        checks["postgresReadOnlyProbe"] = "unavailable"
    blockers = []
    if not postgres_url:
        blockers.append("PostgreSQL connection is not configured.")
    if not all(dependencies.values()):
        blockers.append("PostgreSQL Python dependencies are unavailable.")
    if checks["postgresReadOnlyProbe"] != "passed":
        blockers.append("The read-only PostgreSQL connectivity check has not passed.")
    if checks["provisioningSchema"] != "present":
        blockers.append("The required durable queue/outbox schema has not been verified.")
    if checks["backgroundWorker"] != "configured":
        blockers.append("The provisioning background worker is disabled.")
    blockers.append("A real platform adapter and its live acceptance run remain unverified; Mock success is not production acceptance.")
    return {
        "schemaVersion": "1.0", "checkedAt": datetime.now(UTC).isoformat(),
        "status": "not_ready", "productionReady": False,
        "scope": "read_only_configuration_and_postgres_probe",
        "checks": checks, "database": database_details, "blockers": blockers,
        "toolAvailability": {"psql": shutil.which("psql") is not None,
                             "docker": shutil.which("docker") is not None},
        "notes": [
            "This command never creates schema, groups or messages.",
            "Worker liveness, actual injected adapter capabilities and live platform acceptance must be checked by the host deployment.",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, help="explicit optional configuration file; values are never printed")
    parser.add_argument("--check-database", action="store_true", help="perform bounded read-only PostgreSQL queries")
    args = parser.parse_args()
    config = {}
    if args.env_file:
        try:
            for line in args.env_file.read_text(encoding="utf-8-sig").splitlines():
                stripped = line.strip()
                if stripped and not stripped.startswith("#") and "=" in stripped:
                    key, value = stripped.split("=", 1)
                    config[key.strip()] = value.strip().strip('"').strip("'")
        except OSError:
            print(json.dumps({"status": "not_ready", "productionReady": False,
                              "errorCategory": "environment_file_unreadable"}))
            return 2
    config.update(os.environ)
    print(json.dumps(check_readiness(config, check_database=args.check_database), ensure_ascii=False, indent=2))
    return 2


if __name__ == "__main__":
    sys.exit(main())
