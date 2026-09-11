"""Durable, actor-scoped participant sessions with atomic revision fences.

The original scope table remains the latest-session pointer for compatibility.
Older drafts are retained in a separate table instead of being overwritten when
the same actor starts another request. Reads accept an unmigrated v1 database;
the next successful mutation archives its latest draft in the same transaction.
"""
from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .participants import ParticipantDraft


def _digest(*parts: str) -> str:
    # Keep the v1 scope and receipt keys unchanged, including their separators.
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()[:28]


class ParticipantDraftRepository:
    """Serialize each tenant/platform/origin/requester scope in the host store.

    Message receipts are scope-wide, deliberately not per draft. A retry routed
    to another draft must return the original result without running a second
    mutation. Revision checking, archival, pointer updates and receipts commit
    together. The callback must not perform network calls.
    """

    def __init__(self, store):
        self.store = store
        with store._connection() as conn:
            if store.shared_across_replicas:
                # Share the old lock name during rolling schema initialization.
                conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", ("participant-draft-schema/1",))
            conn.execute("CREATE TABLE IF NOT EXISTS participant_draft_scope (scope_key TEXT PRIMARY KEY, payload_json TEXT NOT NULL)")
            conn.execute("CREATE TABLE IF NOT EXISTS participant_draft_receipt (event_key TEXT PRIMARY KEY, payload_json TEXT NOT NULL)")
            conn.execute("""CREATE TABLE IF NOT EXISTS participant_draft_sessions (
                scope_key TEXT NOT NULL,
                draft_id TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                updated_order BIGINT NOT NULL,
                PRIMARY KEY (scope_key, draft_id)
            )""")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_participant_draft_sessions_order ON participant_draft_sessions(scope_key, updated_order)")
            conn.execute("""CREATE TABLE IF NOT EXISTS participant_draft_generation (
                origin_group_key TEXT PRIMARY KEY, generation BIGINT NOT NULL
            )""")

    def sql(self, query):
        return query.replace("?", "%s") if self.store.shared_across_replicas else query

    @staticmethod
    def scope(context):
        return _digest(context.tenant_id, context.platform, context.origin_group_key, context.requester_id)

    def group_generation(self, group_key: str) -> int:
        """Capture when dispatch starts, before any awaited model/recommendation."""
        return self.store.participant_group_generation(group_key)

    @staticmethod
    def context_generation(context) -> int:
        # Baseline legacy contexts are generation zero. After the first reset,
        # callers must capture the new generation explicitly; silently accepting
        # an unstamped old callback would resurrect a reset initial request.
        generation = context.external_context.get("participantResetGeneration", 0)
        if type(generation) is not int or generation < 0:
            raise ValueError("participant_reset_generation_invalid")
        return generation

    def is_context_current(self, context) -> bool:
        """Also fence read-only/clarification results before outbox publication."""
        return self.context_generation(context) == self.group_generation(context.origin_group_key)

    def reset_group(self, group_key: str) -> dict:
        """Clear source drafts and receipts, never groups created from them.

        The repository keeps no per-session memory cache. Durable generations
        invalidate callbacks holding old objects in an asynchronous stack.
        """
        return self.store.reset_participant_group(group_key)

    @staticmethod
    def _decode(row) -> ParticipantDraft | None:
        # Local import avoids the model/repository compatibility-export cycle.
        from .participants import ParticipantDraft

        return ParticipantDraft.model_validate_json(row["payload_json"]) if row else None

    def _latest(self, conn, scope):
        row = conn.execute(self.sql("SELECT payload_json FROM participant_draft_scope WHERE scope_key=?"), (scope,)).fetchone()
        return self._decode(row)

    def _by_id(self, conn, scope, draft_id):
        row = conn.execute(self.sql("SELECT payload_json FROM participant_draft_sessions WHERE scope_key=? AND draft_id=?"), (scope, draft_id)).fetchone()
        return self._decode(row)

    def load(self, context, draft_id=None) -> ParticipantDraft | None:
        """Read the latest draft, or a particular draft strictly in this scope."""
        scope = self.scope(context)
        with self.store._connection() as conn:
            if draft_id is not None:
                selected = self._by_id(conn, scope, draft_id)
                if selected is not None:
                    return selected
            latest = self._latest(conn, scope)
            return latest if draft_id is None or (latest and latest.id == draft_id) else None

    def list_drafts(self, context) -> list[ParticipantDraft]:
        """All drafts for this actor and source, most recently mutated first.

        Terminal or paused drafts are not filtered here; lifecycle selection is
        a service concern. A legacy-only draft is included without a read write.
        """
        scope = self.scope(context)
        with self.store._connection() as conn:
            rows = conn.execute(self.sql("SELECT payload_json FROM participant_draft_sessions WHERE scope_key=? ORDER BY updated_order DESC, draft_id"), (scope,)).fetchall()
            drafts = [self._decode(row) for row in rows]
            latest = self._latest(conn, scope)
        if latest is not None and all(draft.id != latest.id for draft in drafts):
            drafts.insert(0, latest)
        return drafts

    def lookup_reply(self, context, reply_id) -> ParticipantDraft | None:
        """Resolve a recorded message only when it uniquely identifies a draft.

        No cross-group or cross-actor enumeration is performed. Callers retain
        responsibility for checking lifecycle, question revision and authority.
        """
        if not reply_id:
            return None
        matches = [draft for draft in self.list_drafts(context)
                   if str(reply_id) in getattr(draft, "source_message_ids", [])]
        return matches[0] if len(matches) == 1 else None

    def load_receipt(self, context, message_id) -> ParticipantDraft | None:
        """Read the immutable result of one message in this actor/origin scope.

        This is the historical revision produced by the message, not the latest
        draft revision. It must not be used as a replacement for current state.
        """
        if not message_id:
            return None
        event = _digest(self.scope(context), str(message_id))
        with self.store._connection() as conn:
            row = conn.execute(self.sql("SELECT payload_json FROM participant_draft_receipt WHERE event_key=?"), (event,)).fetchone()
        return self._decode(row)

    def lookup_reply_version(self, context, reply_id) -> tuple[ParticipantDraft, int] | None:
        """Return current draft and the version associated with a source reply.

        Both a unique current association and a matching durable receipt are
        required. An identifier without historical proof is not safe authority
        to confirm the newest roster; conflicting or missing evidence fails
        closed instead of substituting the current revision.
        """
        draft = self.lookup_reply(context, reply_id)
        if draft is None:
            return None
        receipt = self.load_receipt(context, reply_id)
        if receipt is None or receipt.id != draft.id:
            return None
        return draft, receipt.revision

    def _next_order(self, conn, scope):
        row = conn.execute(self.sql("SELECT COALESCE(MAX(updated_order), 0) AS latest_order FROM participant_draft_sessions WHERE scope_key=?"), (scope,)).fetchone()
        return int(row["latest_order"]) + 1

    def _archive_legacy(self, conn, scope, latest):
        if latest is None:
            return
        conn.execute(self.sql("""INSERT INTO participant_draft_sessions(scope_key,draft_id,payload_json,updated_order)
            VALUES (?,?,?,?) ON CONFLICT(scope_key,draft_id) DO NOTHING"""),
            (scope, latest.id, latest.model_dump_json(by_alias=True), self._next_order(conn, scope)))

    def mutate(self, context, change, *, draft_id=None, expected_revision=None) -> ParticipantDraft:
        """Atomically mutate a selected draft, or the backwards-compatible latest.

        Default selection allows ``change`` to return a new ID to start another
        draft, preserving the previous one. Explicit ID selection may update
        only that existing draft. CAS is against the selected draft, never a
        different latest pointer. Duplicate events return their original result
        before CAS checking, even when a caller supplies another draft ID.
        """
        scope = self.scope(context)
        event = _digest(scope, context.message_id)
        with self.store._connection() as conn:
            if self.store.shared_across_replicas:
                self.store._participant_lock_origin(conn, context.origin_group_key)
                conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (scope,))
            else:
                conn.execute("BEGIN IMMEDIATE")
            if self.context_generation(context) != self.store._participant_generation_in_connection(conn, context.origin_group_key):
                raise ValueError("participant_group_reset")
            prior = conn.execute(self.sql("SELECT payload_json FROM participant_draft_receipt WHERE event_key=?"), (event,)).fetchone()
            if prior:
                return self._decode(prior)
            latest = self._latest(conn, scope)
            self._archive_legacy(conn, scope, latest)
            draft = latest if draft_id is None else self._by_id(conn, scope, draft_id)
            if draft_id is not None and draft is None:
                raise ValueError("draft_not_found")
            if expected_revision is not None and (draft.revision if draft else 0) != expected_revision:
                raise ValueError("draft_revision_conflict")
            updated = change(draft)
            if any(getattr(updated, field) != getattr(context, field) for field in (
                "tenant_id", "platform", "origin_group_key", "requester_id"
            )):
                raise ValueError("draft_scope_mismatch")
            if draft_id is not None and updated.id != draft_id:
                raise ValueError("draft_id_mismatch")
            if (draft is None or updated.id != draft.id) and self._by_id(conn, scope, updated.id) is not None:
                # Updating an older session must explicitly select it and fence
                # its revision, not silently overwrite it via the latest slot.
                raise ValueError("draft_id_conflict")
            payload = updated.model_dump_json(by_alias=True)
            conn.execute(self.sql("""INSERT INTO participant_draft_sessions(scope_key,draft_id,payload_json,updated_order)
                VALUES (?,?,?,?) ON CONFLICT(scope_key,draft_id) DO UPDATE SET
                payload_json=excluded.payload_json, updated_order=excluded.updated_order"""),
                (scope, updated.id, payload, self._next_order(conn, scope)))
            conn.execute(self.sql("INSERT INTO participant_draft_scope(scope_key,payload_json) VALUES (?,?) ON CONFLICT(scope_key) DO UPDATE SET payload_json=excluded.payload_json"), (scope, payload))
            conn.execute(self.sql("INSERT INTO participant_draft_receipt(event_key,payload_json) VALUES (?,?)"), (event, payload))
            return updated
