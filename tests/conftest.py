from __future__ import annotations

import os

import pytest


# Prevent server.py's collection-time .env loader from enabling paid formation
# inference before per-test fixtures can install their isolated configuration.
os.environ["GM_GROUP_FORMATION_LLM_ENABLED"] = "false"


@pytest.fixture(autouse=True)
def _stable_legacy_pipeline_for_existing_regressions(monkeypatch: pytest.MonkeyPatch):
    """Keep historical assertions on v4; V5/V6 tests opt in explicitly.

    Production defaults to V6 when this environment variable is absent.  The
    old regression suite asserts v4 routing labels and monkeypatches the two
    former LLM contracts, so running it through the new single-call contract
    would test neither implementation correctly.
    """

    monkeypatch.setenv("GM_AGENT_INTENT_PIPELINE_VERSION", "4")
    # Existing regression tests must never consume paid provider traffic merely
    # because server.py loaded a developer .env during test collection. LLM
    # formation tests inject a fake interpreter or opt in explicitly.
    monkeypatch.setenv("GM_GROUP_FORMATION_LLM_ENABLED", "false")
