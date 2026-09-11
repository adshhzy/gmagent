from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Protocol

from .integration_store import IntegrationStore


class IntegrationStorage(Protocol):
    """Storage contract shared by local and horizontally-scaled deployments."""

    shared_across_replicas: bool

    def save_group(self, record: dict[str, Any]) -> None: ...
    def load_group(self, group_key: str) -> dict[str, Any] | None: ...
    def find_group(
        self,
        tenant_id: str,
        platform: str,
        group_id: str,
    ) -> dict[str, Any] | None: ...
    def list_groups(self) -> list[dict[str, Any]]: ...
    def delete_group(self, group_key: str) -> None: ...
    def get_idempotent_response(self, key: str) -> dict[str, Any] | None: ...
    def save_idempotent_response(
        self,
        key: str,
        group_key: str,
        message_id: str | None,
        response: dict[str, Any],
    ) -> None: ...
    def commit_processing_result(self, **kwargs: Any) -> dict[str, Any]: ...
    def commit_processing_batch_result(
        self,
        **kwargs: Any,
    ) -> list[dict[str, Any]]: ...
    def enqueue(
        self,
        group_key: str,
        channel: str,
        event_type: str,
        payload: dict[str, Any],
    ) -> str: ...
    def enqueue_once(
        self,
        group_key: str,
        channel: str,
        event_type: str,
        payload: dict[str, Any],
        *,
        dedupe_key: str,
    ) -> str: ...
    def create_formation_session(
        self,
        session: dict[str, Any],
        recommendation: dict[str, Any],
        event: dict[str, Any],
    ) -> dict[str, Any]: ...
    def load_formation_session(
        self,
        session_id: str,
    ) -> dict[str, Any] | None: ...
    def find_active_formation_session(
        self,
        *,
        origin_group_key: str,
        requester_id: str,
        reply_to_message_id: str | None = None,
        include_inactive: bool = False,
    ) -> dict[str, Any] | None: ...
    def update_formation_session(
        self,
        *,
        session: dict[str, Any],
        expected_revision: int,
        event: dict[str, Any],
        recommendation: dict[str, Any] | None = None,
    ) -> dict[str, Any]: ...
    def list_formation_recommendations(
        self,
        session_id: str,
        *,
        limit: int = 20,
    ) -> list[dict[str, Any]]: ...
    def get_formation_recommendation(
        self,
        session_id: str,
        recommendation_revision: int,
    ) -> dict[str, Any] | None: ...
    def list_formation_events(
        self,
        session_id: str,
        *,
        limit: int = 100,
        recent: bool = False,
    ) -> list[dict[str, Any]]: ...
    def load_formation_event(
        self, session_id: str, source_message_id: str,
    ) -> dict[str, Any] | None: ...
    def append_formation_dialogue_event(
        self, *, session_id: str, expected_revision: int, actor_id: str,
        source_message_id: str | None, payload: dict[str, Any],
    ) -> dict[str, Any]: ...
    def formation_event_exists(
        self,
        session_id: str,
        source_message_id: str,
    ) -> bool: ...
    def create_group_provisioning_plan(
        self,
        plan: dict[str, Any],
        event: dict[str, Any],
    ) -> dict[str, Any]: ...
    def load_group_provisioning_plan(
        self,
        plan_id: str,
    ) -> dict[str, Any] | None: ...
    def find_group_provisioning_plan(
        self,
        *,
        session_id: str,
        idempotency_key: str | None = None,
    ) -> dict[str, Any] | None: ...
    def update_group_provisioning_plan(
        self,
        *,
        plan: dict[str, Any],
        expected_revision: int,
        event: dict[str, Any],
        execution_lease: dict[str, Any] | None = None,
        enqueue_job: bool = False,
    ) -> dict[str, Any]: ...
    def load_group_provisioning_job(self, plan_id: str) -> dict[str, Any] | None: ...
    def claim_group_provisioning_job(
        self, *, worker_id: str, lease_seconds: float = 30,
    ) -> dict[str, Any] | None: ...
    def renew_group_provisioning_job(
        self, plan_id: str, *, worker_id: str, lease_token: int, lease_seconds: float,
    ) -> None: ...
    def finish_group_provisioning_job(
        self, plan_id: str, *, worker_id: str, lease_token: int,
        retry_after_seconds: float | None = None, error: str | None = None,
    ) -> None: ...
    def load_provisioning_mock_group(self, external_group_id: str) -> dict | None: ...
    def load_provisioning_mock_receipt(self, idempotency_key: str) -> dict | None: ...
    def apply_provisioning_mock_operation(
        self, operation: str, external_group_id: str, *, idempotency_key: str, payload: dict,
    ) -> dict: ...
    def list_group_provisioning_events(
        self,
        plan_id: str,
        *,
        limit: int = 100,
    ) -> list[dict[str, Any]]: ...
    def group_provisioning_event_exists(
        self,
        plan_id: str,
        source_message_id: str,
    ) -> bool: ...
    def list_outbox(
        self,
        *,
        channel: str | None = None,
        status: str | None = "pending",
        group_key: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]: ...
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
    ) -> list[dict[str, Any]]: ...
    def renew_outbox_lease(
        self,
        item_id: str,
        *,
        consumer: str,
        lease_seconds: int = 30,
    ) -> dict[str, Any]: ...
    def acknowledge(
        self,
        item_id: str,
        consumer: str,
        delivery_id: str | None = None,
    ) -> dict[str, Any]: ...
    def fail(
        self,
        item_id: str,
        consumer: str,
        error: str,
        retryable: bool,
        *,
        retry_after_seconds: float = 1.0,
        max_attempts: int = 5,
    ) -> dict[str, Any]: ...
    def replay_outbox(
        self,
        item_id: str,
        *,
        actor: str,
        reason: str | None = None,
        reset_attempts: bool = True,
    ) -> dict[str, Any]: ...
    def submit_im_event(
        self,
        *,
        group_key: str,
        payload: dict[str, Any],
        debounce_ms: int = 1000,
        batching_enabled: bool = False,
        batch_quiet_window_ms: int | None = None,
        batch_max_wait_ms: int = 3000,
    ) -> dict[str, Any]: ...
    def claim_processing_job(
        self,
        *,
        worker_id: str,
        lease_seconds: int = 45,
    ) -> dict[str, Any] | None: ...
    def claim_processing_batch(
        self,
        *,
        worker_id: str,
        lease_seconds: int = 45,
        max_messages: int = 8,
    ) -> list[dict[str, Any]]: ...
    def set_processing_batch_mode(
        self,
        job_ids: list[str],
        *,
        worker_id: str,
        analysis_mode: str,
        fallback_reason: str | None = None,
        failure_meta: dict[str, Any] | None = None,
    ) -> None: ...
    def heartbeat_processing_job(
        self,
        job_id: str,
        *,
        worker_id: str,
        lease_seconds: int = 45,
    ) -> bool: ...
    def processing_job_is_current(
        self,
        job_id: str,
        *,
        worker_id: str | None = None,
    ) -> bool: ...
    def complete_processing_job(
        self,
        job_id: str,
        *,
        worker_id: str,
        result: dict[str, Any],
    ) -> dict[str, Any]: ...
    def supersede_processing_job(
        self,
        job_id: str,
        *,
        reason: str,
    ) -> dict[str, Any]: ...
    def fail_processing_job(
        self,
        job_id: str,
        *,
        worker_id: str,
        error: str,
        max_attempts: int = 3,
        retry_delay_seconds: float = 1.0,
    ) -> dict[str, Any]: ...
    def fail_processing_batch(
        self,
        job_ids: list[str],
        *,
        worker_id: str,
        error: str,
        max_attempts: int = 3,
        retry_delay_seconds: float = 1.0,
    ) -> list[dict[str, Any]]: ...
    def get_processing_receipt(self, receipt_id: str) -> dict[str, Any]: ...
    def list_processing_receipts(
        self,
        group_key: str,
        *,
        statuses: tuple[str, ...] = ("queued", "processing"),
        scenario_type: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]: ...
    def list_processing_batches(self, group_key: str) -> list[dict[str, Any]]: ...
    def processing_overview(
        self,
        group_key: str | None = None,
    ) -> dict[str, Any]: ...
    def overview(self, group_key: str | None = None) -> dict[str, Any]: ...
    def close(self) -> None: ...


def create_integration_store(
    *,
    database_url: str | None = None,
    sqlite_path: str | Path | None = None,
) -> IntegrationStorage:
    configured_url = (
        database_url
        if database_url is not None
        else os.getenv("GM_AGENT_DATABASE_URL", "")
    ).strip()
    if configured_url:
        if not configured_url.startswith(("postgresql://", "postgres://")):
            raise ValueError(
                "GM_AGENT_DATABASE_URL must use postgresql:// or postgres://"
            )
        from .postgres_store import PostgresIntegrationStore

        auto_create = os.getenv("GM_AGENT_AUTO_CREATE_SCHEMA", "true").lower() not in {
            "0",
            "false",
            "no",
        }
        return PostgresIntegrationStore(
            configured_url,
            auto_create=auto_create,
        )
    configured_path = (
        sqlite_path
        or os.getenv("GM_AGENT_DB_PATH")
        or "data/gmagent.db"
    )
    return IntegrationStore(configured_path)


__all__ = ["IntegrationStorage", "create_integration_store"]
