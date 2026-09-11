"""Offline repository contracts for independently resumable participant drafts."""
from __future__ import annotations

import hashlib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier

import pytest

from gmagent.group_formation.participant_repository import ParticipantDraftRepository
from gmagent.group_formation.participants import ParticipantDraft
from gmagent.integration_store import IntegrationStore
from gmagent.scenarios.module_runtime import ScenarioDispatchContext


@pytest.fixture
def repository(tmp_path):
    store = IntegrationStore(tmp_path / "participants.sqlite3")
    repo = ParticipantDraftRepository(store)
    context = ScenarioDispatchContext(
        tenant_id="tenant", platform="im", origin_group_key="source",
        requester_id="owner", requester_name="Owner", requester_type="human",
        requester_permissions=(), message_id="message-1", text="建群", group_members=(),
    )
    return repo, context


def make_draft(context, identifier="draft-a", **kwargs):
    return ParticipantDraft(
        id=identifier, tenant_id=context.tenant_id, platform=context.platform,
        origin_group_key=context.origin_group_key, requester_id=context.requester_id,
        purpose="客户上线", **kwargs,
    )


def create(repo, context, identifier="draft-a", **kwargs):
    return repo.mutate(context, lambda _: make_draft(context, identifier, **kwargs))


def update_name(prior):
    return prior.model_copy(update={"display_name": "更新的群", "revision": prior.revision + 1})


def test_compatibility_export_and_empty_reads(repository):
    from gmagent.group_formation.participants import ParticipantDraftRepository as LegacyExport

    repo, context = repository
    assert LegacyExport is ParticipantDraftRepository
    assert repo.load(context) is None
    assert repo.load(context, "missing") is None
    assert repo.list_drafts(context) == []
    assert repo.lookup_reply(context, "missing") is None
    assert repo.lookup_reply(context, None) is None


def test_new_requests_preserve_prior_and_update_selected_cas(repository):
    repo, context = repository
    first = create(repo, context)
    second = repo.mutate(replace(context, message_id="message-2"),
                         lambda prior: make_draft(context, "draft-b"), expected_revision=first.revision)
    assert repo.load(context).id == second.id
    assert [d.id for d in repo.list_drafts(context)] == [second.id, first.id]
    assert repo.load(context, first.id) == first

    updated = repo.mutate(replace(context, message_id="message-3"), update_name,
                          draft_id=first.id, expected_revision=first.revision)
    assert updated.id == first.id and updated.revision == 2
    assert repo.load(context).id == first.id
    assert [d.id for d in repo.list_drafts(context)] == [first.id, second.id]
    assert repo.load(context, second.id) == second


def test_restart_retains_all_sessions_dialogue_and_original_receipts(repository):
    repo, context = repository
    first = create(repo, context, source_message_ids=["question-a"],
                   pending_questions=[{"field": "purpose", "revision": 1}], last_related_at=1234)
    create(repo, replace(context, message_id="message-2"), "draft-b", dialogue_state="paused")
    restarted = ParticipantDraftRepository(IntegrationStore(repo.store.path))
    assert [d.id for d in restarted.list_drafts(context)] == ["draft-b", "draft-a"]
    assert restarted.load(context, "draft-a").pending_questions == first.pending_questions
    assert restarted.lookup_reply(context, "question-a").id == "draft-a"

    def never(_):
        pytest.fail("A durable event replay must not execute its callback")

    assert restarted.mutate(context, never, draft_id="draft-b", expected_revision=999) == first
    assert restarted.load(context).id == "draft-b"  # replay does not change focus


@pytest.mark.parametrize("field", ["tenant_id", "platform", "origin_group_key", "requester_id"])
def test_scopes_isolate_reads_selected_updates_and_replies(repository, field):
    repo, context = repository
    first = create(repo, context, source_message_ids=["question-a"])
    stranger = replace(context, **{field: "other"})
    assert repo.load(stranger) is None
    assert repo.load(stranger, first.id) is None
    assert repo.list_drafts(stranger) == []
    assert repo.lookup_reply(stranger, "question-a") is None
    with pytest.raises(ValueError, match="draft_not_found"):
        repo.mutate(stranger, update_name, draft_id=first.id, expected_revision=first.revision)
    # Message IDs and draft IDs can repeat in another scope without collision.
    other = create(repo, stranger, first.id)
    assert getattr(other, field) == "other"
    assert repo.load(context, first.id) == first
    assert len(repo.list_drafts(stranger)) == 1


def test_selected_cas_checks_selected_revision_not_latest(repository):
    repo, context = repository
    create(repo, context)
    older = repo.mutate(replace(context, message_id="message-2"), update_name,
                         draft_id="draft-a", expected_revision=1)
    create(repo, replace(context, message_id="message-3"), "draft-b")
    with pytest.raises(ValueError, match="draft_revision_conflict"):
        repo.mutate(replace(context, message_id="message-4"), update_name,
                    draft_id="draft-a", expected_revision=1)
    assert repo.load(context).id == "draft-b"
    assert repo.load(context, "draft-a") == older
    updated = repo.mutate(replace(context, message_id="message-4"), update_name,
                          draft_id="draft-a", expected_revision=2)
    assert updated.revision == 3  # failed CAS did not consume the event


def test_duplicate_event_cannot_mutate_another_draft(repository):
    repo, context = repository
    create(repo, context)
    second = create(repo, replace(context, message_id="message-2"), "draft-b")
    event = replace(context, message_id="message-3")
    first_result = repo.mutate(event, update_name, draft_id="draft-a", expected_revision=1)
    calls = []
    result = repo.mutate(event, lambda draft: calls.append(draft), draft_id="draft-b", expected_revision=1)
    assert calls == []
    assert result == first_result
    assert repo.load(context, "draft-b") == second


def test_unknown_selected_draft_never_falls_back_to_latest(repository):
    repo, context = repository
    first = create(repo, context)
    with pytest.raises(ValueError, match="draft_not_found"):
        repo.mutate(replace(context, message_id="message-2"), update_name,
                    draft_id="missing", expected_revision=0)
    assert repo.load(context) == first


@pytest.mark.parametrize("field", ["tenant_id", "platform", "origin_group_key", "requester_id"])
def test_callback_cannot_move_draft_to_another_scope(repository, field):
    repo, context = repository
    first = create(repo, context)
    event = replace(context, message_id="message-2")
    with pytest.raises(ValueError, match="draft_scope_mismatch"):
        repo.mutate(event, lambda draft: draft.model_copy(update={field: "other"}),
                    draft_id=first.id, expected_revision=1)
    assert repo.load(context) == first
    assert repo.mutate(event, update_name, draft_id=first.id, expected_revision=1).revision == 2


def test_explicit_selection_cannot_rename_id_or_overwrite_another_session(repository):
    repo, context = repository
    first = create(repo, context)
    second = create(repo, replace(context, message_id="message-2"), "draft-b")
    with pytest.raises(ValueError, match="draft_id_mismatch"):
        repo.mutate(replace(context, message_id="message-3"),
                    lambda draft: draft.model_copy(update={"id": second.id}),
                    draft_id=first.id, expected_revision=1)
    with pytest.raises(ValueError, match="draft_id_conflict"):
        repo.mutate(replace(context, message_id="message-3"),
                    lambda draft: draft.model_copy(update={"id": first.id}), expected_revision=1)
    assert repo.load(context, first.id) == first
    assert repo.load(context, second.id) == second


def test_legacy_scope_and_receipt_are_readable_then_archived_atomically(repository):
    repo, context = repository
    legacy = make_draft(context, schema_version="participant-draft/1", revision=7)
    # Omit the new dialogue fields to reproduce a database written by v1.
    payload = legacy.model_dump_json(by_alias=True, exclude={
        "pending_questions", "dialogue_state", "last_related_at", "source_message_ids",
        "routing_trace", "continuation_window_seconds",
    })
    scope = repo.scope(context)
    event_key = hashlib.sha256((scope + "\x1f" + context.message_id).encode()).hexdigest()[:28]
    with repo.store._connection() as conn:
        conn.execute("INSERT INTO participant_draft_scope VALUES (?,?)", (scope, payload))
        conn.execute("INSERT INTO participant_draft_receipt VALUES (?,?)", (event_key, payload))
    reopened = ParticipantDraftRepository(IntegrationStore(repo.store.path))
    assert reopened.load(context).revision == 7
    assert reopened.load(context, legacy.id).id == legacy.id
    assert [draft.id for draft in reopened.list_drafts(context)] == [legacy.id]
    assert reopened.mutate(context, lambda _: pytest.fail("legacy receipt was lost"), expected_revision=0).revision == 7
    second = reopened.mutate(replace(context, message_id="message-2"),
                              lambda prior: make_draft(context, "draft-b"), expected_revision=7)
    assert [draft.id for draft in reopened.list_drafts(context)] == [second.id, legacy.id]
    assert reopened.load(context, legacy.id).revision == 7
    with reopened.store._connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM participant_draft_sessions").fetchone()[0] == 2


def test_failed_legacy_mutation_rolls_back_archive_and_receipt(repository):
    repo, context = repository
    legacy = make_draft(context)
    with repo.store._connection() as conn:
        conn.execute("INSERT INTO participant_draft_scope VALUES (?,?)",
                     (repo.scope(context), legacy.model_dump_json(by_alias=True)))
    with pytest.raises(ValueError, match="draft_revision_conflict"):
        repo.mutate(context, update_name, expected_revision=99)
    with repo.store._connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM participant_draft_sessions").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM participant_draft_receipt").fetchone()[0] == 0
    assert repo.load(context) == legacy


def test_reply_lookup_requires_unique_recorded_message(repository):
    repo, context = repository
    create(repo, context, source_message_ids=["question-a", "shared-question"])
    create(repo, replace(context, message_id="message-2"), "draft-b",
           source_message_ids=["question-b", "shared-question"])
    assert repo.lookup_reply(context, "question-a").id == "draft-a"
    assert repo.lookup_reply(context, "question-b").id == "draft-b"
    assert repo.lookup_reply(context, "shared-question") is None


def test_concurrent_same_revision_has_exactly_one_winner(repository):
    repo, context = repository
    create(repo, context)
    create(repo, replace(context, message_id="message-2"), "draft-b")
    barrier = Barrier(2)

    def run(message_id):
        local = ParticipantDraftRepository(IntegrationStore(repo.store.path))
        barrier.wait(timeout=10)
        try:
            return local.mutate(replace(context, message_id=message_id), update_name,
                                draft_id="draft-a", expected_revision=1).revision
        except ValueError as exc:
            return str(exc)

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(run, ["message-3", "message-4"]))
    assert sorted(map(str, results)) == ["2", "draft_revision_conflict"]
    assert repo.load(context, "draft-a").revision == 2
    assert repo.load(context, "draft-b").revision == 1


def test_terminal_and_paused_drafts_remain_available_for_service_filtering(repository):
    repo, context = repository
    create(repo, context, status="created")
    create(repo, replace(context, message_id="message-2"), "draft-b", status="cancelled")
    create(repo, replace(context, message_id="message-3"), "draft-c", dialogue_state="paused")
    assert [draft.id for draft in repo.list_drafts(context)] == ["draft-c", "draft-b", "draft-a"]


def test_source_reply_returns_original_revision_not_latest_after_restart(repository):
    repo, context = repository
    first = create(repo, context, source_message_ids=[context.message_id])
    updated = repo.mutate(replace(context, message_id="message-2"),
        lambda prior: prior.model_copy(update={
            "revision": prior.revision + 1,
            "source_message_ids": [*prior.source_message_ids, "message-2"],
        }), draft_id=first.id, expected_revision=1)
    restarted = ParticipantDraftRepository(IntegrationStore(repo.store.path))
    current, replied_revision = restarted.lookup_reply_version(context, context.message_id)
    assert current == updated and current.revision == 2
    assert replied_revision == 1
    assert restarted.load_receipt(context, context.message_id) == first
    assert restarted.lookup_reply_version(context, "message-2") == (updated, 2)
    assert restarted.load(context) == updated  # historical reads never reset focus


@pytest.mark.parametrize("field", ["tenant_id", "platform", "origin_group_key", "requester_id"])
def test_source_reply_receipts_are_scoped(repository, field):
    repo, context = repository
    create(repo, context, source_message_ids=[context.message_id])
    stranger = replace(context, **{field: "other"})
    assert repo.load_receipt(stranger, context.message_id) is None
    assert repo.lookup_reply_version(stranger, context.message_id) is None


def test_source_reply_without_matching_historical_proof_fails_closed(repository):
    repo, context = repository
    create(repo, context, source_message_ids=["message-2", "no-receipt"])
    create(repo, replace(context, message_id="message-2"), "draft-b")
    assert repo.lookup_reply(context, "message-2").id == "draft-a"
    assert repo.load_receipt(context, "message-2").id == "draft-b"
    assert repo.lookup_reply_version(context, "message-2") is None
    assert repo.lookup_reply_version(context, "no-receipt") is None
    assert repo.lookup_reply_version(context, None) is None
    assert repo.load_receipt(context, "no-receipt") is None
    assert repo.load_receipt(context, None) is None
