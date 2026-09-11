"""Source-only reset contracts. Temporary SQLite and a PG SQL-contract double."""
from __future__ import annotations

import hashlib
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from threading import Barrier, Event

import pytest

from gmagent.group_formation.participant_repository import ParticipantDraftRepository
from gmagent.group_formation.participants import ParticipantDraft
from gmagent.integration_store import IntegrationStore, ParticipantDraftStorageMixin
from gmagent.scenarios.module_runtime import ScenarioDispatchContext


@pytest.fixture
def reset_repo(tmp_path):
    store = IntegrationStore(tmp_path / "reset-fixture.sqlite3")
    repo = ParticipantDraftRepository(store)
    ctx = ScenarioDispatchContext(tenant_id="tenant", platform="im", origin_group_key="source",
        requester_id="owner", requester_name="Owner", requester_type="human",
        requester_permissions=(), message_id="m1", text="建群")
    return repo, ctx


def draft(ctx, identifier="draft-1", **kwargs):
    return ParticipantDraft(id=identifier, tenant_id=ctx.tenant_id, platform=ctx.platform,
        origin_group_key=ctx.origin_group_key, requester_id=ctx.requester_id, purpose="复盘",
        source_message_ids=[ctx.message_id], **kwargs)


def create(repo, ctx, identifier="draft-1", **kwargs):
    return repo.mutate(ctx, lambda _: draft(ctx, identifier, **kwargs))


def stamped(repo, ctx, **kwargs):
    return replace(ctx, external_context={**ctx.external_context,
        "participantResetGeneration": repo.group_generation(ctx.origin_group_key)}, **kwargs)


def test_reset_removes_all_actor_scopes_and_receipts_for_exact_origin_only(reset_repo):
    repo, ctx = reset_repo
    first = create(repo, ctx)
    create(repo, replace(ctx, message_id="m2"), "draft-2", dialogue_state="paused")
    coworker = replace(ctx, requester_id="coworker")
    create(repo, coworker, "coworker-draft")
    other = replace(ctx, origin_group_key="source-extra")
    preserved = create(repo, other, "other-draft", status="created", group_key="source")
    result = repo.reset_group("source")
    assert result == {"groupKey": "source", "generation": 1,
                      "removed": {"receipts": 3, "sessions": 3, "scopes": 2}}
    assert repo.load(ctx) is None and repo.load(ctx, first.id) is None
    assert repo.list_drafts(ctx) == repo.list_drafts(coworker) == []
    assert repo.load_receipt(ctx, "m1") is None
    assert repo.lookup_reply_version(ctx, "m1") is None
    assert repo.load(other) == preserved and repo.load_receipt(other, "m1") == preserved
    assert repo.group_generation("source-extra") == 0


def test_reset_never_deletes_created_target_group_or_mock_provisioning_artifacts(reset_repo):
    repo, ctx = reset_repo
    create(repo, ctx, status="created", group_key="created-target", external_group_id="external-target")
    record = {"group_key": "created-target", "tenant_id": "tenant", "platform": "im",
              "group_id": "external-target", "display_name": "Created group", "group_members": [{"id": "owner"}]}
    repo.store.save_group(record)
    with repo.store._connection() as conn:
        conn.execute("INSERT INTO group_provisioning_mock_group VALUES (?,?)", ("external-target", '{"kept":true}'))
        conn.execute("INSERT INTO group_provisioning_mock_receipt VALUES (?,?)", ("request-id", '{"kept":true}'))
    before = repo.store.load_group("created-target")
    repo.reset_group("source")
    assert repo.store.load_group("created-target") == before
    with repo.store._connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM group_provisioning_mock_group").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM group_provisioning_mock_receipt").fetchone()[0] == 1


def test_legacy_scope_only_and_immutable_receipts_are_cleared(reset_repo):
    repo, ctx = reset_repo
    legacy = draft(ctx, schema_version="participant-draft/1")
    payload = legacy.model_dump_json(by_alias=True)
    event = hashlib.sha256((repo.scope(ctx) + "\x1f" + ctx.message_id).encode()).hexdigest()[:28]
    with repo.store._connection() as conn:
        conn.execute("INSERT INTO participant_draft_scope VALUES (?,?)", (repo.scope(ctx), payload))
        conn.execute("INSERT INTO participant_draft_receipt VALUES (?,?)", (event, payload))
    result = repo.reset_group(ctx.origin_group_key)
    assert result["removed"] == {"receipts": 1, "sessions": 0, "scopes": 1}
    assert repo.load(ctx) is None and repo.load_receipt(ctx, ctx.message_id) is None
    reopened = ParticipantDraftRepository(IntegrationStore(repo.store.path))
    assert reopened.group_generation("source") == 1 and reopened.list_drafts(ctx) == []


def test_old_initial_request_cannot_repopulate_after_reset_without_prior_draft(reset_repo):
    repo, ctx = reset_repo
    old = stamped(repo, ctx)
    assert old.external_context["participantResetGeneration"] == 0
    repo.reset_group("source")
    called = []
    for stale in (old, ctx):  # unstamped legacy requests are also generation zero
        with pytest.raises(ValueError, match="^participant_group_reset$"):
            repo.mutate(stale, lambda _: called.append("must-not-run"), expected_revision=0)
    assert called == [] and repo.list_drafts(ctx) == []
    assert not repo.is_context_current(old)
    fresh = stamped(repo, ctx)
    assert repo.is_context_current(fresh)
    assert create(repo, fresh).id == "draft-1"


def test_old_receipt_cannot_replay_new_generation_even_with_reused_message_id(reset_repo):
    repo, ctx = reset_repo
    old = stamped(repo, ctx)
    create(repo, old, "old-draft")
    repo.reset_group("source")
    fresh = stamped(repo, ctx)
    new = create(repo, fresh, "new-draft")
    with pytest.raises(ValueError, match="^participant_group_reset$"):
        repo.mutate(old, lambda _: pytest.fail("stale callback executed"))
    assert repo.mutate(fresh, lambda _: pytest.fail("duplicate callback executed")) == new
    assert repo.load_receipt(fresh, ctx.message_id) == new


def test_existing_inflight_edit_is_fenced_before_callback_after_reset(reset_repo):
    repo, ctx = reset_repo
    create(repo, ctx)
    captured = stamped(repo, ctx, message_id="waiting-model")
    ready, release = Event(), Event()
    called = []

    def delayed_completion():
        local = ParticipantDraftRepository(IntegrationStore(repo.store.path))
        ready.set()
        assert release.wait(5)
        try:
            local.mutate(captured, lambda prior: called.append(prior), draft_id="draft-1", expected_revision=1)
        except ValueError as exc:
            return str(exc)

    with ThreadPoolExecutor(max_workers=1) as executor:
        pending = executor.submit(delayed_completion)
        assert ready.wait(5)
        repo.reset_group("source")
        release.set()
        assert pending.result(timeout=5) == "participant_group_reset"
    assert called == [] and repo.list_drafts(ctx) == []


def test_reset_serializes_after_already_started_local_mutation(reset_repo):
    repo, ctx = reset_repo
    entered, release, resetting = Event(), Event(), Event()

    def mutate():
        local = ParticipantDraftRepository(IntegrationStore(repo.store.path))
        def callback(prior):
            entered.set()
            assert release.wait(5)
            return draft(ctx)
        return local.mutate(ctx, callback)

    def reset():
        resetting.set()
        return repo.reset_group("source")

    with ThreadPoolExecutor(max_workers=2) as executor:
        mutation = executor.submit(mutate)
        assert entered.wait(5)
        cleanup = executor.submit(reset)
        assert resetting.wait(5)
        assert not cleanup.done()
        release.set()
        assert mutation.result(timeout=5).id == "draft-1"
        assert cleanup.result(timeout=5)["removed"]["sessions"] == 1
    assert repo.group_generation("source") == 1 and repo.list_drafts(ctx) == []


def test_reset_rolls_back_generation_and_all_deletions_on_storage_error(reset_repo):
    repo, ctx = reset_repo
    original = create(repo, ctx)
    with repo.store._connection() as conn:
        conn.execute("""CREATE TRIGGER prevent_test_reset BEFORE DELETE ON participant_draft_sessions
                        BEGIN SELECT RAISE(ABORT, 'fixture-reset-aborted'); END""")
    with pytest.raises(Exception, match="fixture-reset-aborted"):
        repo.reset_group("source")
    assert repo.group_generation("source") == 0
    assert repo.load(ctx) == original and repo.load_receipt(ctx, ctx.message_id) == original


def test_concurrent_resets_advance_one_durable_generation_each(reset_repo):
    repo, ctx = reset_repo
    create(repo, ctx)
    barrier = Barrier(2)

    def reset(_):
        store = IntegrationStore(repo.store.path)
        barrier.wait(5)
        return store.reset_participant_group("source")

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(reset, range(2)))
    assert sorted(result["generation"] for result in results) == [1, 2]
    assert sum(result["removed"]["sessions"] for result in results) == 1
    assert repo.group_generation("source") == 2


@pytest.mark.parametrize("group_key", [None, "", "   "])
def test_reset_rejects_missing_origin(reset_repo, group_key):
    repo, ctx = reset_repo
    original = create(repo, ctx)
    with pytest.raises(ValueError, match="participant_reset_requires_origin_group"):
        repo.reset_group(group_key)
    assert repo.load(ctx) == original


@pytest.mark.parametrize("token", [True, "0", -1, None])
def test_invalid_generation_token_is_not_coerced(reset_repo, token):
    repo, ctx = reset_repo
    ctx = replace(ctx, external_context={"participantResetGeneration": token})
    with pytest.raises(ValueError, match="participant_reset_generation_invalid"):
        create(repo, ctx)


def test_store_reset_without_optional_participant_tables_is_safe(tmp_path):
    store = IntegrationStore(tmp_path / "feature-disabled.sqlite3")
    assert store.participant_group_generation("source") == 0
    assert store.reset_participant_group("source") == {"groupKey": "source", "generation": 1,
        "removed": {"receipts": 0, "sessions": 0, "scopes": 0}}
    assert store.participant_group_generation("source") == 1


def test_origin_matching_is_parameterized_not_prefix_or_like(reset_repo):
    repo, ctx = reset_repo
    injection = replace(ctx, origin_group_key="source%' OR 1=1 --")
    original = create(repo, ctx)
    create(repo, injection, "literal-origin-draft")
    repo.reset_group(injection.origin_group_key)
    assert repo.load(ctx) == original
    assert repo.load(injection) is None


def test_postgres_reset_sql_contract_uses_exact_origin_and_transaction_lock():
    """SQL shape only; this test does not claim a live PostgreSQL integration."""
    statements = []
    class Cursor:
        rowcount = 2
        def __init__(self, row=None):
            self.row = row
        def fetchone(self):
            return self.row
    class Connection:
        def execute(self, sql, parameters=()):
            statements.append((sql, parameters))
            if "to_regclass" in sql:
                return Cursor({"relation": parameters[0]})
            if "SELECT generation" in sql:
                return Cursor({"generation": 1})
            return Cursor()
    class PGContractStore(ParticipantDraftStorageMixin):
        shared_across_replicas = True
        @contextmanager
        def _connection(self):
            yield Connection()
    result = PGContractStore().reset_participant_group("exact-origin")
    assert result["generation"] == 1
    assert statements[0][1] == ("participant-origin:exact-origin",)
    deletes = [(sql, params) for sql, params in statements if sql.startswith("DELETE")]
    assert len(deletes) == 3
    assert all("payload_json::jsonb ->> 'originGroupKey'=%s" in sql
               and params == ("exact-origin",) for sql, params in deletes)
    assert all("group_state" not in sql and "group_provisioning" not in sql for sql, _ in deletes)
