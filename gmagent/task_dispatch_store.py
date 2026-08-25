"""Durable state and leases for the task execution dispatcher."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Iterator

from .agent_task_revision import agent_task_revision

try:
    from psycopg_pool import ConnectionPool
    from psycopg.rows import dict_row
except ImportError:  # pragma: no cover - validated when PostgreSQL is selected
    ConnectionPool = None
    dict_row = None


ACTIVE_STATUSES = (
    "received",
    "plan_ready",
    "ready_to_submit",
    "queued",
    "running",
)
TERMINAL_STATUSES = (
    "blocked",
    "completed",
    "failed",
    "cancelled",
)


class DispatchLeaseConflictError(RuntimeError):
    pass


class TaskDispatchStore:
    """Backend-neutral durable dispatch state facade."""

    def __init__(
        self,
        *,
        database_url: str | None = None,
        sqlite_path: str | Path | None = None,
    ) -> None:
        configured_url = (
            database_url
            if database_url is not None
            else os.getenv("GM_AGENT_DATABASE_URL", "")
        ).strip()
        if configured_url:
            self._backend: Any = _PostgresBackend(configured_url)
        else:
            path = (
                sqlite_path
                or os.getenv("GM_AGENT_DB_PATH")
                or "data/gmagent.db"
            )
            self._backend = _SqliteBackend(path)

    def close(self) -> None:
        self._backend.close()

    def record_outbox(self, item: dict[str, Any]) -> dict[str, Any]:
        return self._backend.record_outbox(item)

    def claim(
        self,
        *,
        consumer: str,
        lease_seconds: int,
    ) -> dict[str, Any] | None:
        return self._backend.claim(
            consumer=consumer,
            lease_seconds=lease_seconds,
        )

    def renew(
        self,
        dispatch_id: str,
        *,
        consumer: str,
        lease_seconds: int,
    ) -> bool:
        return self._backend.renew(
            dispatch_id,
            consumer=consumer,
            lease_seconds=lease_seconds,
        )

    def update(
        self,
        dispatch_id: str,
        *,
        consumer: str,
        status: str,
        plan: dict[str, Any] | None = None,
        graph_sha256: str | None = None,
        idempotency_key: str | None = None,
        execution_id: str | None = None,
        execution_status: str | None = None,
        error: str | None = None,
        next_attempt_seconds: float | None = None,
        completed: bool = False,
    ) -> dict[str, Any]:
        return self._backend.update(
            dispatch_id,
            consumer=consumer,
            status=status,
            plan=plan,
            graph_sha256=graph_sha256,
            idempotency_key=idempotency_key,
            execution_id=execution_id,
            execution_status=execution_status,
            error=error,
            next_attempt_seconds=next_attempt_seconds,
            completed=completed,
        )

    def retry(
        self,
        dispatch_id: str,
        *,
        consumer: str,
        error: str,
        retry_after_seconds: float,
        max_attempts: int,
    ) -> dict[str, Any]:
        return self._backend.retry(
            dispatch_id,
            consumer=consumer,
            error=error,
            retry_after_seconds=retry_after_seconds,
            max_attempts=max_attempts,
        )

    def get(self, dispatch_id: str) -> dict[str, Any] | None:
        return self._backend.get(dispatch_id)

    def supersede_execution(
        self,
        execution_id: str,
        *,
        replacement_dispatch_id: str,
    ) -> dict[str, Any] | None:
        return self._backend.supersede_execution(
            execution_id,
            replacement_dispatch_id=replacement_dispatch_id,
        )

    def list(
        self,
        *,
        status: str | None = None,
        group_key: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        return self._backend.list(
            status=status,
            group_key=group_key,
            limit=limit,
        )


class _SqliteBackend:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=20)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 20000")
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def close(self) -> None:
        return

    def _initialize(self) -> None:
        with self._connection() as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.executescript(_SQLITE_SCHEMA)

    def record_outbox(self, item: dict[str, Any]) -> dict[str, Any]:
        fields = _dispatch_fields(item)
        now = _now()
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            source = connection.execute(
                "SELECT dispatch_id FROM task_dispatch_sources WHERE outbox_id=?",
                (fields["outbox_id"],),
            ).fetchone()
            if source:
                row = connection.execute(
                    "SELECT * FROM task_dispatches WHERE id=?",
                    (source["dispatch_id"],),
                ).fetchone()
                return _row(row)
            existing = connection.execute(
                "SELECT * FROM task_dispatches WHERE dispatch_key=?",
                (fields["dispatch_key"],),
            ).fetchone()
            if existing:
                status = _status_after_outbox(
                    str(existing["status"]),
                    fields["event_type"],
                    bool(existing["plan_json"]),
                )
                dispatch_id = str(existing["id"])
                connection.execute(
                    """
                    UPDATE task_dispatches
                    SET last_outbox_id=?, event_type=?, payload_json=?,
                        status=?, updated_at=?
                    WHERE id=?
                    """,
                    (
                        fields["outbox_id"],
                        fields["event_type"],
                        _json(fields["payload"]),
                        status,
                        now,
                        dispatch_id,
                    ),
                )
            else:
                dispatch_id = fields["dispatch_id"]
                connection.execute(
                    """
                    INSERT INTO task_dispatches (
                        id, dispatch_key, source_outbox_id, last_outbox_id,
                        group_key, agent_task_id, event_type, payload_json,
                        status, plan_json, graph_sha256, idempotency_key,
                        execution_id, execution_status, attempts, lease_owner,
                        lease_until, next_attempt_at, last_error, created_at,
                        updated_at, completed_at
                    ) VALUES (
                        ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, NULL,
                        NULL, NULL, 0, NULL, NULL, ?, NULL, ?, ?, NULL
                    )
                    """,
                    (
                        dispatch_id,
                        fields["dispatch_key"],
                        fields["outbox_id"],
                        fields["outbox_id"],
                        fields["group_key"],
                        fields["agent_task_id"],
                        fields["event_type"],
                        _json(fields["payload"]),
                        _initial_status(fields["event_type"]),
                        now,
                        now,
                        now,
                    ),
                )
            connection.execute(
                """
                INSERT INTO task_dispatch_sources (
                    outbox_id, dispatch_id, event_type, created_at
                ) VALUES (?, ?, ?, ?)
                """,
                (
                    fields["outbox_id"],
                    dispatch_id,
                    fields["event_type"],
                    now,
                ),
            )
            row = connection.execute(
                "SELECT * FROM task_dispatches WHERE id=?",
                (dispatch_id,),
            ).fetchone()
        return _row(row)

    def claim(
        self,
        *,
        consumer: str,
        lease_seconds: int,
    ) -> dict[str, Any] | None:
        now_dt = datetime.now(UTC)
        now = now_dt.isoformat()
        lease_until = (
            now_dt + timedelta(seconds=max(5, lease_seconds))
        ).isoformat()
        placeholders = ",".join("?" for _ in ACTIVE_STATUSES)
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                """
                UPDATE task_dispatches
                SET lease_owner=NULL, lease_until=NULL, updated_at=?
                WHERE lease_until IS NOT NULL AND lease_until < ?
                  AND status NOT IN ('blocked','completed','failed','cancelled')
                """,
                (now, now),
            )
            row = connection.execute(
                f"""
                SELECT * FROM task_dispatches
                WHERE status IN ({placeholders})
                  AND lease_owner IS NULL
                  AND COALESCE(next_attempt_at, created_at) <= ?
                ORDER BY created_at ASC, id ASC
                LIMIT 1
                """,
                (*ACTIVE_STATUSES, now),
            ).fetchone()
            if not row:
                return None
            connection.execute(
                """
                UPDATE task_dispatches
                SET lease_owner=?, lease_until=?, updated_at=?
                WHERE id=? AND lease_owner IS NULL
                """,
                (consumer, lease_until, now, row["id"]),
            )
            claimed = connection.execute(
                "SELECT * FROM task_dispatches WHERE id=?",
                (row["id"],),
            ).fetchone()
        return _row(claimed)

    def renew(
        self,
        dispatch_id: str,
        *,
        consumer: str,
        lease_seconds: int,
    ) -> bool:
        now_dt = datetime.now(UTC)
        with self._connection() as connection:
            cursor = connection.execute(
                """
                UPDATE task_dispatches
                SET lease_until=?, updated_at=?
                WHERE id=? AND lease_owner=?
                """,
                (
                    (
                        now_dt + timedelta(seconds=max(5, lease_seconds))
                    ).isoformat(),
                    now_dt.isoformat(),
                    dispatch_id,
                    consumer,
                ),
            )
        return cursor.rowcount == 1

    def update(self, dispatch_id: str, **kwargs: Any) -> dict[str, Any]:
        return self._update_record(dispatch_id, increment_attempt=False, **kwargs)

    def retry(
        self,
        dispatch_id: str,
        *,
        consumer: str,
        error: str,
        retry_after_seconds: float,
        max_attempts: int,
    ) -> dict[str, Any]:
        current = self.get(dispatch_id)
        if current is None:
            raise KeyError(dispatch_id)
        attempts = int(current["attempts"]) + 1
        return self._update_record(
            dispatch_id,
            consumer=consumer,
            status=(
                "failed"
                if attempts >= max(1, max_attempts)
                else str(current["status"])
            ),
            error=error,
            next_attempt_seconds=max(0, retry_after_seconds),
            completed=attempts >= max(1, max_attempts),
            increment_attempt=True,
        )

    def _update_record(
        self,
        dispatch_id: str,
        *,
        consumer: str,
        status: str,
        plan: dict[str, Any] | None = None,
        graph_sha256: str | None = None,
        idempotency_key: str | None = None,
        execution_id: str | None = None,
        execution_status: str | None = None,
        error: str | None = None,
        next_attempt_seconds: float | None = None,
        completed: bool = False,
        increment_attempt: bool = False,
    ) -> dict[str, Any]:
        now_dt = datetime.now(UTC)
        now = now_dt.isoformat()
        next_attempt_at = (
            (
                now_dt + timedelta(seconds=max(0, next_attempt_seconds))
            ).isoformat()
            if next_attempt_seconds is not None
            else now
        )
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM task_dispatches WHERE id=?",
                (dispatch_id,),
            ).fetchone()
            if not row:
                raise KeyError(dispatch_id)
            if str(row["lease_owner"] or "") != consumer:
                raise DispatchLeaseConflictError(dispatch_id)
            connection.execute(
                """
                UPDATE task_dispatches
                SET status=?,
                    plan_json=COALESCE(?, plan_json),
                    graph_sha256=COALESCE(?, graph_sha256),
                    idempotency_key=COALESCE(?, idempotency_key),
                    execution_id=COALESCE(?, execution_id),
                    execution_status=COALESCE(?, execution_status),
                    attempts=attempts + ?,
                    lease_owner=NULL,
                    lease_until=NULL,
                    next_attempt_at=?,
                    last_error=?,
                    updated_at=?,
                    completed_at=CASE
                        WHEN ? THEN COALESCE(completed_at, ?)
                        ELSE completed_at
                    END
                WHERE id=?
                """,
                (
                    status,
                    _json(plan) if plan is not None else None,
                    graph_sha256,
                    idempotency_key,
                    execution_id,
                    execution_status,
                    1 if increment_attempt else 0,
                    next_attempt_at,
                    error,
                    now,
                    1 if completed else 0,
                    now,
                    dispatch_id,
                ),
            )
            updated = connection.execute(
                "SELECT * FROM task_dispatches WHERE id=?",
                (dispatch_id,),
            ).fetchone()
        return _row(updated)

    def get(self, dispatch_id: str) -> dict[str, Any] | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM task_dispatches WHERE id=?",
                (dispatch_id,),
            ).fetchone()
        return _row(row) if row else None

    def supersede_execution(
        self,
        execution_id: str,
        *,
        replacement_dispatch_id: str,
    ) -> dict[str, Any] | None:
        now = _now()
        with self._connection() as connection:
            connection.execute(
                """
                UPDATE task_dispatches
                SET status='cancelled', execution_status='cancelled',
                    lease_owner=NULL, lease_until=NULL, next_attempt_at=NULL,
                    last_error=?, completed_at=?, updated_at=?
                WHERE execution_id=?
                  AND status NOT IN ('blocked','completed','failed','cancelled')
                """,
                (
                    f"superseded by {replacement_dispatch_id}",
                    now,
                    now,
                    execution_id,
                ),
            )
            row = connection.execute(
                "SELECT * FROM task_dispatches WHERE execution_id=?",
                (execution_id,),
            ).fetchone()
        return _row(row) if row else None

    def list(
        self,
        *,
        status: str | None = None,
        group_key: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        bounded_limit = max(1, min(limit, 500))
        with self._connection() as connection:
            if status and group_key:
                rows = connection.execute(
                    """
                    SELECT * FROM task_dispatches
                    WHERE status=? AND group_key=?
                    ORDER BY created_at DESC LIMIT ?
                    """,
                    (status, group_key, bounded_limit),
                ).fetchall()
            elif status:
                rows = connection.execute(
                    """
                    SELECT * FROM task_dispatches
                    WHERE status=? ORDER BY created_at DESC LIMIT ?
                    """,
                    (status, bounded_limit),
                ).fetchall()
            elif group_key:
                rows = connection.execute(
                    """
                    SELECT * FROM task_dispatches
                    WHERE group_key=? ORDER BY created_at DESC LIMIT ?
                    """,
                    (group_key, bounded_limit),
                ).fetchall()
            else:
                rows = connection.execute(
                    """
                    SELECT * FROM task_dispatches
                    ORDER BY created_at DESC LIMIT ?
                    """,
                    (bounded_limit,),
                ).fetchall()
        return [_row(row) for row in rows]


class _PostgresBackend:
    def __init__(self, database_url: str) -> None:
        if ConnectionPool is None:
            raise RuntimeError(
                "PostgreSQL task dispatch storage requires psycopg-pool"
            )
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
            timeout=float(
                os.getenv("GM_AGENT_DB_CONNECT_TIMEOUT_SECONDS", "10")
            )
        )
        with self._connection() as connection:
            for statement in _POSTGRES_SCHEMA:
                connection.execute(statement)

    @contextmanager
    def _connection(self) -> Iterator[Any]:
        with self._pool.connection() as connection:
            yield connection

    def close(self) -> None:
        self._pool.close()

    def record_outbox(self, item: dict[str, Any]) -> dict[str, Any]:
        fields = _dispatch_fields(item)
        now = _now()
        with self._connection() as connection:
            source = connection.execute(
                """
                SELECT dispatch_id FROM task_dispatch_sources
                WHERE outbox_id=%s
                """,
                (fields["outbox_id"],),
            ).fetchone()
            if source:
                row = connection.execute(
                    "SELECT * FROM task_dispatches WHERE id=%s",
                    (source["dispatch_id"],),
                ).fetchone()
                return _row(row)
            existing = connection.execute(
                """
                SELECT * FROM task_dispatches
                WHERE dispatch_key=%s FOR UPDATE
                """,
                (fields["dispatch_key"],),
            ).fetchone()
            if existing:
                dispatch_id = str(existing["id"])
                status = _status_after_outbox(
                    str(existing["status"]),
                    fields["event_type"],
                    bool(existing["plan_json"]),
                )
                row = connection.execute(
                    """
                    UPDATE task_dispatches
                    SET last_outbox_id=%s, event_type=%s, payload_json=%s,
                        status=%s, updated_at=%s
                    WHERE id=%s
                    RETURNING *
                    """,
                    (
                        fields["outbox_id"],
                        fields["event_type"],
                        _json(fields["payload"]),
                        status,
                        now,
                        dispatch_id,
                    ),
                ).fetchone()
            else:
                dispatch_id = fields["dispatch_id"]
                row = connection.execute(
                    """
                    INSERT INTO task_dispatches (
                        id, dispatch_key, source_outbox_id, last_outbox_id,
                        group_key, agent_task_id, event_type, payload_json,
                        status, plan_json, graph_sha256, idempotency_key,
                        execution_id, execution_status, attempts, lease_owner,
                        lease_until, next_attempt_at, last_error, created_at,
                        updated_at, completed_at
                    ) VALUES (
                        %s,%s,%s,%s,%s,%s,%s,%s,%s,NULL,NULL,NULL,
                        NULL,NULL,0,NULL,NULL,%s,NULL,%s,%s,NULL
                    )
                    ON CONFLICT(dispatch_key) DO UPDATE SET
                        last_outbox_id=EXCLUDED.last_outbox_id,
                        event_type=EXCLUDED.event_type,
                        payload_json=EXCLUDED.payload_json,
                        status=CASE
                            WHEN EXCLUDED.event_type =
                                'gm.agent-task.dispatch-requested'
                              AND task_dispatches.plan_json IS NOT NULL
                              AND task_dispatches.status NOT IN (
                                  'blocked','completed','failed','cancelled'
                              )
                            THEN 'ready_to_submit'
                            ELSE task_dispatches.status
                        END,
                        updated_at=EXCLUDED.updated_at
                    RETURNING *
                    """,
                    (
                        dispatch_id,
                        fields["dispatch_key"],
                        fields["outbox_id"],
                        fields["outbox_id"],
                        fields["group_key"],
                        fields["agent_task_id"],
                        fields["event_type"],
                        _json(fields["payload"]),
                        _initial_status(fields["event_type"]),
                        now,
                        now,
                        now,
                    ),
                ).fetchone()
                dispatch_id = str(row["id"])
            connection.execute(
                """
                INSERT INTO task_dispatch_sources (
                    outbox_id, dispatch_id, event_type, created_at
                ) VALUES (%s,%s,%s,%s)
                ON CONFLICT(outbox_id) DO NOTHING
                """,
                (
                    fields["outbox_id"],
                    dispatch_id,
                    fields["event_type"],
                    now,
                ),
            )
        return _row(row)

    def claim(
        self,
        *,
        consumer: str,
        lease_seconds: int,
    ) -> dict[str, Any] | None:
        now_dt = datetime.now(UTC)
        now = now_dt.isoformat()
        lease_until = (
            now_dt + timedelta(seconds=max(5, lease_seconds))
        ).isoformat()
        with self._connection() as connection:
            connection.execute(
                """
                UPDATE task_dispatches
                SET lease_owner=NULL, lease_until=NULL, updated_at=%s
                WHERE lease_until IS NOT NULL AND lease_until < %s
                  AND status NOT IN ('blocked','completed','failed','cancelled')
                """,
                (now, now),
            )
            row = connection.execute(
                """
                WITH candidate AS (
                    SELECT id FROM task_dispatches
                    WHERE status = ANY(%s)
                      AND lease_owner IS NULL
                      AND COALESCE(next_attempt_at, created_at) <= %s
                    ORDER BY created_at ASC, id ASC
                    FOR UPDATE SKIP LOCKED
                    LIMIT 1
                )
                UPDATE task_dispatches d
                SET lease_owner=%s, lease_until=%s, updated_at=%s
                FROM candidate
                WHERE d.id=candidate.id
                RETURNING d.*
                """,
                (list(ACTIVE_STATUSES), now, consumer, lease_until, now),
            ).fetchone()
        return _row(row) if row else None

    def renew(
        self,
        dispatch_id: str,
        *,
        consumer: str,
        lease_seconds: int,
    ) -> bool:
        now_dt = datetime.now(UTC)
        with self._connection() as connection:
            row = connection.execute(
                """
                UPDATE task_dispatches
                SET lease_until=%s, updated_at=%s
                WHERE id=%s AND lease_owner=%s
                RETURNING id
                """,
                (
                    (
                        now_dt + timedelta(seconds=max(5, lease_seconds))
                    ).isoformat(),
                    now_dt.isoformat(),
                    dispatch_id,
                    consumer,
                ),
            ).fetchone()
        return row is not None

    def update(self, dispatch_id: str, **kwargs: Any) -> dict[str, Any]:
        return self._update_record(dispatch_id, increment_attempt=False, **kwargs)

    def retry(
        self,
        dispatch_id: str,
        *,
        consumer: str,
        error: str,
        retry_after_seconds: float,
        max_attempts: int,
    ) -> dict[str, Any]:
        current = self.get(dispatch_id)
        if current is None:
            raise KeyError(dispatch_id)
        attempts = int(current["attempts"]) + 1
        return self._update_record(
            dispatch_id,
            consumer=consumer,
            status=(
                "failed"
                if attempts >= max(1, max_attempts)
                else str(current["status"])
            ),
            error=error,
            next_attempt_seconds=max(0, retry_after_seconds),
            completed=attempts >= max(1, max_attempts),
            increment_attempt=True,
        )

    def _update_record(
        self,
        dispatch_id: str,
        *,
        consumer: str,
        status: str,
        plan: dict[str, Any] | None = None,
        graph_sha256: str | None = None,
        idempotency_key: str | None = None,
        execution_id: str | None = None,
        execution_status: str | None = None,
        error: str | None = None,
        next_attempt_seconds: float | None = None,
        completed: bool = False,
        increment_attempt: bool = False,
    ) -> dict[str, Any]:
        now_dt = datetime.now(UTC)
        now = now_dt.isoformat()
        next_attempt_at = (
            (
                now_dt + timedelta(seconds=max(0, next_attempt_seconds))
            ).isoformat()
            if next_attempt_seconds is not None
            else now
        )
        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT * FROM task_dispatches
                WHERE id=%s FOR UPDATE
                """,
                (dispatch_id,),
            ).fetchone()
            if not row:
                raise KeyError(dispatch_id)
            if str(row["lease_owner"] or "") != consumer:
                raise DispatchLeaseConflictError(dispatch_id)
            updated = connection.execute(
                """
                UPDATE task_dispatches
                SET status=%s,
                    plan_json=COALESCE(%s, plan_json),
                    graph_sha256=COALESCE(%s, graph_sha256),
                    idempotency_key=COALESCE(%s, idempotency_key),
                    execution_id=COALESCE(%s, execution_id),
                    execution_status=COALESCE(%s, execution_status),
                    attempts=attempts + %s,
                    lease_owner=NULL,
                    lease_until=NULL,
                    next_attempt_at=%s,
                    last_error=%s,
                    updated_at=%s,
                    completed_at=CASE
                        WHEN %s THEN COALESCE(completed_at, %s)
                        ELSE completed_at
                    END
                WHERE id=%s
                RETURNING *
                """,
                (
                    status,
                    _json(plan) if plan is not None else None,
                    graph_sha256,
                    idempotency_key,
                    execution_id,
                    execution_status,
                    1 if increment_attempt else 0,
                    next_attempt_at,
                    error,
                    now,
                    completed,
                    now,
                    dispatch_id,
                ),
            ).fetchone()
        return _row(updated)

    def get(self, dispatch_id: str) -> dict[str, Any] | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM task_dispatches WHERE id=%s",
                (dispatch_id,),
            ).fetchone()
        return _row(row) if row else None

    def supersede_execution(
        self,
        execution_id: str,
        *,
        replacement_dispatch_id: str,
    ) -> dict[str, Any] | None:
        now = _now()
        with self._connection() as connection:
            row = connection.execute(
                """
                UPDATE task_dispatches
                SET status='cancelled', execution_status='cancelled',
                    lease_owner=NULL, lease_until=NULL, next_attempt_at=NULL,
                    last_error=%s, completed_at=%s, updated_at=%s
                WHERE execution_id=%s
                  AND status NOT IN ('blocked','completed','failed','cancelled')
                RETURNING *
                """,
                (
                    f"superseded by {replacement_dispatch_id}",
                    now,
                    now,
                    execution_id,
                ),
            ).fetchone()
            if row is None:
                row = connection.execute(
                    "SELECT * FROM task_dispatches WHERE execution_id=%s",
                    (execution_id,),
                ).fetchone()
        return _row(row) if row else None

    def list(
        self,
        *,
        status: str | None = None,
        group_key: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        bounded_limit = max(1, min(limit, 500))
        with self._connection() as connection:
            if status and group_key:
                rows = connection.execute(
                    """
                    SELECT * FROM task_dispatches
                    WHERE status=%s AND group_key=%s
                    ORDER BY created_at DESC LIMIT %s
                    """,
                    (status, group_key, bounded_limit),
                ).fetchall()
            elif status:
                rows = connection.execute(
                    """
                    SELECT * FROM task_dispatches
                    WHERE status=%s ORDER BY created_at DESC LIMIT %s
                    """,
                    (status, bounded_limit),
                ).fetchall()
            elif group_key:
                rows = connection.execute(
                    """
                    SELECT * FROM task_dispatches
                    WHERE group_key=%s ORDER BY created_at DESC LIMIT %s
                    """,
                    (group_key, bounded_limit),
                ).fetchall()
            else:
                rows = connection.execute(
                    """
                    SELECT * FROM task_dispatches
                    ORDER BY created_at DESC LIMIT %s
                    """,
                    (bounded_limit,),
                ).fetchall()
        return [_row(row) for row in rows]


def _dispatch_fields(item: dict[str, Any]) -> dict[str, Any]:
    payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
    agent_task = (
        payload.get("agentTask")
        if isinstance(payload.get("agentTask"), dict)
        else {}
    )
    command = (
        payload.get("command")
        if isinstance(payload.get("command"), dict)
        else {}
    )
    scenario_run = (
        payload.get("scenarioRun")
        if isinstance(payload.get("scenarioRun"), dict)
        else {}
    )
    scenario_plan = (
        payload.get("scenarioPlan")
        if isinstance(payload.get("scenarioPlan"), dict)
        else {}
    )
    group = payload.get("group") if isinstance(payload.get("group"), dict) else {}
    group_key = str(
        item.get("groupKey")
        or item.get("group_key")
        or group.get("groupKey")
        or ""
    ).strip()
    goal_id = str(payload.get("goalId") or command.get("goal_id") or "").strip()
    command_id = str(command.get("id") or "").strip()
    agent_task_id = str(agent_task.get("id") or "").strip()
    if not agent_task_id and goal_id and command_id:
        # Reuse the durable dispatch store for single-Agent goal commands.  The
        # column name is historical; this stable synthetic ID keeps goal and
        # Agent-task dispatches idempotent without a schema migration.
        agent_task_id = f"goal_{goal_id}_{command_id}"
    scenario_run_id = str(scenario_run.get("id") or "").strip()
    if not agent_task_id and scenario_run_id:
        agent_task_id = f"scenario_{scenario_run_id}"
    outbox_id = str(item.get("id") or "").strip()
    event_type = str(
        item.get("eventType") or item.get("event_type") or ""
    ).strip()
    if not group_key or not agent_task_id or not outbox_id or not event_type:
        raise ValueError(
            "task outbox requires id, groupKey, eventType, and a dispatch subject"
        )
    if scenario_run_id:
        plan_digest = str(
            scenario_plan.get("graphSha256")
            or scenario_plan.get("graph_sha256")
            or ""
        )
        source_revision = (
            f"scenario-r{int(scenario_run.get('revision') or 1)}"
            f"-g{plan_digest[:16]}"
        )
    elif command and goal_id:
        source_revision = _goal_command_revision(command)
    else:
        source_revision = agent_task_revision(agent_task)
    dispatch_key = f"{group_key}:{agent_task_id}:{source_revision}"
    digest = hashlib.sha256(dispatch_key.encode("utf-8")).hexdigest()[:24]
    return {
        "dispatch_id": f"dispatch_{digest}",
        "dispatch_key": dispatch_key,
        "outbox_id": outbox_id,
        "group_key": group_key,
        "agent_task_id": agent_task_id,
        "source_revision": source_revision,
        "event_type": event_type,
        "payload": payload,
    }


def _goal_command_revision(command: dict[str, Any]) -> str:
    return (
        f"goal-r{int(command.get('based_on_revision') or 0)}"
        f"-g{int(command.get('execution_generation') or 0)}"
    )


def _initial_status(event_type: str) -> str:
    return "received"


def _status_after_outbox(
    current_status: str,
    event_type: str,
    has_plan: bool,
) -> str:
    if current_status in TERMINAL_STATUSES:
        return current_status
    if (
        event_type == "gm.agent-task.dispatch-requested"
        and has_plan
    ):
        return "ready_to_submit"
    return current_status


def _row(row: Any) -> dict[str, Any]:
    payload = _decode(row["payload_json"], {})
    agent_task = (
        payload.get("agentTask")
        if isinstance(payload.get("agentTask"), dict)
        else {}
    )
    dispatch_key = str(row["dispatch_key"])
    frozen_revision = (
        dispatch_key.rsplit(":", 1)[-1]
        if ":" in dispatch_key
        else agent_task_revision(agent_task)
    )
    return {
        "id": str(row["id"]),
        "dispatch_key": dispatch_key,
        "source_outbox_id": str(row["source_outbox_id"]),
        "last_outbox_id": str(row["last_outbox_id"]),
        "group_key": str(row["group_key"]),
        "agent_task_id": str(row["agent_task_id"]),
        "event_type": str(row["event_type"]),
        "payload": payload,
        # A dispatch is a snapshot.  Never recompute its revision from a newer
        # payload or a future revision algorithm; doing so would make an old
        # plan look current after a service upgrade.
        "source_revision": frozen_revision,
        "status": str(row["status"]),
        "plan": _decode(row["plan_json"], None),
        "graph_sha256": row["graph_sha256"],
        "idempotency_key": row["idempotency_key"],
        "execution_id": row["execution_id"],
        "execution_status": row["execution_status"],
        "attempts": int(row["attempts"] or 0),
        "lease_owner": row["lease_owner"],
        "lease_until": row["lease_until"],
        "next_attempt_at": row["next_attempt_at"],
        "last_error": row["last_error"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "completed_at": row["completed_at"],
    }


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _decode(value: str | None, default: Any) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return default


def _now() -> str:
    return datetime.now(UTC).isoformat()


_SQLITE_SCHEMA = """
CREATE TABLE IF NOT EXISTS task_dispatches (
    id TEXT PRIMARY KEY,
    dispatch_key TEXT NOT NULL UNIQUE,
    source_outbox_id TEXT NOT NULL,
    last_outbox_id TEXT NOT NULL,
    group_key TEXT NOT NULL,
    agent_task_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    status TEXT NOT NULL,
    plan_json TEXT,
    graph_sha256 TEXT,
    idempotency_key TEXT,
    execution_id TEXT,
    execution_status TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    lease_owner TEXT,
    lease_until TEXT,
    next_attempt_at TEXT,
    last_error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    completed_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_task_dispatch_execution
    ON task_dispatches(execution_id) WHERE execution_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS idx_task_dispatch_idempotency
    ON task_dispatches(idempotency_key) WHERE idempotency_key IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_task_dispatch_claim
    ON task_dispatches(status, next_attempt_at, created_at);
CREATE TABLE IF NOT EXISTS task_dispatch_sources (
    outbox_id TEXT PRIMARY KEY,
    dispatch_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY(dispatch_id) REFERENCES task_dispatches(id)
);
"""


_POSTGRES_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS task_dispatches (
        id TEXT PRIMARY KEY,
        dispatch_key TEXT NOT NULL UNIQUE,
        source_outbox_id TEXT NOT NULL,
        last_outbox_id TEXT NOT NULL,
        group_key TEXT NOT NULL,
        agent_task_id TEXT NOT NULL,
        event_type TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        status TEXT NOT NULL,
        plan_json TEXT,
        graph_sha256 TEXT,
        idempotency_key TEXT,
        execution_id TEXT,
        execution_status TEXT,
        attempts INTEGER NOT NULL DEFAULT 0,
        lease_owner TEXT,
        lease_until TEXT,
        next_attempt_at TEXT,
        last_error TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        completed_at TEXT
    )
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS idx_task_dispatch_execution
    ON task_dispatches(execution_id) WHERE execution_id IS NOT NULL
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS idx_task_dispatch_idempotency
    ON task_dispatches(idempotency_key) WHERE idempotency_key IS NOT NULL
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_task_dispatch_claim
    ON task_dispatches(status, next_attempt_at, created_at)
    """,
    """
    CREATE TABLE IF NOT EXISTS task_dispatch_sources (
        outbox_id TEXT PRIMARY KEY,
        dispatch_id TEXT NOT NULL REFERENCES task_dispatches(id),
        event_type TEXT NOT NULL,
        created_at TEXT NOT NULL
    )
    """,
)


__all__ = [
    "DispatchLeaseConflictError",
    "TaskDispatchStore",
]
