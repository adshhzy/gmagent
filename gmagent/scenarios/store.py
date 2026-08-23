from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .contracts import (
    ScenarioDefinitionRecord,
    ScenarioExecutionEventRequest,
    ScenarioOutboxCommand,
    ScenarioRun,
    ScenarioSchedule,
    ScenarioScopeBinding,
    utc_now,
)
from .errors import ScenarioConflictError, ScenarioNotFoundError


class ScenarioStore:
    """Small standalone durable store for scenario runs and integration commands."""

    def __init__(self, sqlite_path: str | Path = ":memory:") -> None:
        self.sqlite_path = str(sqlite_path)
        if self.sqlite_path != ":memory:":
            Path(self.sqlite_path).resolve().parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._connection = sqlite3.connect(
            self.sqlite_path,
            check_same_thread=False,
            isolation_level=None,
        )
        self._connection.row_factory = sqlite3.Row
        self._initialize()

    def _initialize(self) -> None:
        with self._lock:
            self._connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS scenario_runs (
                    id TEXT PRIMARY KEY,
                    idempotency_key TEXT NOT NULL UNIQUE,
                    request_sha256 TEXT NOT NULL,
                    group_key TEXT NOT NULL,
                    scenario_type TEXT NOT NULL,
                    status TEXT NOT NULL,
                    revision INTEGER NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_scenario_runs_group_status
                    ON scenario_runs(group_key, status, updated_at);

                CREATE TABLE IF NOT EXISTS scenario_execution_events (
                    event_id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    execution_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    occurred_at TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    FOREIGN KEY(run_id) REFERENCES scenario_runs(id)
                );
                CREATE INDEX IF NOT EXISTS idx_scenario_execution_events_run
                    ON scenario_execution_events(run_id, occurred_at, event_id);

                CREATE TABLE IF NOT EXISTS scenario_outbox (
                    id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    dedupe_key TEXT NOT NULL UNIQUE,
                    status TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    acknowledged_at TEXT,
                    FOREIGN KEY(run_id) REFERENCES scenario_runs(id)
                );
                CREATE INDEX IF NOT EXISTS idx_scenario_outbox_status_created
                    ON scenario_outbox(status, created_at);
                CREATE INDEX IF NOT EXISTS idx_scenario_outbox_run
                    ON scenario_outbox(run_id, created_at);

                CREATE TABLE IF NOT EXISTS scenario_schedules (
                    id TEXT PRIMARY KEY,
                    idempotency_key TEXT NOT NULL UNIQUE,
                    tenant_id TEXT NOT NULL,
                    group_key TEXT NOT NULL,
                    scenario_type TEXT NOT NULL,
                    status TEXT NOT NULL,
                    next_fire_at TEXT,
                    revision INTEGER NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_scenario_schedules_due
                    ON scenario_schedules(status, next_fire_at);
                CREATE INDEX IF NOT EXISTS idx_scenario_schedules_group
                    ON scenario_schedules(tenant_id, group_key, updated_at);

                CREATE TABLE IF NOT EXISTS scenario_schedule_occurrences (
                    schedule_id TEXT NOT NULL,
                    scheduled_for TEXT NOT NULL,
                    status TEXT NOT NULL,
                    lease_owner TEXT,
                    lease_until TEXT,
                    run_id TEXT,
                    last_error TEXT,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(schedule_id, scheduled_for),
                    FOREIGN KEY(schedule_id) REFERENCES scenario_schedules(id)
                );
                CREATE INDEX IF NOT EXISTS idx_scenario_occurrence_lease
                    ON scenario_schedule_occurrences(status, lease_until);

                CREATE TABLE IF NOT EXISTS scenario_definition_deployments (
                    scenario_type TEXT NOT NULL,
                    version TEXT NOT NULL,
                    sha256 TEXT NOT NULL,
                    deployment_status TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    installed_at TEXT NOT NULL,
                    PRIMARY KEY(scenario_type, version)
                );

                CREATE TABLE IF NOT EXISTS scenario_scope_bindings (
                    id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    group_scope TEXT NOT NULL,
                    scenario_type TEXT NOT NULL,
                    active_version TEXT NOT NULL,
                    canary_version TEXT,
                    canary_percent INTEGER NOT NULL,
                    revision INTEGER NOT NULL,
                    payload_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(tenant_id, group_scope, scenario_type)
                );
                """,
            )

    def create_run(
        self,
        run: ScenarioRun,
        commands: list[ScenarioOutboxCommand],
    ) -> None:
        with self._lock:
            try:
                self._connection.execute("BEGIN IMMEDIATE")
                self._connection.execute(
                    """
                    INSERT INTO scenario_runs (
                        id, idempotency_key, request_sha256, group_key,
                        scenario_type, status, revision, payload_json,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    self._run_values(run),
                )
                self._insert_commands(commands)
                self._connection.execute("COMMIT")
            except sqlite3.IntegrityError as exc:
                self._connection.execute("ROLLBACK")
                raise ScenarioConflictError("scenario run idempotency conflict") from exc
            except Exception:
                self._connection.execute("ROLLBACK")
                raise

    def save_run(
        self,
        run: ScenarioRun,
        *,
        expected_revision: int,
        commands: list[ScenarioOutboxCommand] | None = None,
    ) -> None:
        with self._lock:
            try:
                self._connection.execute("BEGIN IMMEDIATE")
                cursor = self._connection.execute(
                    """
                    UPDATE scenario_runs
                    SET status = ?, revision = ?, payload_json = ?, updated_at = ?
                    WHERE id = ? AND revision = ?
                    """,
                    (
                        run.status,
                        run.revision,
                        _json_dump(run.model_dump(mode="json", by_alias=True)),
                        run.updated_at.isoformat(),
                        run.id,
                        expected_revision,
                    ),
                )
                if cursor.rowcount != 1:
                    raise ScenarioConflictError(
                        f"scenario run {run.id} revision changed",
                    )
                self._insert_commands(commands or [])
                self._connection.execute("COMMIT")
            except Exception:
                self._connection.execute("ROLLBACK")
                raise

    def get_run(self, run_id: str) -> ScenarioRun | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT payload_json FROM scenario_runs WHERE id = ?",
                (run_id,),
            ).fetchone()
        return ScenarioRun.model_validate_json(row["payload_json"]) if row else None

    def require_run(self, run_id: str) -> ScenarioRun:
        run = self.get_run(run_id)
        if run is None:
            raise ScenarioNotFoundError(f"scenario run {run_id} not found")
        return run

    def get_run_by_idempotency(self, idempotency_key: str) -> ScenarioRun | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT payload_json FROM scenario_runs WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
        return ScenarioRun.model_validate_json(row["payload_json"]) if row else None

    def list_runs(
        self,
        *,
        group_key: str | None = None,
        status: str | None = None,
        limit: int = 100,
    ) -> list[ScenarioRun]:
        clauses: list[str] = []
        values: list[object] = []
        if group_key:
            clauses.append("group_key = ?")
            values.append(group_key)
        if status:
            clauses.append("status = ?")
            values.append(status)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        values.append(limit)
        with self._lock:
            rows = self._connection.execute(
                f"""
                SELECT payload_json FROM scenario_runs
                {where}
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                values,
            ).fetchall()
        return [ScenarioRun.model_validate_json(row["payload_json"]) for row in rows]

    def execution_event_exists(self, event_id: str) -> bool:
        with self._lock:
            row = self._connection.execute(
                "SELECT 1 FROM scenario_execution_events WHERE event_id = ?",
                (event_id,),
            ).fetchone()
        return row is not None

    def list_execution_events(
        self,
        run_id: str,
        *,
        limit: int = 500,
    ) -> list[dict[str, object]]:
        with self._lock:
            rows = self._connection.execute(
                """
                SELECT payload_json FROM scenario_execution_events
                WHERE run_id = ?
                ORDER BY occurred_at, event_id
                LIMIT ?
                """,
                (run_id, max(1, min(int(limit), 2_000))),
            ).fetchall()
        return [json.loads(row["payload_json"]) for row in rows]

    def save_execution_event(
        self,
        run: ScenarioRun,
        event: ScenarioExecutionEventRequest,
        *,
        expected_revision: int,
        commands: list[ScenarioOutboxCommand] | None = None,
    ) -> bool:
        """Atomically persist an execution event and its ScenarioRun projection."""

        event_payload = event.model_dump(mode="json", by_alias=True)
        with self._lock:
            try:
                self._connection.execute("BEGIN IMMEDIATE")
                duplicate = self._connection.execute(
                    "SELECT 1 FROM scenario_execution_events WHERE event_id = ?",
                    (event.event_id,),
                ).fetchone()
                if duplicate is not None:
                    self._connection.execute("COMMIT")
                    return False
                cursor = self._connection.execute(
                    """
                    UPDATE scenario_runs
                    SET status = ?, revision = ?, payload_json = ?, updated_at = ?
                    WHERE id = ? AND revision = ?
                    """,
                    (
                        run.status,
                        run.revision,
                        _json_dump(run.model_dump(mode="json", by_alias=True)),
                        run.updated_at.isoformat(),
                        run.id,
                        expected_revision,
                    ),
                )
                if cursor.rowcount != 1:
                    raise ScenarioConflictError(
                        f"scenario run {run.id} revision changed",
                    )
                self._connection.execute(
                    """
                    INSERT INTO scenario_execution_events (
                        event_id, run_id, execution_id, status,
                        occurred_at, payload_json
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        event.event_id,
                        event.scenario_run_id,
                        event.execution_id,
                        event.status,
                        event.occurred_at.isoformat(),
                        _json_dump(event_payload),
                    ),
                )
                self._insert_commands(commands or [])
                self._connection.execute("COMMIT")
                return True
            except Exception:
                self._connection.execute("ROLLBACK")
                raise

    def list_commands(
        self,
        *,
        run_id: str | None = None,
        status: str | None = None,
        event_type: str | None = None,
        limit: int = 100,
    ) -> list[ScenarioOutboxCommand]:
        clauses: list[str] = []
        values: list[object] = []
        if run_id:
            clauses.append("run_id = ?")
            values.append(run_id)
        if status:
            clauses.append("status = ?")
            values.append(status)
        if event_type:
            clauses.append("event_type = ?")
            values.append(event_type)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        values.append(limit)
        with self._lock:
            rows = self._connection.execute(
                f"""
                SELECT payload_json FROM scenario_outbox
                {where}
                ORDER BY created_at, id
                LIMIT ?
                """,
                values,
            ).fetchall()
        return [
            ScenarioOutboxCommand.model_validate_json(row["payload_json"])
            for row in rows
        ]

    def get_command(self, command_id: str) -> ScenarioOutboxCommand | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT payload_json FROM scenario_outbox WHERE id = ?",
                (command_id,),
            ).fetchone()
        return (
            ScenarioOutboxCommand.model_validate_json(row["payload_json"])
            if row
            else None
        )

    def acknowledge_command(
        self,
        command_id: str,
        *,
        acknowledged_at: datetime | None = None,
    ) -> ScenarioOutboxCommand:
        with self._lock:
            command = self.get_command(command_id)
            if command is None:
                raise ScenarioNotFoundError(f"scenario command {command_id} not found")
            if command.status == "acknowledged":
                return command
            command.status = "acknowledged"
            command.acknowledged_at = acknowledged_at or utc_now()
            self._connection.execute(
                """
                UPDATE scenario_outbox
                SET status = ?, acknowledged_at = ?, payload_json = ?
                WHERE id = ?
                """,
                (
                    command.status,
                    command.acknowledged_at.isoformat(),
                    _json_dump(command.model_dump(mode="json", by_alias=True)),
                    command.id,
                ),
            )
            return command

    def create_schedule(self, schedule: ScenarioSchedule) -> None:
        with self._lock:
            try:
                self._connection.execute(
                    """
                    INSERT INTO scenario_schedules (
                        id, idempotency_key, tenant_id, group_key,
                        scenario_type, status, next_fire_at, revision,
                        payload_json, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        schedule.id,
                        schedule.idempotency_key,
                        schedule.tenant_id,
                        schedule.group_key,
                        schedule.scenario_type,
                        schedule.status,
                        (
                            _db_datetime(schedule.next_fire_at)
                            if schedule.next_fire_at
                            else None
                        ),
                        schedule.revision,
                        _json_dump(schedule.model_dump(mode="json", by_alias=True)),
                        _db_datetime(schedule.created_at),
                        _db_datetime(schedule.updated_at),
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise ScenarioConflictError("scenario schedule idempotency conflict") from exc

    def save_schedule(
        self,
        schedule: ScenarioSchedule,
        *,
        expected_revision: int,
    ) -> None:
        with self._lock:
            cursor = self._connection.execute(
                """
                UPDATE scenario_schedules
                SET status = ?, next_fire_at = ?, revision = ?,
                    payload_json = ?, updated_at = ?
                WHERE id = ? AND revision = ?
                """,
                (
                    schedule.status,
                    (
                        _db_datetime(schedule.next_fire_at)
                        if schedule.next_fire_at
                        else None
                    ),
                    schedule.revision,
                    _json_dump(schedule.model_dump(mode="json", by_alias=True)),
                    _db_datetime(schedule.updated_at),
                    schedule.id,
                    expected_revision,
                ),
            )
            if cursor.rowcount != 1:
                raise ScenarioConflictError(
                    f"scenario schedule {schedule.id} revision changed",
                )

    def claim_schedule_occurrence(
        self,
        schedule_id: str,
        scheduled_for: datetime,
        *,
        owner: str,
        now: datetime,
        lease_seconds: int = 60,
    ) -> bool:
        scheduled_key = _db_datetime(scheduled_for)
        current = _db_datetime(now)
        lease_until = _db_datetime(
            now + timedelta(seconds=max(10, int(lease_seconds))),
        )
        with self._lock:
            try:
                self._connection.execute("BEGIN IMMEDIATE")
                row = self._connection.execute(
                    """
                    SELECT * FROM scenario_schedule_occurrences
                    WHERE schedule_id = ? AND scheduled_for = ?
                    """,
                    (schedule_id, scheduled_key),
                ).fetchone()
                if row is not None:
                    if row["status"] == "completed":
                        self._connection.execute("COMMIT")
                        return False
                    active_lease = (
                        row["lease_until"]
                        and datetime.fromisoformat(row["lease_until"]) > now
                        and row["lease_owner"] != owner
                    )
                    if active_lease:
                        self._connection.execute("COMMIT")
                        return False
                    self._connection.execute(
                        """
                        UPDATE scenario_schedule_occurrences
                        SET status='claimed', lease_owner=?, lease_until=?,
                            last_error=NULL, updated_at=?
                        WHERE schedule_id=? AND scheduled_for=?
                        """,
                        (owner, lease_until, current, schedule_id, scheduled_key),
                    )
                else:
                    self._connection.execute(
                        """
                        INSERT INTO scenario_schedule_occurrences (
                            schedule_id, scheduled_for, status, lease_owner,
                            lease_until, run_id, last_error, updated_at
                        ) VALUES (?, ?, 'claimed', ?, ?, NULL, NULL, ?)
                        """,
                        (schedule_id, scheduled_key, owner, lease_until, current),
                    )
                self._connection.execute("COMMIT")
                return True
            except Exception:
                self._connection.execute("ROLLBACK")
                raise

    def complete_schedule_occurrence(
        self,
        schedule_id: str,
        scheduled_for: datetime,
        *,
        owner: str,
        run_id: str,
        now: datetime,
    ) -> None:
        with self._lock:
            cursor = self._connection.execute(
                """
                UPDATE scenario_schedule_occurrences
                SET status='completed', lease_owner=NULL, lease_until=NULL,
                    run_id=?, last_error=NULL, updated_at=?
                WHERE schedule_id=? AND scheduled_for=? AND lease_owner=?
                """,
                (
                    run_id,
                    _db_datetime(now),
                    schedule_id,
                    _db_datetime(scheduled_for),
                    owner,
                ),
            )
            if cursor.rowcount != 1:
                raise ScenarioConflictError("scenario schedule occurrence lease changed")

    def fail_schedule_occurrence(
        self,
        schedule_id: str,
        scheduled_for: datetime,
        *,
        owner: str,
        error: str,
        now: datetime,
    ) -> None:
        with self._lock:
            self._connection.execute(
                """
                UPDATE scenario_schedule_occurrences
                SET status='failed', lease_owner=NULL, lease_until=NULL,
                    last_error=?, updated_at=?
                WHERE schedule_id=? AND scheduled_for=? AND lease_owner=?
                """,
                (
                    error[:2_000],
                    _db_datetime(now),
                    schedule_id,
                    _db_datetime(scheduled_for),
                    owner,
                ),
            )

    def get_schedule(self, schedule_id: str) -> ScenarioSchedule | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT payload_json FROM scenario_schedules WHERE id = ?",
                (schedule_id,),
            ).fetchone()
        return ScenarioSchedule.model_validate_json(row["payload_json"]) if row else None

    def require_schedule(self, schedule_id: str) -> ScenarioSchedule:
        schedule = self.get_schedule(schedule_id)
        if schedule is None:
            raise ScenarioNotFoundError(f"scenario schedule {schedule_id} not found")
        return schedule

    def get_schedule_by_idempotency(
        self,
        idempotency_key: str,
    ) -> ScenarioSchedule | None:
        with self._lock:
            row = self._connection.execute(
                """
                SELECT payload_json FROM scenario_schedules
                WHERE idempotency_key = ?
                """,
                (idempotency_key,),
            ).fetchone()
        return ScenarioSchedule.model_validate_json(row["payload_json"]) if row else None

    def list_schedules(
        self,
        *,
        tenant_id: str | None = None,
        group_key: str | None = None,
        status: str | None = None,
        due_at: datetime | None = None,
        limit: int = 100,
    ) -> list[ScenarioSchedule]:
        clauses: list[str] = []
        values: list[object] = []
        if tenant_id:
            clauses.append("tenant_id = ?")
            values.append(tenant_id)
        if group_key:
            clauses.append("group_key = ?")
            values.append(group_key)
        if status:
            clauses.append("status = ?")
            values.append(status)
        if due_at:
            clauses.append("next_fire_at IS NOT NULL AND next_fire_at <= ?")
            values.append(_db_datetime(due_at))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        values.append(limit)
        with self._lock:
            rows = self._connection.execute(
                f"""
                SELECT payload_json FROM scenario_schedules
                {where}
                ORDER BY next_fire_at, id
                LIMIT ?
                """,
                values,
            ).fetchall()
        return [ScenarioSchedule.model_validate_json(row["payload_json"]) for row in rows]

    def install_definition(self, record: ScenarioDefinitionRecord) -> None:
        with self._lock:
            existing = self.get_definition(record.scenario_type, record.version)
            if existing is not None:
                if existing.sha256 == record.sha256:
                    return
                raise ScenarioConflictError(
                    f"SOP {record.scenario_type}@{record.version} already exists "
                    "with a different SHA",
                )
            self._connection.execute(
                """
                INSERT INTO scenario_definition_deployments (
                    scenario_type, version, sha256, deployment_status,
                    payload_json, installed_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    record.scenario_type,
                    record.version,
                    record.sha256,
                    record.deployment_status,
                    _json_dump(record.model_dump(mode="json", by_alias=True)),
                    record.installed_at.isoformat(),
                ),
            )

    def get_definition(
        self,
        scenario_type: str,
        version: str,
    ) -> ScenarioDefinitionRecord | None:
        with self._lock:
            row = self._connection.execute(
                """
                SELECT payload_json FROM scenario_definition_deployments
                WHERE scenario_type = ? AND version = ?
                """,
                (scenario_type, version),
            ).fetchone()
        return (
            ScenarioDefinitionRecord.model_validate_json(row["payload_json"])
            if row
            else None
        )

    def list_definitions(
        self,
        *,
        scenario_type: str | None = None,
    ) -> list[ScenarioDefinitionRecord]:
        where = "WHERE scenario_type = ?" if scenario_type else ""
        values = (scenario_type,) if scenario_type else ()
        with self._lock:
            rows = self._connection.execute(
                f"""
                SELECT payload_json FROM scenario_definition_deployments
                {where}
                ORDER BY scenario_type, version DESC
                """,
                values,
            ).fetchall()
        return [
            ScenarioDefinitionRecord.model_validate_json(row["payload_json"])
            for row in rows
        ]

    def save_definition(self, record: ScenarioDefinitionRecord) -> None:
        with self._lock:
            cursor = self._connection.execute(
                """
                UPDATE scenario_definition_deployments
                SET deployment_status = ?, payload_json = ?
                WHERE scenario_type = ? AND version = ? AND sha256 = ?
                """,
                (
                    record.deployment_status,
                    _json_dump(record.model_dump(mode="json", by_alias=True)),
                    record.scenario_type,
                    record.version,
                    record.sha256,
                ),
            )
            if cursor.rowcount != 1:
                raise ScenarioConflictError("SOP definition changed during deployment")

    def get_binding(
        self,
        tenant_id: str,
        group_key: str | None,
        scenario_type: str,
    ) -> ScenarioScopeBinding | None:
        group_scope = group_key or "*"
        with self._lock:
            row = self._connection.execute(
                """
                SELECT payload_json FROM scenario_scope_bindings
                WHERE tenant_id = ? AND group_scope = ? AND scenario_type = ?
                """,
                (tenant_id, group_scope, scenario_type),
            ).fetchone()
        return ScenarioScopeBinding.model_validate_json(row["payload_json"]) if row else None

    def save_binding(self, binding: ScenarioScopeBinding) -> None:
        group_scope = binding.group_key or "*"
        with self._lock:
            self._connection.execute(
                """
                INSERT INTO scenario_scope_bindings (
                    id, tenant_id, group_scope, scenario_type, active_version,
                    canary_version, canary_percent, revision, payload_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(tenant_id, group_scope, scenario_type) DO UPDATE SET
                    active_version = excluded.active_version,
                    canary_version = excluded.canary_version,
                    canary_percent = excluded.canary_percent,
                    revision = excluded.revision,
                    payload_json = excluded.payload_json,
                    updated_at = excluded.updated_at
                """,
                (
                    binding.id,
                    binding.tenant_id,
                    group_scope,
                    binding.scenario_type,
                    binding.active_version,
                    binding.canary_version,
                    binding.canary_percent,
                    binding.revision,
                    _json_dump(binding.model_dump(mode="json", by_alias=True)),
                    binding.updated_at.isoformat(),
                ),
            )

    def list_bindings(
        self,
        *,
        tenant_id: str | None = None,
    ) -> list[ScenarioScopeBinding]:
        where = "WHERE tenant_id = ?" if tenant_id else ""
        values = (tenant_id,) if tenant_id else ()
        with self._lock:
            rows = self._connection.execute(
                f"""
                SELECT payload_json FROM scenario_scope_bindings
                {where}
                ORDER BY tenant_id, group_scope, scenario_type
                """,
                values,
            ).fetchall()
        return [ScenarioScopeBinding.model_validate_json(row["payload_json"]) for row in rows]

    def close(self) -> None:
        with self._lock:
            self._connection.close()

    @staticmethod
    def _run_values(run: ScenarioRun) -> tuple[object, ...]:
        return (
            run.id,
            run.idempotency_key,
            run.request_sha256,
            run.group_key,
            run.scenario_type,
            run.status,
            run.revision,
            _json_dump(run.model_dump(mode="json", by_alias=True)),
            run.created_at.isoformat(),
            run.updated_at.isoformat(),
        )

    def _insert_commands(self, commands: list[ScenarioOutboxCommand]) -> None:
        for command in commands:
            self._connection.execute(
                """
                INSERT OR IGNORE INTO scenario_outbox (
                    id, run_id, event_type, dedupe_key, status,
                    payload_json, created_at, acknowledged_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    command.id,
                    command.run_id,
                    command.event_type,
                    command.dedupe_key,
                    command.status,
                    _json_dump(command.model_dump(mode="json", by_alias=True)),
                    command.created_at.isoformat(),
                    (
                        command.acknowledged_at.isoformat()
                        if command.acknowledged_at
                        else None
                    ),
                ),
            )


def _json_dump(value: object) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _db_datetime(value: datetime) -> str:
    if value.tzinfo is None:
        raise ValueError("stored datetimes must be timezone-aware")
    return value.astimezone(timezone.utc).isoformat()
