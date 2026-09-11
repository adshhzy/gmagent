"""Opt-in real PostgreSQL queue contracts, isolated in a disposable schema.

Set BOTH GM_GROUP_PROVISIONING_PG_TESTS=1 and
GM_GROUP_PROVISIONING_TEST_DATABASE_URL to a dedicated test database. Never
fall back to the application's production URL. No real IM calls are made.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
import os
import re
import threading
import uuid
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import pytest

from gmagent.integration_store import ProvisioningLeaseConflictError


@pytest.fixture
def pg_stores(monkeypatch):
    enabled = os.getenv("GM_GROUP_PROVISIONING_PG_TESTS", "").lower() in {"1", "true", "yes"}
    url = os.getenv("GM_GROUP_PROVISIONING_TEST_DATABASE_URL", "").strip()
    if not enabled or not url:
        pytest.skip("real PostgreSQL provisioning contracts require explicit opt-in and a dedicated test URL")
    if not url.startswith(("postgresql://", "postgres://")):
        pytest.fail("test database URL must use PostgreSQL", pytrace=False)
    # These are database contracts, not IM acceptance. Never use an external
    # adapter inherited from the developer's surrounding application settings.
    monkeypatch.setenv("GM_GROUP_PROVISIONING_MODE", "mock")
    psycopg = pytest.importorskip("psycopg")
    pytest.importorskip("psycopg_pool")
    from psycopg import sql
    from gmagent.postgres_store import PostgresIntegrationStore

    schema = f"gm_provisioning_test_{uuid.uuid4().hex}"
    assert re.fullmatch(r"gm_provisioning_test_[a-f0-9]{32}", schema)
    try:
        control = psycopg.connect(url, connect_timeout=5, autocommit=True)
    except Exception as exc:
        pytest.fail(f"PostgreSQL test connection unavailable ({type(exc).__name__}); details redacted", pytrace=False)
    stores = []
    created = False
    try:
        control.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        created = True
        parts = urlsplit(url)
        query = dict(parse_qsl(parts.query, keep_blank_values=True))
        query["options"] = f"-csearch_path={schema} -cstatement_timeout=5000"
        query["connect_timeout"] = "5"
        scoped_url = urlunsplit(parts._replace(query=urlencode(query)))
        try:
            stores.append(PostgresIntegrationStore(scoped_url))
            stores.append(PostgresIntegrationStore(scoped_url))
        except Exception as exc:
            pytest.fail(f"PostgreSQL contract schema unavailable ({type(exc).__name__}); details redacted", pytrace=False)
        yield stores
    finally:
        for store in stores:
            store.close()
        if created:
            # Only the exact generated schema created by this fixture is ever
            # removed. User/default/public schemas are not cleanup targets.
            control.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
        control.close()


def _approved(store):
    from gmagent.core_service import GMAgentCoreService
    core = GMAgentCoreService(store=store)
    formation = core.group_formation_service
    session = formation.create_session({
        "tenantId": "contract-test", "platform": "test-im", "requesterId": "tester",
        "purpose": "分析退款原因并写报告",
    })
    team = next(item for item in session.current_recommendation.recommendations
                if not item.missing_required_capabilities)
    session = formation.select_recommendation(session.id, {
        "expectedRevision": session.revision, "recommendationId": team.id, "actorId": "tester",
    })
    service = core.group_provisioning_service
    plan = service.create_plan(session.id, {
        "expectedSessionRevision": session.revision, "actorId": "tester",
    })
    approved = service.approve_plan(plan.id, {
        "expectedRevision": plan.revision, "actorId": "tester", "executeImmediately": False,
    })
    return service, approved


def test_postgres_concurrent_claim_is_exclusive_and_skips_locked_jobs(pg_stores):
    service, approved = _approved(pg_stores[0])
    queued = service.enqueue_plan(approved.id, {"expectedRevision": approved.revision, "actorId": "tester"})
    barrier = threading.Barrier(2)
    def claim(index):
        barrier.wait()
        return pg_stores[index].claim_group_provisioning_job(worker_id=f"worker-{index}")
    with ThreadPoolExecutor(2) as executor:
        claims = list(executor.map(claim, range(2)))
    assert sum(item is not None for item in claims) == 1
    owner = next(item for item in claims if item)
    assert owner["plan_id"] == queued.id
    pg_stores[0].finish_group_provisioning_job(queued.id, worker_id=owner["worker_id"],
        lease_token=owner["lease_token"], retry_after_seconds=0)
    with pg_stores[0]._connection() as locked:
        locked.execute("SELECT plan_id FROM group_provisioning_job WHERE plan_id=%s FOR UPDATE", (queued.id,))
        assert pg_stores[1].claim_group_provisioning_job(worker_id="skip-locked") is None


def test_postgres_expired_owner_cannot_checkpoint_or_finish(pg_stores):
    service, approved = _approved(pg_stores[0])
    queued = service.enqueue_plan(approved.id, {"expectedRevision": approved.revision, "actorId": "tester"})
    old = pg_stores[0].claim_group_provisioning_job(worker_id="old")
    with pg_stores[1]._connection() as connection:
        connection.execute("UPDATE group_provisioning_job SET leased_until=%s WHERE plan_id=%s", (
            (datetime.now(UTC) - timedelta(seconds=1)).isoformat(), queued.id,
        ))
    new = pg_stores[1].claim_group_provisioning_job(worker_id="new")
    assert new["lease_token"] > old["lease_token"]
    with pytest.raises(ProvisioningLeaseConflictError):
        pg_stores[0].update_group_provisioning_plan(plan=service._plan_record(queued),
            expected_revision=queued.revision, event={}, execution_lease=old)
    with pytest.raises(ProvisioningLeaseConflictError):
        pg_stores[0].finish_group_provisioning_job(queued.id,
            worker_id="old", lease_token=old["lease_token"])
    assert service.get_plan(queued.id).revision == queued.revision


def test_postgres_admission_is_atomic_and_replay_does_not_resurrect_job(pg_stores, monkeypatch):
    store = pg_stores[0]
    service, approved = _approved(store)
    updated = approved.model_copy(deep=True)
    updated.revision += 1
    updated.status = "queued"
    event = service._event_record(updated, event_type="provisioning_queued",
        actor_id="tester", source_message_id="same-message", payload={})
    original = store._insert_group_provisioning_event
    def unavailable(*args, **kwargs):
        raise RuntimeError("injected event persistence failure")
    monkeypatch.setattr(store, "_insert_group_provisioning_event", unavailable)
    with pytest.raises(RuntimeError, match="injected event"):
        store.update_group_provisioning_plan(plan=service._plan_record(updated),
            expected_revision=approved.revision, event=event, enqueue_job=True)
    assert service.get_plan(approved.id).revision == approved.revision
    assert store.load_group_provisioning_job(approved.id) is None
    monkeypatch.setattr(store, "_insert_group_provisioning_event", original)
    barrier = threading.Barrier(2)
    def enqueue(index):
        barrier.wait()
        return pg_stores[index].update_group_provisioning_plan(plan=service._plan_record(updated),
            expected_revision=approved.revision, event=event, enqueue_job=True)
    with ThreadPoolExecutor(2) as executor:
        results = list(executor.map(enqueue, range(2)))
    assert all(item["revision"] == updated.revision for item in results)
    claimed = store.claim_group_provisioning_job(worker_id="owner")
    store.finish_group_provisioning_job(approved.id, worker_id="owner", lease_token=claimed["lease_token"])
    before = store.load_group_provisioning_job(approved.id)
    replay = pg_stores[1].update_group_provisioning_plan(plan=service._plan_record(updated),
        expected_revision=approved.revision, event=event, enqueue_job=True)
    assert replay["revision"] == updated.revision
    assert store.load_group_provisioning_job(approved.id) == before
