"""PostgreSQL connection settings for gmagent.

Aligns with CellMem / Multica: CCE only needs ``SQL_SERVER`` + ``SQL_PASSWD``.
Role and database names are fixed to match production:

    CREATE DATABASE gmagent OWNER = cellmem;
"""

from __future__ import annotations

import os
from urllib.parse import quote

POSTGRES_USER = "cellmem"
POSTGRES_DATABASE = "gmagent"


def build_database_url(sql_server: str, sql_password: str, *, sslmode: str | None = None) -> str:
    server = (sql_server or "").strip()
    if not server:
        raise ValueError("SQL_SERVER is required")
    if not sql_password:
        raise ValueError("SQL_PASSWD is required")
    if "://" in server or "/" in server:
        raise ValueError("SQL_SERVER must be host or host:port")
    if ":" not in server:
        server = f"{server}:5432"
    host = server.rsplit(":", 1)[0]
    if sslmode is None:
        sslmode = (os.getenv("SQL_SSLMODE") or "").strip()
    if not sslmode:
        if host in {"127.0.0.1", "localhost"}:
            sslmode = "disable"
        else:
            sslmode = "require"
    password = quote(sql_password, safe="")
    return (
        f"postgresql://{POSTGRES_USER}:{password}@{server}/{POSTGRES_DATABASE}"
        f"?sslmode={sslmode}&connect_timeout=5"
    )


def resolve_database_url(*, database_url: str | None = None) -> str:
    """Resolve the PostgreSQL DSN used by API / workers / dispatcher.

    Prefer an explicit ``database_url`` argument (tests). Otherwise require
    ``SQL_SERVER`` + ``SQL_PASSWD``. Legacy ``GM_AGENT_DATABASE_URL`` is still
    accepted when set, so rolling deploys do not break mid-cutover.
    """
    if database_url is not None:
        configured = database_url.strip()
        if not configured:
            raise ValueError("database_url must be a postgresql:// DSN when provided")
        if not configured.startswith(("postgresql://", "postgres://")):
            raise ValueError("database_url must use postgresql:// or postgres://")
        return configured

    legacy = (os.getenv("GM_AGENT_DATABASE_URL") or "").strip()
    if legacy:
        if not legacy.startswith(("postgresql://", "postgres://")):
            raise ValueError(
                "GM_AGENT_DATABASE_URL must use postgresql:// or postgres://"
            )
        return legacy

    return build_database_url(
        os.getenv("SQL_SERVER", ""),
        os.getenv("SQL_PASSWD", ""),
    )


def auto_create_schema_enabled() -> bool:
    return os.getenv("GM_AGENT_AUTO_CREATE_SCHEMA", "true").lower() not in {
        "0",
        "false",
        "no",
    }


__all__ = [
    "POSTGRES_DATABASE",
    "POSTGRES_USER",
    "auto_create_schema_enabled",
    "build_database_url",
    "resolve_database_url",
]
