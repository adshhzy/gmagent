from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _decode(value: str | None, default: Any) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return default


class IntegrationStore:
    """SQLite persistence for group state, event idempotency, and integration outbox."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._write_lock = threading.RLock()
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=20)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 20000")
        return connection

    @contextmanager
    def _connection(self):
        connection = self._connect()
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def _initialize(self) -> None:
        with self._connection() as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.executescript(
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
                );
                CREATE INDEX IF NOT EXISTS idx_group_state_identity
                    ON group_state(tenant_id, platform, group_id);

                CREATE TABLE IF NOT EXISTS idempotency (
                    idempotency_key TEXT PRIMARY KEY,
                    group_key TEXT NOT NULL,
                    message_id TEXT,
                    response_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_idempotency_group
                    ON idempotency(group_key, created_at);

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
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    delivered_at TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_outbox_delivery
                    ON outbox(status, channel, created_at);
                CREATE INDEX IF NOT EXISTS idx_outbox_group
                    ON outbox(group_key, created_at);
                """
            )

    def save_group(self, record: dict[str, Any]) -> None:
        now = _now()
        with self._write_lock, self._connection() as connection:
            connection.execute(
                """
                INSERT INTO group_state (
                    group_key, tenant_id, platform, group_id, display_name,
                    group_members_json, metadata_json, context_json, snapshot_json,
                    model, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(group_key) DO UPDATE SET
                    tenant_id=excluded.tenant_id,
                    platform=excluded.platform,
                    group_id=excluded.group_id,
                    display_name=excluded.display_name,
                    group_members_json=excluded.group_members_json,
                    metadata_json=excluded.metadata_json,
                    context_json=excluded.context_json,
                    snapshot_json=excluded.snapshot_json,
                    model=excluded.model,
                    updated_at=excluded.updated_at
                """,
                (
                    record["group_key"],
                    record["tenant_id"],
                    record["platform"],
                    record["group_id"],
                    record.get("display_name"),
                    _json(record.get("group_members", [])),
                    _json(record.get("metadata", {})),
                    _json(record.get("context", {})),
                    _json(record.get("snapshot", {})),
                    record.get("model"),
                    record.get("created_at") or now,
                    now,
                ),
            )

    def commit_processing_result(
        self,
        *,
        group_record: dict[str, Any],
        idempotency_key: str,
        message_id: str | None,
        response_factory: Any,
        outbox_items: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Atomically persist state, outbox rows, and the replayable API response."""
        now = _now()
        outbox_ids = [f"out_{uuid.uuid4().hex}" for _ in outbox_items]
        response = response_factory(outbox_ids)
        with self._write_lock, self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                """
                INSERT INTO group_state (
                    group_key, tenant_id, platform, group_id, display_name,
                    group_members_json, metadata_json, context_json, snapshot_json,
                    model, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(group_key) DO UPDATE SET
                    tenant_id=excluded.tenant_id,
                    platform=excluded.platform,
                    group_id=excluded.group_id,
                    display_name=excluded.display_name,
                    group_members_json=excluded.group_members_json,
                    metadata_json=excluded.metadata_json,
                    context_json=excluded.context_json,
                    snapshot_json=excluded.snapshot_json,
                    model=excluded.model,
                    updated_at=excluded.updated_at
                """,
                (
                    group_record["group_key"],
                    group_record["tenant_id"],
                    group_record["platform"],
                    group_record["group_id"],
                    group_record.get("display_name"),
                    _json(group_record.get("group_members", [])),
                    _json(group_record.get("metadata", {})),
                    _json(group_record.get("context", {})),
                    _json(group_record.get("snapshot", {})),
                    group_record.get("model"),
                    group_record.get("created_at") or now,
                    now,
                ),
            )
            for item_id, item in zip(outbox_ids, outbox_items, strict=True):
                connection.execute(
                    """
                    INSERT INTO outbox
                        (id, group_key, channel, event_type, payload_json, status,
                         attempts, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, 'pending', 0, ?, ?)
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
                INSERT INTO idempotency
                    (idempotency_key, group_key, message_id, response_json, created_at)
                VALUES (?, ?, ?, ?, ?)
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

    def load_group(self, group_key: str) -> dict[str, Any] | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM group_state WHERE group_key = ?",
                (group_key,),
            ).fetchone()
        return self._group_row(row) if row else None

    def find_group(self, tenant_id: str, platform: str, group_id: str) -> dict[str, Any] | None:
        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT * FROM group_state
                WHERE tenant_id = ? AND platform = ? AND group_id = ?
                LIMIT 1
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
        with self._write_lock, self._connection() as connection:
            connection.execute("DELETE FROM group_state WHERE group_key = ?", (group_key,))
            connection.execute("DELETE FROM idempotency WHERE group_key = ?", (group_key,))
            connection.execute("DELETE FROM outbox WHERE group_key = ?", (group_key,))

    def get_idempotent_response(self, key: str) -> dict[str, Any] | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT response_json FROM idempotency WHERE idempotency_key = ?",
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
        with self._write_lock, self._connection() as connection:
            connection.execute(
                """
                INSERT OR IGNORE INTO idempotency
                    (idempotency_key, group_key, message_id, response_json, created_at)
                VALUES (?, ?, ?, ?, ?)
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
        with self._write_lock, self._connection() as connection:
            connection.execute(
                """
                INSERT INTO outbox
                    (id, group_key, channel, event_type, payload_json, status,
                     attempts, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, 'pending', 0, ?, ?)
                """,
                (item_id, group_key, channel, event_type, _json(payload), now, now),
            )
        return item_id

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
            clauses.append("channel = ?")
            values.append(channel)
        if status:
            clauses.append("status = ?")
            values.append(status)
        if group_key:
            clauses.append("group_key = ?")
            values.append(group_key)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        values.append(max(1, min(limit, 500)))
        with self._connection() as connection:
            rows = connection.execute(
                f"SELECT * FROM outbox {where} ORDER BY created_at ASC LIMIT ?",
                values,
            ).fetchall()
        return [self._outbox_row(row) for row in rows]

    def acknowledge(self, item_id: str, consumer: str, delivery_id: str | None = None) -> dict[str, Any]:
        now = _now()
        with self._write_lock, self._connection() as connection:
            connection.execute(
                """
                UPDATE outbox
                SET status='delivered', consumer=?, delivery_id=?,
                    attempts=attempts + 1, updated_at=?, delivered_at=?
                WHERE id=?
                """,
                (consumer, delivery_id, now, now, item_id),
            )
            row = connection.execute("SELECT * FROM outbox WHERE id = ?", (item_id,)).fetchone()
        if not row:
            raise KeyError(item_id)
        return self._outbox_row(row)

    def fail(self, item_id: str, consumer: str, error: str, retryable: bool) -> dict[str, Any]:
        now = _now()
        status = "pending" if retryable else "failed"
        with self._write_lock, self._connection() as connection:
            connection.execute(
                """
                UPDATE outbox
                SET status=?, consumer=?, attempts=attempts + 1,
                    last_error=?, updated_at=?
                WHERE id=?
                """,
                (status, consumer, error[:2000], now, item_id),
            )
            row = connection.execute("SELECT * FROM outbox WHERE id = ?", (item_id,)).fetchone()
        if not row:
            raise KeyError(item_id)
        return self._outbox_row(row)

    def overview(self, group_key: str | None = None) -> dict[str, Any]:
        where = "WHERE group_key = ?" if group_key else ""
        values = (group_key,) if group_key else ()
        with self._connection() as connection:
            rows = connection.execute(
                f"""
                SELECT channel, status, COUNT(*) AS count
                FROM outbox {where}
                GROUP BY channel, status
                """,
                values,
            ).fetchall()
        counts = {
            channel: {"pending": 0, "delivered": 0, "failed": 0}
            for channel in ("im", "memory", "task")
        }
        for row in rows:
            counts.setdefault(row["channel"], {})[row["status"]] = row["count"]
        return {
            "persistence": {"backend": "sqlite", "enabled": True},
            "outbox": counts,
            "pendingTotal": sum(item.get("pending", 0) for item in counts.values()),
        }

    @staticmethod
    def _group_row(row: sqlite3.Row, compact: bool = False) -> dict[str, Any]:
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
        if not compact:
            result["snapshot"] = _decode(row["snapshot_json"], {})
        else:
            snapshot = _decode(row["snapshot_json"], {})
            result["metrics"] = snapshot.get("metrics", {})
        return result

    @staticmethod
    def _outbox_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "groupKey": row["group_key"],
            "channel": row["channel"],
            "eventType": row["event_type"],
            "payload": _decode(row["payload_json"], {}),
            "status": row["status"],
            "attempts": row["attempts"],
            "consumer": row["consumer"],
            "deliveryId": row["delivery_id"],
            "lastError": row["last_error"],
            "createdAt": row["created_at"],
            "updatedAt": row["updated_at"],
            "deliveredAt": row["delivered_at"],
        }
