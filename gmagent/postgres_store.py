from __future__ import annotations

import json
import hashlib
import os
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any, Iterator

from .integration_store import (
    FormationRevisionConflictError,
    OutboxLeaseConflictError,
    ProvisioningRevisionConflictError,
    ProvisioningJobStorageMixin,
    ParticipantDraftStorageMixin,
    StaleProcessingJobError,
    _decode,
    _json,
    _logical_message_payload,
    _now,
    _outbox_command_supersessions,
)

try:
    import psycopg
    from psycopg_pool import ConnectionPool
    from psycopg.rows import dict_row
except ImportError:  # pragma: no cover - exercised by configuration validation
    psycopg = None
    ConnectionPool = None
    dict_row = None


class PostgresIntegrationStore(ParticipantDraftStorageMixin, ProvisioningJobStorageMixin):
    """Shared PostgreSQL state, inbox, durable job queue, and transactional outbox."""

    shared_across_replicas = True

    def __init__(self, database_url: str, *, auto_create: bool = True) -> None:
        if psycopg is None or ConnectionPool is None:
            raise RuntimeError(
                "PostgreSQL storage requires psycopg and psycopg-pool; "
                "install requirements.txt"
            )
        self.database_url = database_url
        min_size = max(1, int(os.getenv("GM_AGENT_DB_POOL_MIN_SIZE", "1")))
        max_size = max(
            min_size,
            int(os.getenv("GM_AGENT_DB_POOL_MAX_SIZE", "10")),
        )
        self._pool = ConnectionPool(
            conninfo=database_url,
            min_size=min_size,
            max_size=max_size,
            kwargs={"row_factory": dict_row},
            open=True,
        )
        self._pool.wait(
            timeout=float(os.getenv("GM_AGENT_DB_CONNECT_TIMEOUT_SECONDS", "10"))
        )
        if auto_create:
            self._initialize()
            self._initialize_provisioning_jobs()

    @contextmanager
    def _connection(self) -> Iterator[Any]:
        with self._pool.connection() as connection:
            yield connection

    def close(self) -> None:
        self._pool.close()

    def _initialize(self) -> None:
        statements = [
            """
            CREATE TABLE IF NOT EXISTS group_state (
                group_key TEXT PRIMARY KEY,
                tenant_id TEXT NOT NULL,
                platform TEXT NOT NULL,
                group_id TEXT NOT NULL,
                display_name TEXT,
                group_members_json TEXT NOT NULL,
                metadata_json TEXT NOT NULL,
                context_json TEXT NOT NULL,
                snapshot_json TEXT NOT NULL,
                model TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """,
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_group_state_identity
            ON group_state(tenant_id, platform, group_id)
            """,
            """
            CREATE TABLE IF NOT EXISTS idempotency (
                idempotency_key TEXT PRIMARY KEY,
                group_key TEXT NOT NULL,
                message_id TEXT,
                response_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_idempotency_group
            ON idempotency(group_key, created_at)
            """,
            """
            CREATE TABLE IF NOT EXISTS outbox (
                id TEXT PRIMARY KEY,
                group_key TEXT NOT NULL,
                channel TEXT NOT NULL,
                event_type TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                attempts INTEGER NOT NULL DEFAULT 0,
                consumer TEXT,
                delivery_id TEXT,
                last_error TEXT,
                lease_owner TEXT,
                lease_until TEXT,
                next_attempt_at TEXT,
                last_attempt_at TEXT,
                dead_lettered_at TEXT,
                replay_count INTEGER NOT NULL DEFAULT 0,
                last_replayed_at TEXT,
                last_replayed_by TEXT,
                last_replay_reason TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                delivered_at TEXT
            )
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_outbox_delivery
            ON outbox(status, channel, created_at)
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_outbox_group
            ON outbox(group_key, created_at)
            """,
            """
            CREATE TABLE IF NOT EXISTS message_projection (
                group_key TEXT NOT NULL,
                message_id TEXT NOT NULL,
                message_version INTEGER NOT NULL,
                lifecycle_status TEXT NOT NULL,
                last_event_id TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (group_key, message_id)
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS message_event (
                receipt_id TEXT PRIMARY KEY,
                event_id TEXT NOT NULL,
                group_key TEXT NOT NULL,
                event_type TEXT NOT NULL,
                message_id TEXT NOT NULL,
                message_version INTEGER NOT NULL,
                sequence BIGINT,
                payload_json TEXT NOT NULL,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE (group_key, event_id)
            )
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_message_event_group_sequence
            ON message_event(group_key, sequence, created_at)
            """,
            """
            CREATE TABLE IF NOT EXISTS processing_job (
                id TEXT PRIMARY KEY,
                receipt_id TEXT NOT NULL UNIQUE REFERENCES message_event(receipt_id),
                group_key TEXT NOT NULL,
                event_id TEXT NOT NULL,
                event_type TEXT NOT NULL,
                message_id TEXT NOT NULL,
                message_version INTEGER NOT NULL,
                sequence BIGINT,
                priority INTEGER NOT NULL DEFAULT 20,
                status TEXT NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0,
                available_at TEXT NOT NULL,
                lease_owner TEXT,
                lease_until TEXT,
                result_json TEXT,
                last_error TEXT,
                created_at TEXT NOT NULL,
                started_at TEXT,
                completed_at TEXT,
                batch_id TEXT,
                analysis_mode TEXT,
                batch_size INTEGER,
                batch_index INTEGER,
                fallback_reason TEXT,
                batch_failure_meta_json TEXT,
                cohort_id TEXT,
                coalesce_deadline TEXT,
                updated_at TEXT NOT NULL
            )
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_processing_job_claim
            ON processing_job(status, available_at, priority, created_at)
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_processing_job_group
            ON processing_job(group_key, status, sequence, created_at)
            """,
            "ALTER TABLE processing_job ADD COLUMN IF NOT EXISTS batch_id TEXT",
            "ALTER TABLE processing_job ADD COLUMN IF NOT EXISTS analysis_mode TEXT",
            "ALTER TABLE processing_job ADD COLUMN IF NOT EXISTS batch_size INTEGER",
            "ALTER TABLE processing_job ADD COLUMN IF NOT EXISTS batch_index INTEGER",
            "ALTER TABLE processing_job ADD COLUMN IF NOT EXISTS fallback_reason TEXT",
            "ALTER TABLE processing_job ADD COLUMN IF NOT EXISTS batch_failure_meta_json TEXT",
            "ALTER TABLE processing_job ADD COLUMN IF NOT EXISTS cohort_id TEXT",
            "ALTER TABLE processing_job ADD COLUMN IF NOT EXISTS coalesce_deadline TEXT",
            "ALTER TABLE outbox ADD COLUMN IF NOT EXISTS lease_owner TEXT",
            "ALTER TABLE outbox ADD COLUMN IF NOT EXISTS lease_until TEXT",
            "ALTER TABLE outbox ADD COLUMN IF NOT EXISTS next_attempt_at TEXT",
            "ALTER TABLE outbox ADD COLUMN IF NOT EXISTS last_attempt_at TEXT",
            "ALTER TABLE outbox ADD COLUMN IF NOT EXISTS dead_lettered_at TEXT",
            (
                "ALTER TABLE outbox ADD COLUMN IF NOT EXISTS "
                "replay_count INTEGER NOT NULL DEFAULT 0"
            ),
            "ALTER TABLE outbox ADD COLUMN IF NOT EXISTS last_replayed_at TEXT",
            "ALTER TABLE outbox ADD COLUMN IF NOT EXISTS last_replayed_by TEXT",
            "ALTER TABLE outbox ADD COLUMN IF NOT EXISTS last_replay_reason TEXT",
            """
            CREATE INDEX IF NOT EXISTS idx_outbox_claim
            ON outbox(status, channel, next_attempt_at, created_at)
            """,
            """
            CREATE TABLE IF NOT EXISTS group_formation_session (
                id TEXT PRIMARY KEY,
                tenant_id TEXT NOT NULL,
                platform TEXT NOT NULL,
                origin_group_key TEXT,
                requester_id TEXT NOT NULL,
                requester_permissions_json TEXT NOT NULL,
                source_message_id TEXT,
                status TEXT NOT NULL,
                revision INTEGER NOT NULL,
                recommendation_revision INTEGER NOT NULL,
                raw_purpose TEXT NOT NULL,
                brief_json TEXT NOT NULL,
                current_recommendation_json TEXT NOT NULL,
                selected_recommendation_id TEXT,
                selected_agent_ids_json TEXT NOT NULL,
                last_feedback_patch_json TEXT,
                expires_at TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_formation_session_scope
            ON group_formation_session(
                origin_group_key, requester_id, status, updated_at
            )
            """,
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_formation_session_source
            ON group_formation_session(origin_group_key, source_message_id)
            WHERE source_message_id IS NOT NULL
            """,
            """
            CREATE TABLE IF NOT EXISTS group_formation_recommendation (
                id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL REFERENCES group_formation_session(id),
                session_revision INTEGER NOT NULL,
                recommendation_revision INTEGER NOT NULL,
                response_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE(session_id, recommendation_revision)
            )
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_formation_recommendation_session
            ON group_formation_recommendation(
                session_id, recommendation_revision
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS group_formation_event (
                id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL REFERENCES group_formation_session(id),
                event_type TEXT NOT NULL,
                actor_id TEXT,
                source_message_id TEXT,
                session_revision INTEGER NOT NULL,
                payload_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_formation_event_session
            ON group_formation_event(session_id, created_at)
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_formation_event_source_message
            ON group_formation_event(source_message_id, session_id)
            """,
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_formation_event_source_unique
            ON group_formation_event(session_id, source_message_id)
            WHERE source_message_id IS NOT NULL
            """,
            """
            CREATE TABLE IF NOT EXISTS group_provisioning_plan (
                id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL REFERENCES group_formation_session(id),
                tenant_id TEXT NOT NULL,
                platform TEXT NOT NULL,
                requester_id TEXT NOT NULL,
                status TEXT NOT NULL,
                revision INTEGER NOT NULL,
                selected_recommendation_id TEXT NOT NULL,
                selected_agent_ids_json TEXT NOT NULL,
                display_name TEXT NOT NULL,
                idempotency_key TEXT NOT NULL,
                source_message_id TEXT,
                approval_required BOOLEAN NOT NULL,
                high_risk BOOLEAN NOT NULL,
                risk_reasons_json TEXT NOT NULL,
                required_approval_permission TEXT,
                approved_by TEXT,
                approved_at TEXT,
                adapter_name TEXT NOT NULL,
                adapter_mode TEXT NOT NULL,
                external_group_id TEXT,
                group_key TEXT,
                steps_json TEXT NOT NULL,
                attempts INTEGER NOT NULL,
                last_error TEXT,
                adapter_payload_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                completed_at TEXT,
                UNIQUE(session_id, idempotency_key)
            )
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_group_provisioning_session
            ON group_provisioning_plan(session_id, created_at)
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_group_provisioning_status
            ON group_provisioning_plan(status, updated_at)
            """,
            """
            CREATE TABLE IF NOT EXISTS group_provisioning_event (
                id TEXT PRIMARY KEY,
                plan_id TEXT NOT NULL REFERENCES group_provisioning_plan(id),
                session_id TEXT NOT NULL REFERENCES group_formation_session(id),
                event_type TEXT NOT NULL,
                actor_id TEXT,
                source_message_id TEXT,
                plan_revision INTEGER NOT NULL,
                payload_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_group_provisioning_event_plan
            ON group_provisioning_event(plan_id, created_at)
            """,
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_group_provisioning_event_source
            ON group_provisioning_event(plan_id, source_message_id)
            WHERE source_message_id IS NOT NULL
            """,
        ]
        with self._connection() as connection:
            connection.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                ("gmagent-schema-v1",),
            )
            for statement in statements:
                connection.execute(statement)

    @staticmethod
    def _group_values(record: dict[str, Any], now: str) -> dict[str, Any]:
        return {
            "group_key": record["group_key"],
            "tenant_id": record["tenant_id"],
            "platform": record["platform"],
            "group_id": record["group_id"],
            "display_name": record.get("display_name"),
            "group_members_json": _json(record.get("group_members", [])),
            "metadata_json": _json(record.get("metadata", {})),
            "context_json": _json(record.get("context", {})),
            "snapshot_json": _json(record.get("snapshot", {})),
            "model": record.get("model"),
            "created_at": record.get("created_at") or now,
            "updated_at": now,
        }

    def _upsert_group(self, connection: Any, record: dict[str, Any], now: str) -> None:
        connection.execute(
            """
            INSERT INTO group_state (
                group_key, tenant_id, platform, group_id, display_name,
                group_members_json, metadata_json, context_json, snapshot_json,
                model, created_at, updated_at
            ) VALUES (
                %(group_key)s, %(tenant_id)s, %(platform)s, %(group_id)s,
                %(display_name)s, %(group_members_json)s, %(metadata_json)s,
                %(context_json)s, %(snapshot_json)s, %(model)s, %(created_at)s,
                %(updated_at)s
            )
            ON CONFLICT(group_key) DO UPDATE SET
                tenant_id=EXCLUDED.tenant_id,
                platform=EXCLUDED.platform,
                group_id=EXCLUDED.group_id,
                display_name=EXCLUDED.display_name,
                group_members_json=EXCLUDED.group_members_json,
                metadata_json=EXCLUDED.metadata_json,
                context_json=EXCLUDED.context_json,
                snapshot_json=EXCLUDED.snapshot_json,
                model=EXCLUDED.model,
                updated_at=EXCLUDED.updated_at
            """,
            self._group_values(record, now),
        )

    def save_group(self, record: dict[str, Any]) -> None:
        with self._connection() as connection:
            self._upsert_group(connection, record, _now())

    def commit_processing_result(
        self,
        *,
        group_record: dict[str, Any],
        idempotency_key: str,
        message_id: str | None,
        response_factory: Any,
        outbox_items: list[dict[str, Any]],
        processing_job_id: str | None = None,
        processing_worker_id: str | None = None,
    ) -> dict[str, Any]:
        now = _now()
        outbox_ids = [f"out_{uuid.uuid4().hex}" for _ in outbox_items]
        response = response_factory(outbox_ids)
        with self._connection() as connection:
            if processing_job_id:
                current = connection.execute(
                    """
                    SELECT j.status, j.event_type, j.message_version, j.lease_owner,
                           p.message_version AS current_version,
                           p.lifecycle_status
                    FROM processing_job j
                    LEFT JOIN message_projection p
                      ON p.group_key=j.group_key AND p.message_id=j.message_id
                    WHERE j.id=%s
                    FOR UPDATE OF j
                    """,
                    (processing_job_id,),
                ).fetchone()
                expected = (
                    "recalled"
                    if current and current["event_type"] == "message.recalled"
                    else "active"
                )
                if (
                    not current
                    or current["status"] != "processing"
                    or (
                        processing_worker_id is not None
                        and current["lease_owner"] != processing_worker_id
                    )
                    or current["current_version"] is None
                    or int(current["message_version"]) != int(current["current_version"])
                    or current["lifecycle_status"] != expected
                ):
                    raise StaleProcessingJobError(processing_job_id)
            self._upsert_group(connection, group_record, now)
            self._supersede_pending_outbox_commands(
                connection,
                group_record["group_key"],
                _outbox_command_supersessions(outbox_items),
                now,
            )
            for item_id, item in zip(outbox_ids, outbox_items, strict=True):
                connection.execute(
                    """
                    INSERT INTO outbox (
                        id, group_key, channel, event_type, payload_json, status,
                        attempts, created_at, updated_at
                    ) VALUES (%s, %s, %s, %s, %s, 'pending', 0, %s, %s)
                    """,
                    (
                        item_id,
                        group_record["group_key"],
                        item["channel"],
                        item["event_type"],
                        _json(item.get("payload", {})),
                        now,
                        now,
                    ),
                )
            connection.execute(
                """
                INSERT INTO idempotency (
                    idempotency_key, group_key, message_id, response_json, created_at
                ) VALUES (%s, %s, %s, %s, %s)
                """,
                (
                    idempotency_key,
                    group_record["group_key"],
                    message_id,
                    _json(response),
                    now,
                ),
            )
        return response

    def commit_processing_batch_result(
        self,
        *,
        group_record: dict[str, Any],
        items: list[dict[str, Any]],
        processing_worker_id: str,
    ) -> list[dict[str, Any]]:
        if not items:
            return []
        now = _now()
        responses: list[dict[str, Any]] = []
        with self._connection() as connection:
            for item in items:
                job_id = str(item["processing_job_id"])
                current = connection.execute(
                    """
                    SELECT j.status, j.event_type, j.message_version, j.lease_owner,
                           p.message_version AS current_version, p.lifecycle_status
                    FROM processing_job j
                    LEFT JOIN message_projection p
                      ON p.group_key=j.group_key AND p.message_id=j.message_id
                    WHERE j.id=%s FOR UPDATE OF j
                    """,
                    (job_id,),
                ).fetchone()
                expected = (
                    "recalled"
                    if current and current["event_type"] == "message.recalled"
                    else "active"
                )
                if (
                    not current
                    or current["status"] != "processing"
                    or current["lease_owner"] != processing_worker_id
                    or current["current_version"] is None
                    or int(current["message_version"]) != int(current["current_version"])
                    or current["lifecycle_status"] != expected
                ):
                    raise StaleProcessingJobError(job_id)
            self._upsert_group(connection, group_record, now)
            self._supersede_pending_outbox_commands(
                connection,
                group_record["group_key"],
                _outbox_command_supersessions([
                    outbox_item
                    for item in items
                    for outbox_item in item.get("outbox_items", [])
                ]),
                now,
            )
            for item in items:
                outbox_items = item.get("outbox_items", [])
                outbox_ids = [f"out_{uuid.uuid4().hex}" for _ in outbox_items]
                response = dict(item["response"])
                response["emittedOutboxIds"] = outbox_ids
                responses.append(response)
                for outbox_id, outbox_item in zip(
                    outbox_ids,
                    outbox_items,
                    strict=True,
                ):
                    connection.execute(
                        """
                        INSERT INTO outbox (
                            id, group_key, channel, event_type, payload_json, status,
                            attempts, created_at, updated_at
                        ) VALUES (%s, %s, %s, %s, %s, 'pending', 0, %s, %s)
                        """,
                        (
                            outbox_id,
                            group_record["group_key"],
                            outbox_item["channel"],
                            outbox_item["event_type"],
                            _json(outbox_item.get("payload", {})),
                            now,
                            now,
                        ),
                    )
                connection.execute(
                    """
                    INSERT INTO idempotency (
                        idempotency_key, group_key, message_id, response_json, created_at
                    ) VALUES (%s, %s, %s, %s, %s)
                    """,
                    (
                        item["idempotency_key"],
                        group_record["group_key"],
                        item.get("message_id"),
                        _json(response),
                        now,
                    ),
                )
                row = connection.execute(
                    """
                    UPDATE processing_job
                    SET status='completed', result_json=%s,
                        analysis_mode='micro_batch', lease_until=NULL,
                        completed_at=%s, updated_at=%s
                    WHERE id=%s AND status='processing' AND lease_owner=%s
                    RETURNING receipt_id
                    """,
                    (
                        _json(response),
                        now,
                        now,
                        item["processing_job_id"],
                        processing_worker_id,
                    ),
                ).fetchone()
                if not row:
                    raise StaleProcessingJobError(str(item["processing_job_id"]))
                connection.execute(
                    """
                    UPDATE message_event SET status='completed', updated_at=%s
                    WHERE receipt_id=%s
                    """,
                    (now, row["receipt_id"]),
                )
        return responses

    def load_group(self, group_key: str) -> dict[str, Any] | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM group_state WHERE group_key=%s",
                (group_key,),
            ).fetchone()
        return self._group_row(row) if row else None

    def find_group(
        self,
        tenant_id: str,
        platform: str,
        group_id: str,
    ) -> dict[str, Any] | None:
        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT * FROM group_state
                WHERE tenant_id=%s AND platform=%s AND group_id=%s LIMIT 1
                """,
                (tenant_id, platform, group_id),
            ).fetchone()
        return self._group_row(row) if row else None

    def list_groups(self) -> list[dict[str, Any]]:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM group_state ORDER BY updated_at DESC"
            ).fetchall()
        return [self._group_row(row, compact=True) for row in rows]

    def delete_group(self, group_key: str) -> None:
        with self._connection() as connection:
            for table in (
                "processing_job",
                "message_event",
                "message_projection",
                "idempotency",
                "outbox",
                "group_state",
            ):
                connection.execute(
                    f"DELETE FROM {table} WHERE group_key=%s",
                    (group_key,),
                )

    def get_idempotent_response(self, key: str) -> dict[str, Any] | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT response_json FROM idempotency WHERE idempotency_key=%s",
                (key,),
            ).fetchone()
        return _decode(row["response_json"], {}) if row else None

    def save_idempotent_response(
        self,
        key: str,
        group_key: str,
        message_id: str | None,
        response: dict[str, Any],
    ) -> None:
        with self._connection() as connection:
            connection.execute(
                """
                INSERT INTO idempotency (
                    idempotency_key, group_key, message_id, response_json, created_at
                ) VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT(idempotency_key) DO NOTHING
                """,
                (key, group_key, message_id, _json(response), _now()),
            )

    def enqueue(
        self,
        group_key: str,
        channel: str,
        event_type: str,
        payload: dict[str, Any],
    ) -> str:
        item_id = f"out_{uuid.uuid4().hex}"
        now = _now()
        with self._connection() as connection:
            connection.execute(
                """
                INSERT INTO outbox (
                    id, group_key, channel, event_type, payload_json, status,
                    attempts, created_at, updated_at
                ) VALUES (%s, %s, %s, %s, %s, 'pending', 0, %s, %s)
                """,
                (item_id, group_key, channel, event_type, _json(payload), now, now),
            )
        return item_id

    def enqueue_once(
        self,
        group_key: str,
        channel: str,
        event_type: str,
        payload: dict[str, Any],
        *,
        dedupe_key: str,
    ) -> str:
        normalized_key = dedupe_key.strip()
        if not normalized_key:
            raise ValueError("outbox dedupe_key is required")
        item_id = "out_d_" + hashlib.sha256(
            normalized_key.encode("utf-8")
        ).hexdigest()[:32]
        now = _now()
        with self._connection() as connection:
            inserted = connection.execute(
                """
                INSERT INTO outbox (
                    id, group_key, channel, event_type, payload_json, status,
                    attempts, created_at, updated_at
                ) VALUES (%s, %s, %s, %s, %s, 'pending', 0, %s, %s)
                ON CONFLICT(id) DO NOTHING
                RETURNING id
                """,
                (item_id, group_key, channel, event_type, _json(payload), now, now),
            ).fetchone()
            if inserted is None:
                existing = connection.execute(
                    "SELECT * FROM outbox WHERE id=%s",
                    (item_id,),
                ).fetchone()
                if existing is None or (
                    str(existing["group_key"]) != group_key
                    or str(existing["channel"]) != channel
                    or str(existing["event_type"]) != event_type
                    or _decode(existing["payload_json"], {}) != payload
                ):
                    raise ValueError(
                        "outbox dedupe_key was reused with a different event"
                    )
        return item_id

    def create_formation_session(
        self,
        session: dict[str, Any],
        recommendation: dict[str, Any],
        event: dict[str, Any],
    ) -> dict[str, Any]:
        with self._connection() as connection:
            source_message_id = session.get("source_message_id")
            if source_message_id and session.get("origin_group_key"):
                existing = connection.execute(
                    """
                    SELECT * FROM group_formation_session
                    WHERE origin_group_key=%s AND source_message_id=%s
                    """,
                    (session["origin_group_key"], source_message_id),
                ).fetchone()
                if existing:
                    return self._formation_session_row(existing)
            inserted = connection.execute(
                """
                INSERT INTO group_formation_session (
                    id, tenant_id, platform, origin_group_key, requester_id,
                    requester_permissions_json, source_message_id, status,
                    revision, recommendation_revision, raw_purpose, brief_json,
                    current_recommendation_json, selected_recommendation_id,
                    selected_agent_ids_json, last_feedback_patch_json,
                    expires_at, created_at, updated_at
                ) VALUES (
                    %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s, %s, %s, %s, %s
                )
                ON CONFLICT (origin_group_key, source_message_id)
                    WHERE source_message_id IS NOT NULL
                DO NOTHING
                RETURNING id
                """,
                self._formation_session_values(session),
            ).fetchone()
            if inserted is None:
                existing = connection.execute(
                    """
                    SELECT * FROM group_formation_session
                    WHERE origin_group_key=%s AND source_message_id=%s
                    """,
                    (session.get("origin_group_key"), source_message_id),
                ).fetchone()
                if existing:
                    return self._formation_session_row(existing)
                raise RuntimeError("formation_session_create_conflict_without_row")
            self._insert_formation_recommendation(connection, recommendation)
            self._insert_formation_event(connection, event)
        return dict(session)

    def load_formation_session(self, session_id: str) -> dict[str, Any] | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM group_formation_session WHERE id=%s",
                (session_id,),
            ).fetchone()
        return self._formation_session_row(row) if row else None

    def find_active_formation_session(
        self,
        *,
        origin_group_key: str,
        requester_id: str,
        reply_to_message_id: str | None = None,
        include_inactive: bool = False,
    ) -> dict[str, Any] | None:
        statuses = (
            "('awaiting_selection', 'selected', 'cancelled', 'expired')"
            if include_inactive
            else "('awaiting_selection', 'selected')"
        )
        with self._connection() as connection:
            row = None
            if reply_to_message_id:
                row = connection.execute(
                    """
                    SELECT s.* FROM group_formation_session s
                    LEFT JOIN group_formation_event e ON e.session_id=s.id
                    WHERE s.origin_group_key=%s AND s.requester_id=%s
                      AND s.status IN """ + statuses + """
                      AND (s.source_message_id=%s OR e.source_message_id=%s)
                    ORDER BY s.updated_at DESC LIMIT 1
                    """,
                    (
                        origin_group_key,
                        requester_id,
                        reply_to_message_id,
                        reply_to_message_id,
                    ),
                ).fetchone()
                if row is None:
                    delivered = connection.execute(
                        """
                        SELECT payload_json FROM outbox
                        WHERE group_key=%s AND channel='im'
                          AND status='delivered' AND delivery_id=%s
                        ORDER BY delivered_at DESC LIMIT 1
                        """,
                        (origin_group_key, reply_to_message_id),
                    ).fetchone()
                    payload = (
                        _decode(delivered["payload_json"], {})
                        if delivered is not None
                        else {}
                    )
                    formation = payload.get("groupFormationSession") or {}
                    provisioning = payload.get("groupProvisioningPlan") or {}
                    scenario = payload.get("specialScenario") or {}
                    session_id = (
                        formation.get("sessionId")
                        or provisioning.get("sessionId")
                        or scenario.get("rootInstanceId")
                    )
                    if session_id:
                        row = connection.execute(
                            """
                            SELECT * FROM group_formation_session
                            WHERE id=%s AND origin_group_key=%s AND requester_id=%s
                              AND status IN """ + statuses + """
                            LIMIT 1
                            """,
                            (session_id, origin_group_key, requester_id),
                        ).fetchone()
            else:
                rows = connection.execute(
                    """
                    SELECT * FROM group_formation_session
                    WHERE origin_group_key=%s AND requester_id=%s
                      AND status IN """ + statuses + """
                    ORDER BY updated_at DESC LIMIT 2
                    """,
                    (origin_group_key, requester_id),
                ).fetchall()
                row = rows[0] if len(rows) == 1 else None
        return self._formation_session_row(row) if row else None

    def update_formation_session(
        self,
        *,
        session: dict[str, Any],
        expected_revision: int,
        event: dict[str, Any],
        recommendation: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        with self._connection() as connection:
            source_message_id = event.get("source_message_id")
            if source_message_id:
                prior_event = connection.execute(
                    """
                    SELECT 1 FROM group_formation_event
                    WHERE session_id=%s AND source_message_id=%s
                    """,
                    (session["id"], source_message_id),
                ).fetchone()
                if prior_event:
                    current = connection.execute(
                        "SELECT * FROM group_formation_session WHERE id=%s",
                        (session["id"],),
                    ).fetchone()
                    if current:
                        return self._formation_session_row(current)
            row = connection.execute(
                """
                UPDATE group_formation_session SET
                    status=%s, revision=%s, recommendation_revision=%s,
                    brief_json=%s, current_recommendation_json=%s,
                    selected_recommendation_id=%s, selected_agent_ids_json=%s,
                    last_feedback_patch_json=%s, expires_at=%s, updated_at=%s
                WHERE id=%s AND revision=%s
                RETURNING id
                """,
                (
                    session["status"], session["revision"],
                    session["recommendation_revision"], _json(session["brief"]),
                    _json(session["current_recommendation"]),
                    session.get("selected_recommendation_id"),
                    _json(session.get("selected_agent_ids", [])),
                    _json(session["last_feedback_patch"])
                    if session.get("last_feedback_patch") else None,
                    session["expires_at"], session["updated_at"],
                    session["id"], expected_revision,
                ),
            ).fetchone()
            if row is None:
                current = connection.execute(
                    """
                    SELECT revision FROM group_formation_session WHERE id=%s
                    """,
                    (session["id"],),
                ).fetchone()
                if current is None:
                    raise KeyError(session["id"])
                raise FormationRevisionConflictError(
                    session["id"], expected_revision, int(current["revision"])
                )
            if recommendation is not None:
                self._insert_formation_recommendation(connection, recommendation)
            self._insert_formation_event(connection, event)
        return dict(session)

    def list_formation_recommendations(
        self,
        session_id: str,
        *,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT * FROM group_formation_recommendation
                WHERE session_id=%s
                ORDER BY recommendation_revision DESC LIMIT %s
                """,
                (session_id, limit),
            ).fetchall()
        return [self._formation_recommendation_row(row) for row in rows]

    def get_formation_recommendation(
        self,
        session_id: str,
        recommendation_revision: int,
    ) -> dict[str, Any] | None:
        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT * FROM group_formation_recommendation
                WHERE session_id=%s AND recommendation_revision=%s
                """,
                (session_id, recommendation_revision),
            ).fetchone()
        return self._formation_recommendation_row(row) if row else None

    def list_formation_events(
        self,
        session_id: str,
        *,
        limit: int = 100,
        recent: bool = False,
    ) -> list[dict[str, Any]]:
        order = "DESC" if recent else "ASC"
        with self._connection() as connection:
            rows = connection.execute(
                f"""
                SELECT * FROM group_formation_event
                WHERE session_id=%s ORDER BY created_at {order} LIMIT %s
                """,
                (session_id, limit),
            ).fetchall()
        if recent:
            rows = list(reversed(rows))
        return [self._formation_event_row(row) for row in rows]

    def load_formation_event(
        self, session_id: str, source_message_id: str,
    ) -> dict[str, Any] | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM group_formation_event WHERE session_id=%s AND source_message_id=%s",
                (session_id, source_message_id),
            ).fetchone()
        return self._formation_event_row(row) if row else None

    def append_formation_dialogue_event(
        self, *, session_id: str, expected_revision: int, actor_id: str,
        source_message_id: str | None, payload: dict[str, Any],
    ) -> dict[str, Any]:
        """Persist a read-only reply atomically without advancing the session."""
        with self._connection() as connection:
            session = connection.execute(
                "SELECT requester_id, revision FROM group_formation_session WHERE id=%s FOR UPDATE",
                (session_id,),
            ).fetchone()
            if session is None:
                raise KeyError(session_id)
            if session["requester_id"] != actor_id:
                raise PermissionError("group_formation_requester_mismatch")
            if source_message_id:
                existing = connection.execute(
                    "SELECT event_type, payload_json FROM group_formation_event "
                    "WHERE session_id=%s AND source_message_id=%s",
                    (session_id, source_message_id),
                ).fetchone()
                if existing:
                    if existing["event_type"] != "dialogue_response":
                        raise ValueError("group_formation_source_message_already_used")
                    return _decode(existing["payload_json"], {})
            actual_revision = int(session["revision"])
            if actual_revision != expected_revision:
                raise FormationRevisionConflictError(session_id, expected_revision, actual_revision)
            self._insert_formation_event(connection, {
                "id": f"gfe_{uuid.uuid4().hex}",
                "session_id": session_id, "event_type": "dialogue_response",
                "actor_id": actor_id, "source_message_id": source_message_id,
                "session_revision": actual_revision, "payload": payload, "created_at": _now(),
            })
        return dict(payload)

    def formation_event_exists(
        self,
        session_id: str,
        source_message_id: str,
    ) -> bool:
        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT 1 FROM group_formation_event
                WHERE session_id=%s AND source_message_id=%s LIMIT 1
                """,
                (session_id, source_message_id),
            ).fetchone()
        return row is not None

    @staticmethod
    def _formation_session_values(session: dict[str, Any]) -> tuple[Any, ...]:
        return (
            session["id"], session["tenant_id"], session["platform"],
            session.get("origin_group_key"), session["requester_id"],
            _json(session.get("requester_permissions", [])),
            session.get("source_message_id"), session["status"],
            session["revision"], session["recommendation_revision"],
            session["raw_purpose"], _json(session["brief"]),
            _json(session["current_recommendation"]),
            session.get("selected_recommendation_id"),
            _json(session.get("selected_agent_ids", [])),
            _json(session["last_feedback_patch"])
            if session.get("last_feedback_patch") else None,
            session["expires_at"], session["created_at"], session["updated_at"],
        )

    @staticmethod
    def _insert_formation_recommendation(
        connection: Any,
        item: dict[str, Any],
    ) -> None:
        connection.execute(
            """
            INSERT INTO group_formation_recommendation (
                id, session_id, session_revision, recommendation_revision,
                response_json, created_at
            ) VALUES (%s, %s, %s, %s, %s, %s)
            """,
            (
                item["id"], item["session_id"], item["session_revision"],
                item["recommendation_revision"], _json(item["response"]),
                item["created_at"],
            ),
        )

    @staticmethod
    def _insert_formation_event(
        connection: Any,
        item: dict[str, Any],
    ) -> None:
        connection.execute(
            """
            INSERT INTO group_formation_event (
                id, session_id, event_type, actor_id, source_message_id,
                session_revision, payload_json, created_at
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                item["id"], item["session_id"], item["event_type"],
                item.get("actor_id"), item.get("source_message_id"),
                item["session_revision"], _json(item.get("payload", {})),
                item["created_at"],
            ),
        )

    @staticmethod
    def _formation_session_row(row: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": row["id"], "tenant_id": row["tenant_id"],
            "platform": row["platform"],
            "origin_group_key": row["origin_group_key"],
            "requester_id": row["requester_id"],
            "requester_permissions": _decode(row["requester_permissions_json"], []),
            "source_message_id": row["source_message_id"],
            "status": row["status"], "revision": int(row["revision"]),
            "recommendation_revision": int(row["recommendation_revision"]),
            "raw_purpose": row["raw_purpose"],
            "brief": _decode(row["brief_json"], {}),
            "current_recommendation": _decode(
                row["current_recommendation_json"], {}
            ),
            "selected_recommendation_id": row["selected_recommendation_id"],
            "selected_agent_ids": _decode(row["selected_agent_ids_json"], []),
            "last_feedback_patch": _decode(row["last_feedback_patch_json"], None),
            "expires_at": row["expires_at"], "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    @staticmethod
    def _formation_recommendation_row(row: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": row["id"], "session_id": row["session_id"],
            "session_revision": int(row["session_revision"]),
            "recommendation_revision": int(row["recommendation_revision"]),
            "response": _decode(row["response_json"], {}),
            "created_at": row["created_at"],
        }

    @staticmethod
    def _formation_event_row(row: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": row["id"], "session_id": row["session_id"],
            "event_type": row["event_type"], "actor_id": row["actor_id"],
            "source_message_id": row["source_message_id"],
            "session_revision": int(row["session_revision"]),
            "payload": _decode(row["payload_json"], {}),
            "created_at": row["created_at"],
        }

    def create_group_provisioning_plan(
        self,
        plan: dict[str, Any],
        event: dict[str, Any],
    ) -> dict[str, Any]:
        with self._connection() as connection:
            existing = connection.execute(
                """
                SELECT * FROM group_provisioning_plan
                WHERE session_id=%s AND idempotency_key=%s
                """,
                (plan["session_id"], plan["idempotency_key"]),
            ).fetchone()
            if existing:
                return self._group_provisioning_plan_row(existing)
            inserted = connection.execute(
                """
                INSERT INTO group_provisioning_plan (
                    id, session_id, tenant_id, platform, requester_id, status,
                    revision, selected_recommendation_id,
                    selected_agent_ids_json, display_name, idempotency_key,
                    source_message_id, approval_required, high_risk,
                    risk_reasons_json, required_approval_permission,
                    approved_by, approved_at, adapter_name, adapter_mode,
                    external_group_id, group_key, steps_json, attempts,
                    last_error, adapter_payload_json, created_at, updated_at,
                    completed_at
                ) VALUES (
                    %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s, %s, %s, %s, %s
                )
                ON CONFLICT (session_id, idempotency_key) DO NOTHING
                RETURNING id
                """,
                self._group_provisioning_plan_values(plan),
            ).fetchone()
            if inserted is None:
                existing = connection.execute(
                    """
                    SELECT * FROM group_provisioning_plan
                    WHERE session_id=%s AND idempotency_key=%s
                    """,
                    (plan["session_id"], plan["idempotency_key"]),
                ).fetchone()
                if existing:
                    return self._group_provisioning_plan_row(existing)
                raise RuntimeError("group_provisioning_create_conflict_without_row")
            self._insert_group_provisioning_event(connection, event)
        return dict(plan)

    def load_group_provisioning_plan(
        self,
        plan_id: str,
    ) -> dict[str, Any] | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM group_provisioning_plan WHERE id=%s",
                (plan_id,),
            ).fetchone()
        return self._group_provisioning_plan_row(row) if row else None

    def find_group_provisioning_plan(
        self,
        *,
        session_id: str,
        idempotency_key: str | None = None,
    ) -> dict[str, Any] | None:
        with self._connection() as connection:
            if idempotency_key is not None:
                row = connection.execute(
                    """
                    SELECT * FROM group_provisioning_plan
                    WHERE session_id=%s AND idempotency_key=%s
                    """,
                    (session_id, idempotency_key),
                ).fetchone()
            else:
                row = connection.execute(
                    """
                    SELECT * FROM group_provisioning_plan
                    WHERE session_id=%s ORDER BY created_at DESC LIMIT 1
                    """,
                    (session_id,),
                ).fetchone()
        return self._group_provisioning_plan_row(row) if row else None

    def update_group_provisioning_plan(
        self,
        *,
        plan: dict[str, Any],
        expected_revision: int,
        event: dict[str, Any],
        execution_lease: dict[str, Any] | None = None,
        enqueue_job: bool = False,
    ) -> dict[str, Any]:
        with self._connection() as connection:
            # Serialize duplicate message checks with the plan mutation. All
            # checkpoint/admission transactions lock plan before job, avoiding
            # an inverse lock order when admission follows its successful CAS.
            connection.execute(
                "SELECT id FROM group_provisioning_plan WHERE id=%s FOR UPDATE",
                (plan["id"],),
            ).fetchone()
            if execution_lease is not None:
                self._require_provisioning_lease(connection, plan["id"], execution_lease)
            source_message_id = event.get("source_message_id")
            if source_message_id:
                prior_event = connection.execute(
                    """
                    SELECT 1 FROM group_provisioning_event
                    WHERE plan_id=%s AND source_message_id=%s
                    """,
                    (plan["id"], source_message_id),
                ).fetchone()
                if prior_event:
                    current = connection.execute(
                        "SELECT * FROM group_provisioning_plan WHERE id=%s",
                        (plan["id"],),
                    ).fetchone()
                    if current:
                        return self._group_provisioning_plan_row(current)
            row = connection.execute(
                """
                UPDATE group_provisioning_plan SET
                    status=%s, revision=%s, approved_by=%s, approved_at=%s,
                    external_group_id=%s, group_key=%s, steps_json=%s,
                    attempts=%s, last_error=%s, adapter_payload_json=%s,
                    updated_at=%s, completed_at=%s
                WHERE id=%s AND revision=%s
                RETURNING id
                """,
                (
                    plan["status"], plan["revision"], plan.get("approved_by"),
                    plan.get("approved_at"), plan.get("external_group_id"),
                    plan.get("group_key"), _json(plan.get("steps", [])),
                    plan.get("attempts", 0), plan.get("last_error"),
                    _json(plan.get("adapter_payload", {})), plan["updated_at"],
                    plan.get("completed_at"), plan["id"], expected_revision,
                ),
            ).fetchone()
            if row is None:
                current = connection.execute(
                    "SELECT revision FROM group_provisioning_plan WHERE id=%s",
                    (plan["id"],),
                ).fetchone()
                if current is None:
                    raise KeyError(plan["id"])
                raise ProvisioningRevisionConflictError(
                    plan["id"], expected_revision, int(current["revision"])
                )
            # Keep duplicate requests entirely read-only for the durable queue.
            if enqueue_job:
                self._enqueue_provisioning_job(connection, plan["id"])
            self._insert_group_provisioning_event(connection, event)
        return dict(plan)

    def list_group_provisioning_events(
        self,
        plan_id: str,
        *,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT * FROM group_provisioning_event
                WHERE plan_id=%s ORDER BY created_at ASC LIMIT %s
                """,
                (plan_id, limit),
            ).fetchall()
        return [self._group_provisioning_event_row(row) for row in rows]

    def group_provisioning_event_exists(
        self,
        plan_id: str,
        source_message_id: str,
    ) -> bool:
        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT 1 FROM group_provisioning_event
                WHERE plan_id=%s AND source_message_id=%s LIMIT 1
                """,
                (plan_id, source_message_id),
            ).fetchone()
        return row is not None

    @staticmethod
    def _group_provisioning_plan_values(
        plan: dict[str, Any],
    ) -> tuple[Any, ...]:
        return (
            plan["id"], plan["session_id"], plan["tenant_id"],
            plan["platform"], plan["requester_id"], plan["status"],
            plan["revision"], plan["selected_recommendation_id"],
            _json(plan.get("selected_agent_ids", [])), plan["display_name"],
            plan["idempotency_key"], plan.get("source_message_id"),
            bool(plan.get("approval_required", True)),
            bool(plan.get("high_risk", False)),
            _json(plan.get("risk_reasons", [])),
            plan.get("required_approval_permission"), plan.get("approved_by"),
            plan.get("approved_at"), plan["adapter_name"],
            plan["adapter_mode"], plan.get("external_group_id"),
            plan.get("group_key"), _json(plan.get("steps", [])),
            plan.get("attempts", 0), plan.get("last_error"),
            _json(plan.get("adapter_payload", {})), plan["created_at"],
            plan["updated_at"], plan.get("completed_at"),
        )

    @staticmethod
    def _insert_group_provisioning_event(
        connection: Any,
        item: dict[str, Any],
    ) -> None:
        connection.execute(
            """
            INSERT INTO group_provisioning_event (
                id, plan_id, session_id, event_type, actor_id,
                source_message_id, plan_revision, payload_json, created_at
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                item["id"], item["plan_id"], item["session_id"],
                item["event_type"], item.get("actor_id"),
                item.get("source_message_id"), item["plan_revision"],
                _json(item.get("payload", {})), item["created_at"],
            ),
        )

    @staticmethod
    def _group_provisioning_plan_row(row: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": row["id"], "session_id": row["session_id"],
            "tenant_id": row["tenant_id"], "platform": row["platform"],
            "requester_id": row["requester_id"], "status": row["status"],
            "revision": int(row["revision"]),
            "selected_recommendation_id": row["selected_recommendation_id"],
            "selected_agent_ids": _decode(row["selected_agent_ids_json"], []),
            "display_name": row["display_name"],
            "idempotency_key": row["idempotency_key"],
            "source_message_id": row["source_message_id"],
            "approval_required": bool(row["approval_required"]),
            "high_risk": bool(row["high_risk"]),
            "risk_reasons": _decode(row["risk_reasons_json"], []),
            "required_approval_permission": row["required_approval_permission"],
            "approved_by": row["approved_by"],
            "approved_at": row["approved_at"],
            "adapter_name": row["adapter_name"],
            "adapter_mode": row["adapter_mode"],
            "external_group_id": row["external_group_id"],
            "group_key": row["group_key"],
            "steps": _decode(row["steps_json"], []),
            "attempts": int(row["attempts"]),
            "last_error": row["last_error"],
            "adapter_payload": _decode(row["adapter_payload_json"], {}),
            "created_at": row["created_at"], "updated_at": row["updated_at"],
            "completed_at": row["completed_at"],
        }

    @staticmethod
    def _group_provisioning_event_row(row: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": row["id"], "plan_id": row["plan_id"],
            "session_id": row["session_id"],
            "event_type": row["event_type"], "actor_id": row["actor_id"],
            "source_message_id": row["source_message_id"],
            "plan_revision": int(row["plan_revision"]),
            "payload": _decode(row["payload_json"], {}),
            "created_at": row["created_at"],
        }

    def list_outbox(
        self,
        *,
        channel: str | None = None,
        status: str | None = "pending",
        group_key: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        values: list[Any] = []
        if channel:
            clauses.append("channel=%s")
            values.append(channel)
        if status:
            clauses.append("status=%s")
            values.append(status)
        if group_key:
            clauses.append("group_key=%s")
            values.append(group_key)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        values.append(max(1, min(limit, 500)))
        with self._connection() as connection:
            rows = connection.execute(
                f"SELECT * FROM outbox {where} ORDER BY created_at ASC LIMIT %s",
                values,
            ).fetchall()
        return [self._outbox_row(row) for row in rows]

    def claim_outbox(
        self,
        *,
        channel: str,
        consumer: str,
        lease_seconds: int = 30,
        limit: int = 10,
        group_key: str | None = None,
        max_attempts: int = 5,
        event_types: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        normalized_channel = channel.strip()
        normalized_consumer = consumer.strip()
        if not normalized_channel or not normalized_consumer:
            raise ValueError("channel and consumer are required")
        now_dt = datetime.now(UTC)
        now = now_dt.isoformat()
        lease_until = (
            now_dt + timedelta(seconds=max(1, int(lease_seconds)))
        ).isoformat()
        attempt_limit = max(1, int(max_attempts))
        row_limit = max(1, min(int(limit), 100))
        normalized_event_types = [
            str(item).strip()
            for item in (event_types or [])
            if str(item).strip()
        ]
        with self._connection() as connection:
            connection.execute(
                """
                UPDATE outbox
                SET status=CASE WHEN attempts >= %s THEN 'failed' ELSE 'pending' END,
                    lease_owner=NULL, lease_until=NULL,
                    dead_lettered_at=CASE
                        WHEN attempts >= %s THEN COALESCE(dead_lettered_at, %s)
                        ELSE dead_lettered_at
                    END,
                    last_error=CASE
                        WHEN attempts >= %s
                            THEN COALESCE(last_error, 'delivery lease expired')
                        ELSE last_error
                    END,
                    next_attempt_at=CASE
                        WHEN attempts >= %s THEN next_attempt_at
                        ELSE %s
                    END,
                    updated_at=%s
                WHERE status='delivering' AND lease_until IS NOT NULL
                  AND lease_until < %s
                """,
                (
                    attempt_limit,
                    attempt_limit,
                    now,
                    attempt_limit,
                    attempt_limit,
                    now,
                    now,
                    now,
                ),
            )
            connection.execute(
                """
                UPDATE outbox
                SET status='failed',
                    dead_lettered_at=COALESCE(dead_lettered_at, %s),
                    last_error=COALESCE(
                        last_error,
                        'maximum delivery attempts reached'
                    ),
                    updated_at=%s
                WHERE status='pending' AND attempts >= %s
                """,
                (now, now, attempt_limit),
            )
            group_clause = "AND o.group_key=%s" if group_key else ""
            event_type_clause = ""
            earlier_event_type_clause = ""
            values: list[Any] = [
                normalized_channel,
                attempt_limit,
                now,
            ]
            if group_key:
                values.append(group_key)
            if normalized_event_types:
                placeholders = ",".join(
                    "%s" for _ in normalized_event_types
                )
                event_type_clause = (
                    f"AND o.event_type IN ({placeholders})"
                )
                earlier_event_type_clause = (
                    f"AND earlier.event_type IN ({placeholders})"
                )
                values.extend(normalized_event_types)
                values.extend(normalized_event_types)
            values.extend([
                row_limit,
                normalized_consumer,
                normalized_consumer,
                lease_until,
                now,
                now,
            ])
            rows = connection.execute(
                f"""
                WITH candidates AS (
                    SELECT o.id
                    FROM outbox o
                    WHERE o.channel=%s
                      AND o.status='pending'
                      AND o.attempts < %s
                      AND COALESCE(o.next_attempt_at, o.created_at) <= %s
                      {group_clause}
                      {event_type_clause}
                      AND NOT EXISTS (
                          SELECT 1
                          FROM outbox earlier
                          WHERE earlier.channel=o.channel
                            AND earlier.group_key=o.group_key
                            {earlier_event_type_clause}
                            AND earlier.status IN ('pending', 'delivering')
                            AND (
                                earlier.created_at < o.created_at
                                OR (
                                    earlier.created_at = o.created_at
                                    AND earlier.id < o.id
                                )
                            )
                      )
                    ORDER BY o.created_at ASC, o.id ASC
                    FOR UPDATE OF o SKIP LOCKED
                    LIMIT %s
                )
                UPDATE outbox o
                SET status='delivering', attempts=o.attempts+1,
                    consumer=%s, lease_owner=%s, lease_until=%s,
                    last_attempt_at=%s, updated_at=%s
                FROM candidates
                WHERE o.id=candidates.id
                RETURNING o.*
                """,
                values,
            ).fetchall()
        return sorted(
            (self._outbox_row(row) for row in rows),
            key=lambda item: (str(item["createdAt"]), str(item["id"])),
        )

    def renew_outbox_lease(
        self,
        item_id: str,
        *,
        consumer: str,
        lease_seconds: int = 30,
    ) -> dict[str, Any]:
        now_dt = datetime.now(UTC)
        now = now_dt.isoformat()
        lease_until = (
            now_dt + timedelta(seconds=max(1, int(lease_seconds)))
        ).isoformat()
        with self._connection() as connection:
            row = connection.execute(
                """
                UPDATE outbox
                SET lease_until=%s, updated_at=%s
                WHERE id=%s AND status='delivering' AND lease_owner=%s
                RETURNING *
                """,
                (lease_until, now, item_id, consumer),
            ).fetchone()
            if not row:
                row = connection.execute(
                    "SELECT * FROM outbox WHERE id=%s",
                    (item_id,),
                ).fetchone()
        if not row:
            raise KeyError(item_id)
        if row["status"] != "delivering" or row["lease_owner"] != consumer:
            raise OutboxLeaseConflictError(
                f"outbox item {item_id} is not leased by {consumer}"
            )
        return self._outbox_row(row)

    @staticmethod
    def _supersede_pending_outbox_commands(
        connection: Any,
        group_key: str,
        supersessions: dict[str, str],
        now: str,
    ) -> None:
        if not supersessions:
            return
        rows = connection.execute(
            """
            SELECT id, payload_json FROM outbox
            WHERE group_key=%s AND channel='task' AND status='pending'
            FOR UPDATE
            """,
            (group_key,),
        ).fetchall()
        for row in rows:
            payload = _decode(row["payload_json"], {})
            command = payload.get("command") if isinstance(payload, dict) else None
            command_id = (
                str(command.get("id") or "")
                if isinstance(command, dict)
                else ""
            )
            replacement_id = supersessions.get(command_id)
            if not replacement_id:
                continue
            payload["supersededByCommandId"] = replacement_id
            payload["supersededAt"] = now
            connection.execute(
                """
                UPDATE outbox
                SET status='superseded', payload_json=%s, updated_at=%s
                WHERE id=%s AND status='pending'
                """,
                (_json(payload), now, row["id"]),
            )

    def acknowledge(
        self,
        item_id: str,
        consumer: str,
        delivery_id: str | None = None,
    ) -> dict[str, Any]:
        now = _now()
        with self._connection() as connection:
            current = connection.execute(
                "SELECT * FROM outbox WHERE id=%s FOR UPDATE",
                (item_id,),
            ).fetchone()
            if not current:
                raise KeyError(item_id)
            if current["status"] == "delivered":
                return self._outbox_row(current)
            if (
                current["status"] == "delivering"
                and current["lease_owner"] != consumer
            ):
                raise OutboxLeaseConflictError(
                    f"outbox item {item_id} is leased by another consumer"
                )
            if current["status"] not in {"pending", "delivering"}:
                raise OutboxLeaseConflictError(
                    f"outbox item {item_id} cannot be acknowledged from "
                    f"status {current['status']}"
                )
            increment = 1 if current["status"] == "pending" else 0
            row = connection.execute(
                """
                UPDATE outbox
                SET status='delivered', consumer=%s, delivery_id=%s,
                    attempts=attempts+%s, lease_owner=NULL, lease_until=NULL,
                    next_attempt_at=NULL, last_error=NULL,
                    updated_at=%s, delivered_at=%s
                WHERE id=%s RETURNING *
                """,
                (consumer, delivery_id, increment, now, now, item_id),
            ).fetchone()
        return self._outbox_row(row)

    def fail(
        self,
        item_id: str,
        consumer: str,
        error: str,
        retryable: bool,
        *,
        retry_after_seconds: float = 1.0,
        max_attempts: int = 5,
    ) -> dict[str, Any]:
        now_dt = datetime.now(UTC)
        now = now_dt.isoformat()
        with self._connection() as connection:
            current = connection.execute(
                "SELECT * FROM outbox WHERE id=%s FOR UPDATE",
                (item_id,),
            ).fetchone()
            if not current:
                raise KeyError(item_id)
            if current["status"] in {"failed", "delivered", "superseded"}:
                return self._outbox_row(current)
            if (
                current["status"] == "delivering"
                and current["lease_owner"] != consumer
            ):
                raise OutboxLeaseConflictError(
                    f"outbox item {item_id} is leased by another consumer"
                )
            if current["status"] not in {"pending", "delivering"}:
                raise OutboxLeaseConflictError(
                    f"outbox item {item_id} cannot fail from status "
                    f"{current['status']}"
                )
            attempts = int(current["attempts"]) + (
                1 if current["status"] == "pending" else 0
            )
            should_retry = retryable and attempts < max(1, int(max_attempts))
            status = "pending" if should_retry else "failed"
            next_attempt_at = (
                now_dt
                + timedelta(seconds=max(0.0, float(retry_after_seconds)))
            ).isoformat() if should_retry else None
            row = connection.execute(
                """
                UPDATE outbox
                SET status=%s, consumer=%s, attempts=%s,
                    lease_owner=NULL, lease_until=NULL,
                    next_attempt_at=%s, last_error=%s,
                    dead_lettered_at=CASE
                        WHEN %s='failed' THEN COALESCE(dead_lettered_at, %s)
                        ELSE NULL
                    END,
                    updated_at=%s
                WHERE id=%s RETURNING *
                """,
                (
                    status,
                    consumer,
                    attempts,
                    next_attempt_at,
                    error[:2000],
                    status,
                    now,
                    now,
                    item_id,
                ),
            ).fetchone()
        return self._outbox_row(row)

    def replay_outbox(
        self,
        item_id: str,
        *,
        actor: str,
        reason: str | None = None,
        reset_attempts: bool = True,
    ) -> dict[str, Any]:
        now = _now()
        with self._connection() as connection:
            current = connection.execute(
                "SELECT * FROM outbox WHERE id=%s FOR UPDATE",
                (item_id,),
            ).fetchone()
            if not current:
                raise KeyError(item_id)
            if current["status"] != "failed":
                raise OutboxLeaseConflictError(
                    f"outbox item {item_id} is not dead-lettered"
                )
            attempts = 0 if reset_attempts else int(current["attempts"])
            row = connection.execute(
                """
                UPDATE outbox
                SET status='pending', attempts=%s, consumer=NULL,
                    lease_owner=NULL, lease_until=NULL, next_attempt_at=%s,
                    dead_lettered_at=NULL, last_replayed_at=%s,
                    last_replayed_by=%s, last_replay_reason=%s,
                    replay_count=COALESCE(replay_count, 0)+1,
                    updated_at=%s
                WHERE id=%s
                RETURNING *
                """,
                (
                    attempts,
                    now,
                    now,
                    actor,
                    (reason or "")[:2000] or None,
                    now,
                    item_id,
                ),
            ).fetchone()
        return self._outbox_row(row)

    def submit_im_event(
        self,
        *,
        group_key: str,
        payload: dict[str, Any],
        debounce_ms: int = 1000,
        batching_enabled: bool = False,
        batch_quiet_window_ms: int | None = None,
        batch_max_wait_ms: int = 3000,
    ) -> dict[str, Any]:
        event_id = str(payload.get("eventId") or payload.get("event_id") or "").strip()
        event_type = str(
            payload.get("eventType") or payload.get("event_type") or "message.created"
        )
        message_id = str(payload.get("messageId") or payload.get("message_id") or "").strip()
        message_version = int(
            payload.get("messageVersion") or payload.get("message_version") or 1
        )
        sequence = payload.get("sequence")
        sequence = int(sequence) if isinstance(sequence, int) else None
        if not event_id or not message_id:
            raise ValueError("eventId and messageId are required")
        if event_type not in {"message.created", "message.edited", "message.recalled"}:
            raise ValueError(f"unsupported_im_event_type:{event_type}")

        now = _now()
        delay = 0 if event_type == "message.recalled" else max(0, debounce_ms)
        available_at = (
            datetime.now(UTC) + timedelta(milliseconds=delay)
        ).isoformat()
        receipt_id = f"rcpt_{uuid.uuid4().hex}"
        job_id = f"job_{uuid.uuid4().hex}"
        priority = {
            "message.recalled": 0,
            "message.edited": 10,
            "message.created": 20,
        }[event_type]
        lifecycle_status = "recalled" if event_type == "message.recalled" else "active"
        with self._connection() as connection:
            # A projection row does not exist for the first event, so SELECT
            # FOR UPDATE alone cannot serialize concurrent connector retries.
            connection.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                (f"gmagent-message:{group_key}:{message_id}",),
            )
            duplicate = connection.execute(
                """
                SELECT e.*, j.id AS job_id, j.attempts, j.result_json,
                       j.last_error, j.lease_owner, j.available_at,
                       j.started_at, j.completed_at, j.lease_until,
                       j.batch_id, j.analysis_mode, j.batch_size,
                       j.batch_index, j.fallback_reason,
                       j.batch_failure_meta_json, j.cohort_id,
                       j.coalesce_deadline
                FROM message_event e JOIN processing_job j
                  ON j.receipt_id=e.receipt_id
                WHERE e.group_key=%s AND e.event_id=%s
                FOR UPDATE
                """,
                (group_key, event_id),
            ).fetchone()
            if duplicate:
                result = self._receipt_row(duplicate)
                result["duplicate"] = True
                return result
            logical_duplicate = connection.execute(
                """
                SELECT e.*, j.id AS job_id, j.attempts, j.result_json,
                       j.last_error, j.lease_owner, j.available_at,
                       j.started_at, j.completed_at, j.lease_until,
                       j.batch_id, j.analysis_mode, j.batch_size,
                       j.batch_index, j.fallback_reason,
                       j.batch_failure_meta_json, j.cohort_id,
                       j.coalesce_deadline
                FROM message_event e JOIN processing_job j
                  ON j.receipt_id=e.receipt_id
                WHERE e.group_key=%s AND e.event_type=%s
                  AND e.message_id=%s AND e.message_version=%s
                ORDER BY e.created_at ASC
                LIMIT 1
                FOR UPDATE
                """,
                (group_key, event_type, message_id, message_version),
            ).fetchone()
            if logical_duplicate:
                existing_payload = _decode(
                    logical_duplicate["payload_json"],
                    {},
                )
                if _logical_message_payload(
                    existing_payload
                ) != _logical_message_payload(payload):
                    raise ValueError(
                        "message_version_payload_conflict: "
                        f"message_id={message_id} version={message_version}"
                    )
                result = self._receipt_row(logical_duplicate)
                result["duplicate"] = True
                result["duplicateBy"] = "message_version"
                return result
            current = connection.execute(
                """
                SELECT * FROM message_projection
                WHERE group_key=%s AND message_id=%s FOR UPDATE
                """,
                (group_key, message_id),
            ).fetchone()
            if current and message_version < int(current["message_version"]):
                raise ValueError(
                    "stale_message_version:"
                    f" current={current['message_version']} actual={message_version}"
                )
            if (
                event_type == "message.edited"
                and current
                and message_version <= int(current["message_version"])
            ):
                raise ValueError(
                    "edit_message_version_not_newer:"
                    f" current={current['message_version']} actual={message_version}"
                )
            if event_type in {"message.edited", "message.recalled"}:
                superseded = connection.execute(
                    """
                    UPDATE processing_job
                    SET status='superseded', lease_owner=NULL, lease_until=NULL,
                        completed_at=%s, updated_at=%s
                    WHERE group_key=%s AND message_id=%s
                      AND status IN ('queued', 'processing')
                      AND message_version <= %s
                    RETURNING receipt_id
                    """,
                    (now, now, group_key, message_id, message_version),
                ).fetchall()
                superseded_receipts = [row["receipt_id"] for row in superseded]
                if superseded_receipts:
                    connection.execute(
                        """
                        UPDATE message_event SET status='superseded', updated_at=%s
                        WHERE receipt_id = ANY(%s)
                        """,
                        (now, superseded_receipts),
                    )
            connection.execute(
                """
                INSERT INTO message_projection (
                    group_key, message_id, message_version, lifecycle_status,
                    last_event_id, updated_at
                ) VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT(group_key, message_id) DO UPDATE SET
                    message_version=EXCLUDED.message_version,
                    lifecycle_status=EXCLUDED.lifecycle_status,
                    last_event_id=EXCLUDED.last_event_id,
                    updated_at=EXCLUDED.updated_at
                """,
                (
                    group_key,
                    message_id,
                    message_version,
                    lifecycle_status,
                    event_id,
                    now,
                ),
            )
            connection.execute(
                """
                INSERT INTO message_event (
                    receipt_id, event_id, group_key, event_type, message_id,
                    message_version, sequence, payload_json, status, created_at,
                    updated_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'queued', %s, %s)
                """,
                (
                    receipt_id,
                    event_id,
                    group_key,
                    event_type,
                    message_id,
                    message_version,
                    sequence,
                    _json(payload),
                    now,
                    now,
                ),
            )
            cohort_id: str | None = None
            coalesce_deadline: str | None = None
            if batching_enabled and event_type == "message.created":
                connection.execute(
                    "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                    (f"gmagent-cohort:{group_key}",),
                )
                quiet_ms = max(
                    0,
                    batch_quiet_window_ms
                    if batch_quiet_window_ms is not None
                    else debounce_ms,
                )
                open_cohort = connection.execute(
                    """
                    SELECT cohort_id, coalesce_deadline
                    FROM processing_job
                    WHERE group_key=%s AND status='queued'
                      AND event_type='message.created'
                      AND cohort_id IS NOT NULL
                      AND coalesce_deadline IS NOT NULL
                      AND coalesce_deadline >= %s
                    ORDER BY created_at DESC
                    LIMIT 1
                    FOR UPDATE
                    """,
                    (group_key, now),
                ).fetchone()
                if open_cohort:
                    cohort_id = str(open_cohort["cohort_id"])
                    coalesce_deadline = str(open_cohort["coalesce_deadline"])
                else:
                    cohort_id = f"cohort_{uuid.uuid4().hex}"
                    coalesce_deadline = (
                        datetime.fromisoformat(now)
                        + timedelta(milliseconds=max(quiet_ms, batch_max_wait_ms))
                    ).isoformat()
                quiet_deadline = datetime.fromisoformat(now) + timedelta(
                    milliseconds=quiet_ms
                )
                available_at = min(
                    quiet_deadline,
                    datetime.fromisoformat(coalesce_deadline),
                ).isoformat()

            connection.execute(
                """
                INSERT INTO processing_job (
                    id, receipt_id, group_key, event_id, event_type, message_id,
                    message_version, sequence, priority, status, attempts,
                    available_at, cohort_id, coalesce_deadline, created_at, updated_at
                ) VALUES (
                    %s, %s, %s, %s, %s, %s, %s, %s, %s, 'queued', 0,
                    %s, %s, %s, %s, %s
                )
                """,
                (
                    job_id,
                    receipt_id,
                    group_key,
                    event_id,
                    event_type,
                    message_id,
                    message_version,
                    sequence,
                    priority,
                    available_at,
                    cohort_id,
                    coalesce_deadline,
                    now,
                    now,
                ),
            )
            if cohort_id:
                connection.execute(
                    """
                    UPDATE processing_job
                    SET available_at=%s, updated_at=%s
                    WHERE cohort_id=%s AND status='queued'
                    """,
                    (available_at, now, cohort_id),
                )
        return self.get_processing_receipt(receipt_id)

    def claim_processing_job(
        self,
        *,
        worker_id: str,
        lease_seconds: int = 45,
    ) -> dict[str, Any] | None:
        now_dt = datetime.now(UTC)
        now = now_dt.isoformat()
        lease_until = (now_dt + timedelta(seconds=max(5, lease_seconds))).isoformat()
        with self._connection() as connection:
            connection.execute(
                """
                WITH expired AS (
                    UPDATE processing_job
                    SET status='queued', lease_owner=NULL, lease_until=NULL,
                        available_at=%s, updated_at=%s
                    WHERE status='processing' AND lease_until IS NOT NULL
                      AND lease_until < %s
                    RETURNING receipt_id
                )
                UPDATE message_event SET status='queued', updated_at=%s
                WHERE receipt_id IN (SELECT receipt_id FROM expired)
                """,
                (now, now, now, now),
            )
            row = connection.execute(
                """
                WITH candidate AS (
                    SELECT j.id
                    FROM processing_job j
                    WHERE j.status='queued' AND j.available_at <= %s
                      AND NOT EXISTS (
                          SELECT 1 FROM processing_job active
                          WHERE active.group_key=j.group_key
                            AND active.status='processing'
                      )
                      AND NOT EXISTS (
                          SELECT 1 FROM processing_job predecessor
                          WHERE predecessor.group_key=j.group_key
                            AND predecessor.status IN ('queued', 'processing')
                            AND predecessor.id <> j.id
                            AND (
                                (predecessor.sequence IS NOT NULL
                                 AND j.sequence IS NULL)
                                OR (predecessor.sequence IS NOT NULL
                                    AND j.sequence IS NOT NULL
                                    AND predecessor.sequence < j.sequence)
                                OR (((predecessor.sequence IS NULL
                                      AND j.sequence IS NULL)
                                     OR predecessor.sequence = j.sequence)
                                    AND (predecessor.created_at < j.created_at
                                         OR (predecessor.created_at = j.created_at
                                             AND predecessor.id < j.id)))
                            )
                      )
                      AND pg_try_advisory_xact_lock(hashtextextended(j.group_key, 0))
                    ORDER BY j.priority ASC,
                             CASE WHEN j.sequence IS NULL THEN 1 ELSE 0 END ASC,
                             j.sequence ASC,
                             j.created_at ASC
                    FOR UPDATE SKIP LOCKED
                    LIMIT 1
                )
                UPDATE processing_job j
                SET status='processing', attempts=j.attempts+1,
                    lease_owner=%s, lease_until=%s,
                    started_at=COALESCE(j.started_at, %s), updated_at=%s
                FROM candidate
                WHERE j.id=candidate.id
                RETURNING j.*
                """,
                (now, worker_id, lease_until, now, now),
            ).fetchone()
            if not row:
                return None
            connection.execute(
                """
                UPDATE message_event SET status='processing', updated_at=%s
                WHERE receipt_id=%s
                """,
                (now, row["receipt_id"]),
            )
            event = connection.execute(
                "SELECT payload_json FROM message_event WHERE receipt_id=%s",
                (row["receipt_id"],),
            ).fetchone()
        row["payload_json"] = event["payload_json"]
        return self._job_row(row)

    def claim_processing_batch(
        self,
        *,
        worker_id: str,
        lease_seconds: int = 45,
        max_messages: int = 8,
    ) -> list[dict[str, Any]]:
        first = self.claim_processing_job(
            worker_id=worker_id,
            lease_seconds=lease_seconds,
        )
        if not first:
            return []
        rows = [first]
        if (
            first["eventType"] == "message.created"
            and first.get("cohortId")
            and max_messages > 1
        ):
            now_dt = datetime.now(UTC)
            now = now_dt.isoformat()
            lease_until = (
                now_dt + timedelta(seconds=max(5, lease_seconds))
            ).isoformat()
            with self._connection() as connection:
                candidates = connection.execute(
                    """
                    SELECT j.*, e.payload_json
                    FROM processing_job j
                    JOIN message_event e ON e.receipt_id=j.receipt_id
                    WHERE j.status='queued' AND j.group_key=%s
                    ORDER BY CASE WHEN j.sequence IS NULL THEN 1 ELSE 0 END ASC,
                             j.sequence ASC, j.created_at ASC, j.id ASC
                    FOR UPDATE OF j SKIP LOCKED
                    LIMIT %s
                    """,
                    (
                        first["groupKey"],
                        max(0, min(int(max_messages), 12) - 1),
                    ),
                ).fetchall()
                previous_sequence = first.get("sequence")
                for row in candidates:
                    if (
                        row["event_type"] != "message.created"
                        or row["cohort_id"] != first["cohortId"]
                        or str(row["available_at"]) > now
                    ):
                        break
                    sequence = row["sequence"]
                    if (
                        previous_sequence is not None
                        and sequence is not None
                        and int(sequence) != int(previous_sequence) + 1
                    ):
                        break
                    claimed = connection.execute(
                        """
                        UPDATE processing_job
                        SET status='processing', attempts=attempts+1,
                            lease_owner=%s, lease_until=%s,
                            started_at=COALESCE(started_at, %s), updated_at=%s
                        WHERE id=%s AND status='queued'
                        RETURNING *
                        """,
                        (worker_id, lease_until, now, now, row["id"]),
                    ).fetchone()
                    if not claimed:
                        continue
                    connection.execute(
                        """
                        UPDATE message_event SET status='processing', updated_at=%s
                        WHERE receipt_id=%s
                        """,
                        (now, claimed["receipt_id"]),
                    )
                    claimed["payload_json"] = row["payload_json"]
                    rows.append(self._job_row(claimed))
                    previous_sequence = sequence
        batch_id = f"batch_{uuid.uuid4().hex}" if len(rows) > 1 else None
        job_ids = [str(row["id"]) for row in rows]
        with self._connection() as connection:
            for index, job_id in enumerate(job_ids):
                connection.execute(
                    """
                    UPDATE processing_job
                    SET batch_id=%s, analysis_mode=%s, batch_size=%s,
                        batch_index=%s, fallback_reason=NULL,
                        batch_failure_meta_json=NULL, updated_at=%s
                    WHERE id=%s AND status='processing' AND lease_owner=%s
                    """,
                    (
                        batch_id,
                        "micro_batch_pending" if batch_id else "strict_serial",
                        len(rows),
                        index,
                        _now(),
                        job_id,
                        worker_id,
                    ),
                )
        for index, row in enumerate(rows):
            row.update({
                "batchId": batch_id,
                "analysisMode": (
                    "micro_batch_pending" if batch_id else "strict_serial"
                ),
                "batchSize": len(rows),
                "batchIndex": index,
                "fallbackReason": None,
            })
        return rows

    def set_processing_batch_mode(
        self,
        job_ids: list[str],
        *,
        worker_id: str,
        analysis_mode: str,
        fallback_reason: str | None = None,
        failure_meta: dict[str, Any] | None = None,
    ) -> None:
        if not job_ids:
            return
        with self._connection() as connection:
            connection.execute(
                """
                UPDATE processing_job
                SET analysis_mode=%s, fallback_reason=%s,
                    batch_failure_meta_json=%s, updated_at=%s
                WHERE id = ANY(%s) AND status='processing' AND lease_owner=%s
                """,
                (
                    analysis_mode,
                    (fallback_reason or "")[:2000] or None,
                    _json(failure_meta) if failure_meta else None,
                    _now(),
                    job_ids,
                    worker_id,
                ),
            )

    def heartbeat_processing_job(
        self,
        job_id: str,
        *,
        worker_id: str,
        lease_seconds: int = 45,
    ) -> bool:
        now_dt = datetime.now(UTC)
        with self._connection() as connection:
            row = connection.execute(
                """
                UPDATE processing_job SET lease_until=%s, updated_at=%s
                WHERE id=%s AND status='processing' AND lease_owner=%s
                RETURNING id
                """,
                (
                    (now_dt + timedelta(seconds=max(5, lease_seconds))).isoformat(),
                    now_dt.isoformat(),
                    job_id,
                    worker_id,
                ),
            ).fetchone()
        return bool(row)

    def processing_job_is_current(
        self,
        job_id: str,
        *,
        worker_id: str | None = None,
    ) -> bool:
        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT j.status, j.event_type, j.message_version, j.lease_owner,
                       p.message_version AS current_version, p.lifecycle_status
                FROM processing_job j
                LEFT JOIN message_projection p
                  ON p.group_key=j.group_key AND p.message_id=j.message_id
                WHERE j.id=%s
                """,
                (job_id,),
            ).fetchone()
        if not row or row["status"] != "processing" or row["current_version"] is None:
            return False
        if worker_id is not None and row["lease_owner"] != worker_id:
            return False
        if int(row["message_version"]) != int(row["current_version"]):
            return False
        expected = "recalled" if row["event_type"] == "message.recalled" else "active"
        return row["lifecycle_status"] == expected

    def complete_processing_job(
        self,
        job_id: str,
        *,
        worker_id: str,
        result: dict[str, Any],
    ) -> dict[str, Any]:
        return self._finish_job(
            job_id,
            worker_id=worker_id,
            status="completed",
            result=result,
        )

    def supersede_processing_job(
        self,
        job_id: str,
        *,
        reason: str,
    ) -> dict[str, Any]:
        return self._finish_job(
            job_id,
            worker_id=None,
            status="superseded",
            error=reason,
        )

    def _finish_job(
        self,
        job_id: str,
        *,
        worker_id: str | None,
        status: str,
        result: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> dict[str, Any]:
        now = _now()
        with self._connection() as connection:
            clauses = ["id=%s"]
            values: list[Any] = [
                status,
                _json(result) if result is not None else None,
                error[:2000] if error else None,
                status,
                now,
                now,
                job_id,
            ]
            if worker_id is not None:
                clauses.extend(["status='processing'", "lease_owner=%s"])
                values.append(worker_id)
            row = connection.execute(
                f"""
                UPDATE processing_job
                SET status=%s, result_json=COALESCE(%s, result_json),
                    last_error=COALESCE(%s, last_error),
                    lease_owner=CASE WHEN %s='completed' THEN lease_owner ELSE NULL END,
                    lease_until=NULL, completed_at=%s, updated_at=%s
                WHERE {' AND '.join(clauses)}
                RETURNING receipt_id
                """,
                values,
            ).fetchone()
            if not row:
                existing = connection.execute(
                    "SELECT receipt_id FROM processing_job WHERE id=%s",
                    (job_id,),
                ).fetchone()
                if not existing:
                    raise KeyError(job_id)
                receipt_id = existing["receipt_id"]
            else:
                receipt_id = row["receipt_id"]
                connection.execute(
                    """
                    UPDATE message_event SET status=%s, updated_at=%s
                    WHERE receipt_id=%s
                    """,
                    (status, now, receipt_id),
                )
        return self.get_processing_receipt(str(receipt_id))

    def fail_processing_job(
        self,
        job_id: str,
        *,
        worker_id: str,
        error: str,
        max_attempts: int = 3,
        retry_delay_seconds: float = 1.0,
    ) -> dict[str, Any]:
        return self.fail_processing_batch(
            [job_id],
            worker_id=worker_id,
            error=error,
            max_attempts=max_attempts,
            retry_delay_seconds=retry_delay_seconds,
        )[0]

    def fail_processing_batch(
        self,
        job_ids: list[str],
        *,
        worker_id: str,
        error: str,
        max_attempts: int = 3,
        retry_delay_seconds: float = 1.0,
    ) -> list[dict[str, Any]]:
        if not job_ids:
            return []
        now_dt = datetime.now(UTC)
        now = now_dt.isoformat()
        unique_ids = list(dict.fromkeys(str(job_id) for job_id in job_ids))
        receipt_ids: dict[str, str] = {}
        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT * FROM processing_job
                WHERE id = ANY(%s) FOR UPDATE
                """,
                (unique_ids,),
            ).fetchall()
            by_id = {str(row["id"]): row for row in rows}
            missing = [job_id for job_id in unique_ids if job_id not in by_id]
            if missing:
                raise KeyError(missing[0])
            available_at = (
                now_dt + timedelta(seconds=max(0.05, retry_delay_seconds))
            ).isoformat()
            for job_id in unique_ids:
                row = by_id[job_id]
                receipt_id = str(row["receipt_id"])
                receipt_ids[job_id] = receipt_id
                if (
                    row["status"] != "processing"
                    or row["lease_owner"] != worker_id
                ):
                    continue
                retry = int(row["attempts"]) < max(1, max_attempts)
                status = "queued" if retry else "failed"
                connection.execute(
                    """
                    UPDATE processing_job
                    SET status=%s, available_at=%s, last_error=%s,
                        lease_owner=NULL, lease_until=NULL, completed_at=%s,
                        updated_at=%s
                    WHERE id=%s
                    """,
                    (
                        status,
                        available_at,
                        error[:2000],
                        None if retry else now,
                        now,
                        job_id,
                    ),
                )
                connection.execute(
                    """
                    UPDATE message_event SET status=%s, updated_at=%s
                    WHERE receipt_id=%s
                    """,
                    (status, now, receipt_id),
                )
        return [
            self.get_processing_receipt(receipt_ids[job_id])
            for job_id in unique_ids
        ]

    def get_processing_receipt(self, receipt_id: str) -> dict[str, Any]:
        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT e.*, j.id AS job_id, j.attempts, j.result_json,
                       j.last_error, j.lease_owner, j.available_at,
                       j.started_at, j.completed_at, j.lease_until,
                       j.batch_id, j.analysis_mode, j.batch_size,
                       j.batch_index, j.fallback_reason,
                       j.batch_failure_meta_json, j.cohort_id,
                       j.coalesce_deadline
                FROM message_event e JOIN processing_job j
                  ON j.receipt_id=e.receipt_id
                WHERE e.receipt_id=%s
                """,
                (receipt_id,),
            ).fetchone()
        if not row:
            raise KeyError(receipt_id)
        return self._receipt_row(row)

    def list_processing_receipts(
        self,
        group_key: str,
        *,
        statuses: tuple[str, ...] = ("queued", "processing"),
        scenario_type: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        normalized_statuses = tuple(
            item for item in statuses
            if item in {
                "queued", "processing", "completed", "failed",
                "superseded", "cancelled",
            }
        )
        if not normalized_statuses:
            return []
        fetch_limit = max(1, min(limit, 200)) * (4 if scenario_type else 1)
        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT e.*, j.id AS job_id, j.attempts, j.result_json,
                       j.last_error, j.lease_owner, j.available_at,
                       j.started_at, j.completed_at, j.lease_until,
                       j.batch_id, j.analysis_mode, j.batch_size,
                       j.batch_index, j.fallback_reason,
                       j.batch_failure_meta_json, j.cohort_id,
                       j.coalesce_deadline
                FROM message_event e JOIN processing_job j
                  ON j.receipt_id=e.receipt_id
                WHERE e.group_key=%s AND j.status = ANY(%s)
                ORDER BY e.created_at DESC
                LIMIT %s
                """,
                (group_key, list(normalized_statuses), fetch_limit),
            ).fetchall()
        selected: list[dict[str, Any]] = []
        for row in rows:
            if scenario_type:
                payload = _decode(row["payload_json"], {})
                dispatch = (
                    payload.get("metadata", {}).get("specialScenarioDispatch")
                    if isinstance(payload, dict)
                    else None
                )
                if not isinstance(dispatch, dict) or (
                    dispatch.get("scenarioType") != scenario_type
                ):
                    continue
            receipt = self._receipt_row(row)
            payload = _decode(row["payload_json"], {})
            if isinstance(payload, dict):
                receipt["request"] = {
                    "messageId": payload.get("messageId"),
                    "sender": payload.get("sender"),
                    "content": payload.get("content"),
                    "timestamp": payload.get("timestamp"),
                }
            selected.append(receipt)
            if len(selected) >= limit:
                break
        return selected

    def list_processing_batches(self, group_key: str) -> list[dict[str, Any]]:
        """Return one durable audit record per claimed multi-message batch."""
        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT batch_id, analysis_mode, batch_size, fallback_reason,
                       batch_failure_meta_json, MIN(created_at) AS created_at,
                       MAX(completed_at) AS completed_at,
                       STRING_AGG(message_id, ',' ORDER BY batch_index) AS message_ids
                FROM processing_job
                WHERE group_key=%s AND batch_id IS NOT NULL
                GROUP BY batch_id, analysis_mode, batch_size, fallback_reason,
                         batch_failure_meta_json
                ORDER BY MIN(created_at) ASC
                """,
                (group_key,),
            ).fetchall()
        return [
            {
                "batchId": row["batch_id"],
                "analysisMode": row["analysis_mode"],
                "batchSize": int(row["batch_size"] or 0),
                "fallbackReason": row["fallback_reason"],
                "failureMeta": _decode(row["batch_failure_meta_json"], None),
                "messageIds": [
                    value for value in str(row["message_ids"] or "").split(",") if value
                ],
                "createdAt": row["created_at"],
                "completedAt": row["completed_at"],
            }
            for row in rows
        ]

    def processing_overview(
        self,
        group_key: str | None = None,
    ) -> dict[str, Any]:
        where = "WHERE group_key=%s" if group_key else ""
        values = (group_key,) if group_key else ()
        with self._connection() as connection:
            rows = connection.execute(
                f"SELECT status, COUNT(*) AS count FROM processing_job {where} GROUP BY status",
                values,
            ).fetchall()
        counts = {
            "queued": 0,
            "processing": 0,
            "completed": 0,
            "failed": 0,
            "superseded": 0,
        }
        for row in rows:
            counts[str(row["status"])] = int(row["count"])
        return {
            "counts": counts,
            "pendingTotal": counts["queued"] + counts["processing"],
            "groupKey": group_key,
        }

    def overview(self, group_key: str | None = None) -> dict[str, Any]:
        where = "WHERE group_key=%s" if group_key else ""
        values = (group_key,) if group_key else ()
        with self._connection() as connection:
            rows = connection.execute(
                f"""
                SELECT channel, status, COUNT(*) AS count
                FROM outbox {where} GROUP BY channel, status
                """,
                values,
            ).fetchall()
        counts = {
            channel: {
                "pending": 0,
                "delivering": 0,
                "delivered": 0,
                "failed": 0,
            }
            for channel in ("im", "memory", "task")
        }
        for row in rows:
            counts.setdefault(row["channel"], {})[row["status"]] = int(row["count"])
        return {
            "persistence": {
                "backend": "postgresql",
                "enabled": True,
                "sharedAcrossReplicas": True,
            },
            "outbox": counts,
            "pendingTotal": sum(
                item.get("pending", 0) + item.get("delivering", 0)
                for item in counts.values()
            ),
            "processing": self.processing_overview(),
        }

    @staticmethod
    def _group_row(row: dict[str, Any], compact: bool = False) -> dict[str, Any]:
        result = {
            "group_key": row["group_key"],
            "tenant_id": row["tenant_id"],
            "platform": row["platform"],
            "group_id": row["group_id"],
            "display_name": row["display_name"],
            "group_members": _decode(row["group_members_json"], []),
            "metadata": _decode(row["metadata_json"], {}),
            "context": _decode(row["context_json"], {}),
            "model": row["model"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }
        snapshot = _decode(row["snapshot_json"], {})
        if compact:
            result["metrics"] = snapshot.get("metrics", {})
        else:
            result["snapshot"] = snapshot
        return result

    @staticmethod
    def _outbox_row(row: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": row["id"],
            "groupKey": row["group_key"],
            "channel": row["channel"],
            "eventType": row["event_type"],
            "payload": _decode(row["payload_json"], {}),
            "status": row["status"],
            "attempts": int(row["attempts"]),
            "consumer": row["consumer"],
            "deliveryId": row["delivery_id"],
            "lastError": row["last_error"],
            "leaseOwner": row["lease_owner"],
            "leaseUntil": row["lease_until"],
            "nextAttemptAt": row["next_attempt_at"],
            "lastAttemptAt": row["last_attempt_at"],
            "deadLetteredAt": row["dead_lettered_at"],
            "replayCount": int(row["replay_count"] or 0),
            "lastReplayedAt": row["last_replayed_at"],
            "lastReplayedBy": row["last_replayed_by"],
            "lastReplayReason": row["last_replay_reason"],
            "createdAt": row["created_at"],
            "updatedAt": row["updated_at"],
            "deliveredAt": row["delivered_at"],
        }

    @staticmethod
    def _job_row(row: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": row["id"],
            "receiptId": row["receipt_id"],
            "groupKey": row["group_key"],
            "eventId": row["event_id"],
            "eventType": row["event_type"],
            "messageId": row["message_id"],
            "messageVersion": int(row["message_version"]),
            "sequence": row["sequence"],
            "status": row["status"],
            "attempts": int(row["attempts"]),
            "leaseOwner": row["lease_owner"],
            "leaseUntil": row["lease_until"],
            "batchId": row.get("batch_id"),
            "analysisMode": row.get("analysis_mode"),
            "batchSize": row.get("batch_size"),
            "batchIndex": row.get("batch_index"),
            "fallbackReason": row.get("fallback_reason"),
            "batchFailureMeta": _decode(row.get("batch_failure_meta_json"), None),
            "cohortId": row.get("cohort_id"),
            "coalesceDeadline": row.get("coalesce_deadline"),
            "payload": _decode(row["payload_json"], {}),
            "createdAt": row["created_at"],
            "updatedAt": row["updated_at"],
        }

    @staticmethod
    def _receipt_row(row: dict[str, Any]) -> dict[str, Any]:
        return {
            "schemaVersion": "1.0",
            "receiptId": row["receipt_id"],
            "eventId": row["event_id"],
            "groupKey": row["group_key"],
            "messageId": row["message_id"],
            "messageVersion": int(row["message_version"]),
            "eventType": row["event_type"],
            "status": row["status"],
            "duplicate": False,
            "result": _decode(row["result_json"], None),
            "error": row["last_error"],
            "attempts": int(row["attempts"]),
            "jobId": row["job_id"],
            "workerId": row["lease_owner"],
            "availableAt": row["available_at"],
            "startedAt": row["started_at"],
            "completedAt": row["completed_at"],
            "leaseUntil": row["lease_until"],
            "batchId": row.get("batch_id"),
            "analysisMode": row.get("analysis_mode"),
            "batchSize": row.get("batch_size"),
            "batchIndex": row.get("batch_index"),
            "fallbackReason": row.get("fallback_reason"),
            "batchFailureMeta": _decode(row.get("batch_failure_meta_json"), None),
            "cohortId": row.get("cohort_id"),
            "coalesceDeadline": row.get("coalesce_deadline"),
            "acceptedAt": row["created_at"],
            "updatedAt": row["updated_at"],
        }


__all__ = ["PostgresIntegrationStore"]
