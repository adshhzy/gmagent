from __future__ import annotations

from urllib.parse import unquote

import pytest

from gmagent.dbconfig import (
    POSTGRES_DATABASE,
    POSTGRES_USER,
    build_database_url,
    resolve_database_url,
)
from gmagent.storage import create_integration_store


def test_build_database_url_uses_cellmem_owner_and_gmagent_db() -> None:
    assert POSTGRES_USER == "cellmem"
    assert POSTGRES_DATABASE == "gmagent"
    url = build_database_url("db.example:5432", "s3cret!", sslmode="require")
    assert url == (
        "postgresql://cellmem:s3cret%21@db.example:5432/gmagent"
        "?sslmode=require&connect_timeout=5"
    )
    assert unquote("s3cret%21") == "s3cret!"


def test_build_database_url_defaults_port_and_localhost_ssl(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("SQL_SSLMODE", raising=False)
    url = build_database_url("127.0.0.1", "pw")
    assert url == (
        "postgresql://cellmem:pw@127.0.0.1:5432/gmagent"
        "?sslmode=disable&connect_timeout=5"
    )


def test_resolve_database_url_from_sql_server(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GM_AGENT_DATABASE_URL", raising=False)
    monkeypatch.setenv("SQL_SERVER", "pg.internal:5432")
    monkeypatch.setenv("SQL_PASSWD", "pw")
    monkeypatch.setenv("SQL_SSLMODE", "require")
    assert resolve_database_url() == (
        "postgresql://cellmem:pw@pg.internal:5432/gmagent"
        "?sslmode=require&connect_timeout=5"
    )


def test_resolve_database_url_requires_sql_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GM_AGENT_DATABASE_URL", raising=False)
    monkeypatch.delenv("SQL_SERVER", raising=False)
    monkeypatch.delenv("SQL_PASSWD", raising=False)
    with pytest.raises(ValueError, match="SQL_SERVER"):
        resolve_database_url()


def test_create_integration_store_rejects_non_postgres_explicit_url() -> None:
    with pytest.raises(ValueError, match="postgresql"):
        create_integration_store(database_url="mysql://db/gmagent")
