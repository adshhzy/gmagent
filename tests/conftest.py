"""Pytest bootstrap for gmagent.

Page / API tests import ``server`` at collection time. Provide a throwaway
SQLite path so those imports do not require a live PostgreSQL. Runtime
entrypoints never set ``GM_AGENT_TEST_STORE_PATH`` and always use
``SQL_SERVER`` + ``SQL_PASSWD``.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path


def pytest_configure() -> None:
    if os.getenv("GM_AGENT_TEST_STORE_PATH"):
        return
    root = Path(tempfile.mkdtemp(prefix="gmagent-pytest-"))
    os.environ["GM_AGENT_TEST_STORE_PATH"] = str(root / "state.db")
    # Keep page tests from starting embedded async workers against the temp store.
    os.environ.setdefault("GM_AGENT_ASYNC_PROCESSING_ENABLED", "false")
    os.environ.setdefault("GM_AGENT_ENVIRONMENT", "development")
