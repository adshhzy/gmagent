"""Durable bridge from GM Agent tasks to the persistent execution core."""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import os
import socket
import time
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

import httpx

from .agent_task_revision import agent_task_revision
from .agent_registry import build_agent_catalog
from .maos_task_graph import (
    build_maos_task_graph,
    graph_sha256,
    validate_maos_task_graph,
)
from .storage import IntegrationStorage
from .scenarios.reporting import (
    execution_node_results,
    extract_natural_report,
    extract_summary_markdown,
)
from .scenarios.execution import (
    SCENARIO_EXECUTION_CANCEL_EVENT,
    SCENARIO_EXECUTION_EVENT,
    SCENARIO_EXECUTION_REVISION_EVENT,
)
from .task_dispatch_store import (
    DispatchLeaseConflictError,
    TaskDispatchStore,
)
from .task_decomposition_schema import AgentAssignment, PlanSubtask, TaskPlanDraft
from .service_logging import request as log_request


DISPATCH_EVENT_TYPES = [
    "gm.agent-task.planning-requested",
    "gm.agent-task.dispatch-requested",
    "gm.goal-execution.requested",
    "gm.goal-execution.revision-requested",
    "gm.goal-execution.cancel-requested",
    "gm.goal-execution.suspend-requested",
    SCENARIO_EXECUTION_EVENT,
    SCENARIO_EXECUTION_REVISION_EVENT,
    SCENARIO_EXECUTION_CANCEL_EVENT,
]
DISPATCHER_TERMINAL_STATUSES = {
    "blocked",
    "completed",
    "failed",
    "cancelled",
}
AGENT_TASK_TERMINAL_STATUSES = {
    "blocked",
    "completed",
    "failed",
    "cancelled",
    "canceled",
    "rejected",
}


def _truthy(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _now() -> str:
    return datetime.now(UTC).isoformat()


@dataclass(frozen=True)
class TaskDispatcherConfig:
    gm_api_base: str = "http://127.0.0.1:3030"
    # semantic-schedule's writable internal API is 8767; 8766 is observability.
    execution_api_base: str = "http://127.0.0.1:8767"
    scenario_api_base: str = "http://127.0.0.1:3050"
    scenario_callback_enabled: bool = False
    scenario_api_bearer_token: str | None = None
    worker_count: int = 2
    intake_limit: int = 20
    lease_seconds: int = 120
    poll_interval_seconds: float = 0.5
    execution_poll_seconds: float = 3.0
    http_timeout_seconds: float = 120.0
    max_attempts: int = 5
    retry_base_seconds: float = 2.0
    retry_max_seconds: float = 120.0
    auto_submit: bool = True
    validate_remote: bool = True
    defer_planning_until_group_idle: bool = False
    planning_idle_retry_seconds: float = 3.0

    @classmethod
    def from_env(cls) -> "TaskDispatcherConfig":
        return cls(
            gm_api_base=os.getenv(
                "GM_AGENT_API_BASE",
                "http://127.0.0.1:3030",
            ).rstrip("/"),
            execution_api_base=os.getenv(
                "GM_EXECUTION_CORE_URL",
                "http://127.0.0.1:8767",
            ).rstrip("/"),
            scenario_api_base=os.getenv(
                "GM_SCENARIO_API_BASE",
                "http://127.0.0.1:3050",
            ).rstrip("/"),
            scenario_callback_enabled=_truthy(
                os.getenv("GM_SCENARIO_EXECUTION_CALLBACK_ENABLED"),
                True,
            ),
            scenario_api_bearer_token=(
                os.getenv("GM_SCENARIO_API_BEARER_TOKEN") or None
            ),
            worker_count=max(
                1,
                int(os.getenv("GM_TASK_DISPATCHER_WORKERS", "2")),
            ),
            intake_limit=max(
                1,
                int(os.getenv("GM_TASK_DISPATCHER_INTAKE_LIMIT", "20")),
            ),
            lease_seconds=max(
                10,
                int(os.getenv("GM_TASK_DISPATCHER_LEASE_SECONDS", "120")),
            ),
            poll_interval_seconds=max(
                0.05,
                float(
                    os.getenv(
                        "GM_TASK_DISPATCHER_POLL_INTERVAL_SECONDS",
                        "0.5",
                    )
                ),
            ),
            execution_poll_seconds=max(
                0.1,
                float(
                    os.getenv(
                        "GM_TASK_EXECUTION_POLL_SECONDS",
                        "3",
                    )
                ),
            ),
            http_timeout_seconds=max(
                1,
                float(
                    os.getenv(
                        "GM_TASK_DISPATCHER_HTTP_TIMEOUT_SECONDS",
                        "120",
                    )
                ),
            ),
            max_attempts=max(
                1,
                int(os.getenv("GM_TASK_DISPATCHER_MAX_ATTEMPTS", "5")),
            ),
            retry_base_seconds=max(
                0,
                float(
                    os.getenv(
                        "GM_TASK_DISPATCHER_RETRY_BASE_SECONDS",
                        "2",
                    )
                ),
            ),
            retry_max_seconds=max(
                1,
                float(
                    os.getenv(
                        "GM_TASK_DISPATCHER_RETRY_MAX_SECONDS",
                        "120",
                    )
                ),
            ),
            auto_submit=_truthy(
                os.getenv("GM_TASK_DISPATCH_AUTO_SUBMIT"),
                True,
            ),
            validate_remote=_truthy(
                os.getenv("GM_TASK_DISPATCH_VALIDATE_REMOTE"),
                True,
            ),
            defer_planning_until_group_idle=_truthy(
                os.getenv("GM_TASK_DISPATCH_WAIT_FOR_GROUP_IDLE"),
                True,
            ),
            planning_idle_retry_seconds=max(
                0.1,
                float(
                    os.getenv(
                        "GM_TASK_DISPATCH_GROUP_IDLE_RETRY_SECONDS",
                        "3",
                    )
                ),
            ),
        )


class DispatcherHTTPError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        body: Any = None,
        retryable: bool = True,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.body = body
        self.retryable = retryable


class StaleDispatchError(RuntimeError):
    pass


class TaskExecutionDispatcher:
    """Consumes task outbox commands and owns the delivery state machine."""

    def __init__(
        self,
        *,
        integration_store: IntegrationStorage,
        dispatch_store: TaskDispatchStore,
        config: TaskDispatcherConfig | None = None,
        http_client: httpx.AsyncClient | None = None,
        instance_id: str | None = None,
    ) -> None:
        self.integration_store = integration_store
        self.dispatch_store = dispatch_store
        self.config = config or TaskDispatcherConfig.from_env()
        self.instance_id = instance_id or (
            f"{socket.gethostname()}-{os.getpid()}"
        )
        self._client = http_client
        self._owns_client = http_client is None
        self._stop = asyncio.Event()
        self._tasks: list[asyncio.Task[Any]] = []
        self.last_error: str | None = None
        self.started_at: str | None = None
        self.metrics = {
            "outboxRecorded": 0,
            "outboxAcknowledged": 0,
            "plansCreated": 0,
            "plansDeferredForGroupActivity": 0,
            "submissionsCreated": 0,
            "executionPolls": 0,
            "terminalExecutions": 0,
            "scenarioCallbacks": 0,
            "retries": 0,
            "failures": 0,
        }

    async def start(self) -> None:
        if self._tasks:
            return
        self.started_at = _now()
        self._stop.clear()
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(self.config.http_timeout_seconds)
            )
        self._tasks = [
            asyncio.create_task(
                self._intake_loop(),
                name=f"task-dispatch-intake-{self.instance_id}",
            ),
            *[
                asyncio.create_task(
                    self._worker_loop(index),
                    name=f"task-dispatch-worker-{self.instance_id}-{index}",
                )
                for index in range(self.config.worker_count)
            ],
        ]

    async def stop(self) -> None:
        self._stop.set()
        for task in self._tasks:
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []
        if self._client is not None and self._owns_client:
            await self._client.aclose()
            self._client = None

    async def intake_once(self) -> int:
        consumer = f"task-dispatch-intake:{self.instance_id}"
        items = self.integration_store.claim_outbox(
            channel="task",
            consumer=consumer,
            lease_seconds=self.config.lease_seconds,
            limit=self.config.intake_limit,
            max_attempts=self.config.max_attempts,
            event_types=DISPATCH_EVENT_TYPES,
        )
        recorded = 0
        for item in items:
            try:
                dispatch = self.dispatch_store.record_outbox(item)
                self.metrics["outboxRecorded"] += 1
                self.integration_store.acknowledge(
                    str(item["id"]),
                    consumer,
                    str(dispatch["id"]),
                )
                self.metrics["outboxAcknowledged"] += 1
                recorded += 1
            except Exception as exc:
                self.integration_store.fail(
                    str(item["id"]),
                    consumer,
                    f"{type(exc).__name__}: {exc}"[:2000],
                    True,
                    retry_after_seconds=self.config.retry_base_seconds,
                    max_attempts=self.config.max_attempts,
                )
        return recorded

    async def process_once(self, worker_index: int = 0) -> bool:
        consumer = f"task-dispatch:{self.instance_id}:{worker_index}"
        item = self.dispatch_store.claim(
            consumer=consumer,
            lease_seconds=self.config.lease_seconds,
        )
        if item is None:
            return False
        try:
            await self._process_claim(item, consumer=consumer)
        except asyncio.CancelledError:
            raise
        except DispatchLeaseConflictError:
            return True
        except Exception as exc:
            await self._handle_failure(item, consumer=consumer, exc=exc)
        return True

    async def _intake_loop(self) -> None:
        while not self._stop.is_set():
            try:
                count = await self.intake_once()
                self.last_error = None
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                count = 0
                self.last_error = f"{type(exc).__name__}: {exc}"[:1000]
            if count == 0:
                await self._wait_or_stop(self.config.poll_interval_seconds)

    async def _worker_loop(self, worker_index: int) -> None:
        while not self._stop.is_set():
            try:
                handled = await self.process_once(worker_index)
                self.last_error = None
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                handled = False
                self.last_error = f"{type(exc).__name__}: {exc}"[:1000]
            if not handled:
                await self._wait_or_stop(self.config.poll_interval_seconds)

    async def _wait_or_stop(self, seconds: float) -> None:
        with suppress(asyncio.TimeoutError):
            await asyncio.wait_for(self._stop.wait(), timeout=max(0.01, seconds))

    async def _process_claim(
        self,
        item: dict[str, Any],
        *,
        consumer: str,
    ) -> None:
        status = str(item["status"])
        if status == "received":
            if _is_scenario_control_dispatch(item):
                await self._process_scenario_control(item, consumer=consumer)
            elif _is_goal_control_dispatch(item):
                await self._process_goal_control(item, consumer=consumer)
            elif _is_goal_dispatch(item):
                await self._prepare_goal_plan(item, consumer=consumer)
            elif _is_scenario_dispatch(item):
                await self._prepare_scenario_plan(item, consumer=consumer)
            else:
                await self._plan(item, consumer=consumer)
        elif status == "plan_ready":
            if _is_goal_dispatch(item):
                await self._publish_goal_plan(item, consumer=consumer)
            elif _is_scenario_dispatch(item):
                await self._publish_scenario_plan(item, consumer=consumer)
            else:
                await self._publish_plan(item, consumer=consumer)
        elif status == "ready_to_submit":
            await self._submit(item, consumer=consumer)
        elif status in {"queued", "running"}:
            await self._poll_execution(item, consumer=consumer)
        else:
            self.dispatch_store.update(
                str(item["id"]),
                consumer=consumer,
                status="failed",
                error=f"unsupported dispatcher status: {status}",
                completed=True,
            )

    async def _prepare_goal_plan(
        self,
        item: dict[str, Any],
        *,
        consumer: str,
    ) -> None:
        payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
        command = payload.get("command") if isinstance(payload.get("command"), dict) else {}
        group = copy.deepcopy(payload.get("group")) if isinstance(payload.get("group"), dict) else {}
        group.setdefault("originConversationId", group.get("groupKey"))
        group.setdefault("sourceMessageId", scenario_run.get("sourceMessageId"))
        goal = payload.get("goal") if isinstance(payload.get("goal"), dict) else {}
        command_type = str(command.get("command_type") or "")
        if command_type not in {
            "invoke_agent",
            "schedule",
            "revise_execution",
            "amend_execution",
        }:
            raise DispatcherHTTPError(
                "goal dispatcher requires an executable goal command",
                retryable=False,
            )
        await self._current_goal(item)
        agents, catalog_issues = build_agent_catalog(group.get("members") or [])
        executor = command.get("executor") if isinstance(command.get("executor"), dict) else {}
        executor_id = str(executor.get("id") or "")
        selected = next((agent for agent in agents if agent.id == executor_id), None)
        if selected is None:
            detail = "; ".join(catalog_issues) if catalog_issues else executor_id
            raise DispatcherHTTPError(
                f"goal executor is not in the executable Agent catalog: {detail}",
                retryable=False,
            )
        selector = (
            command.get("executor_selector")
            if isinstance(command.get("executor_selector"), dict)
            else {}
        )
        required = list(dict.fromkeys(
            selector.get("required_capabilities")
            or (command.get("payload") or {}).get("required_capabilities")
            or []
        ))
        if not selected.covers(required):
            raise DispatcherHTTPError(
                f"goal executor {selected.id} does not cover: {', '.join(required)}",
                retryable=False,
            )
        command_payload = (
            command.get("payload")
            if isinstance(command.get("payload"), dict)
            else {}
        )
        objective = str(
            command_payload.get("goal")
            or goal.get("goal")
            or "执行单 Agent 任务"
        ).strip()
        deliverable = str(
            goal.get("deliverable")
            or command_payload.get("deliverable")
            or f"{objective}的执行结果"
        ).strip()
        plan = TaskPlanDraft(
            mode="single_agent",
            rationale=["该目标已由 Goal 编排层确定为单 Agent 可执行命令。"],
            subtasks=[PlanSubtask(
                id="execute_goal",
                label=objective[:80],
                objective=objective,
                deliverable=deliverable,
                acceptance_criteria=list(goal.get("acceptance_criteria") or []),
                required_capabilities=required,
                optional_capabilities=[],
                deps=[],
                estimated_complexity="low",
            )],
            uncovered_requirements=[],
            confidence=1,
        )
        assignment = AgentAssignment(
            node_id="execute_goal",
            agent_id=selected.id,
            agent_name=selected.name,
            match_score=1,
            matched_capabilities=required,
            assignment_reason="Goal 编排层已完成单 Agent 能力匹配并生成显式执行命令。",
        )
        goal_id = str(payload.get("goalId") or command.get("goal_id") or "")
        task = {
            "id": goal_id,
            "title": objective,
            "objective": objective,
            "deliverable": deliverable,
            "scope": list(goal.get("scope") or []),
            "inputs": list(goal.get("inputs") or []),
            "constraints": list(goal.get("constraints") or []),
            "risks": list(goal.get("risks") or []),
            "acceptance_criteria": list(goal.get("acceptance_criteria") or []),
            "evidence_message_ids": list(goal.get("evidence_message_ids") or []),
            "evidence_context": list(goal.get("evidence_context") or []),
            "facts": command_payload.get("facts") or goal.get("facts") or {},
        }
        graph = build_maos_task_graph(
            task=task,
            plan=plan,
            assignments=[assignment],
            agents=agents,
            group_key=str(item["group_key"]),
            source_agent_task_id=None,
            source_task_id=goal_id,
            planner_model=None,
            planning_strategy="user_defined",
            plan_origin="system",
        )
        digest = graph_sha256(graph)
        result = {
            "_dispatcher_plan_status": "planned",
            "planning_mode": "single_agent",
            "planning_strategy": "goal_command",
            "plan_origin": "system",
            "graph": graph,
            "graph_sha256": digest,
            "assignments": [assignment.model_dump()],
            "planner_meta": {
                "provider": "deterministic",
                "model": None,
                "llm_called": False,
                "strategy": "goal_command_compilation",
                "command_type": command_type,
                "replaces_execution_id": (
                    command_payload.get("target_execution_id")
                    if command_type == "amend_execution"
                    else None
                ),
            },
            "validation": {"status": "passed", "issues": []},
        }
        self.dispatch_store.update(
            str(item["id"]),
            consumer=consumer,
            status="plan_ready",
            plan=result,
            graph_sha256=digest,
            idempotency_key=_submission_key(
                str(item["agent_task_id"]),
                digest,
                str(item.get("source_revision") or "goal-r0-g0"),
            ),
            error=None,
        )
        self.metrics["plansCreated"] += 1

    async def _prepare_scenario_plan(
        self,
        item: dict[str, Any],
        *,
        consumer: str,
    ) -> None:
        """Validate a deterministic SOP graph without invoking task decomposition."""

        payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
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
        graph = scenario_plan.get("graph")
        declared_digest = str(
            scenario_plan.get("graphSha256")
            or scenario_plan.get("graph_sha256")
            or ""
        )
        if not isinstance(graph, dict) or not declared_digest:
            raise DispatcherHTTPError(
                "scenario dispatch requires a precompiled graph and graphSha256",
                retryable=False,
            )
        try:
            validate_maos_task_graph(graph)
        except ValueError as exc:
            raise DispatcherHTTPError(
                f"scenario execution graph is invalid: {exc}",
                retryable=False,
            ) from exc
        calculated_digest = graph_sha256(graph)
        if declared_digest != calculated_digest:
            raise DispatcherHTTPError(
                "scenario execution graph sha256 mismatch",
                body={
                    "declared": declared_digest,
                    "calculated": calculated_digest,
                },
                retryable=False,
            )
        metadata = graph.get("metadata") if isinstance(graph.get("metadata"), dict) else {}
        run_id = str(scenario_run.get("id") or "")
        if (
            not run_id
            or str(metadata.get("scenario_run_id") or "") != run_id
            or metadata.get("plan_origin") != "sop"
            or metadata.get("planning_strategy") != "sop_compiled"
            or metadata.get("topology_policy") != "locked"
        ):
            raise DispatcherHTTPError(
                "scenario execution graph is not a locked SOP projection",
                retryable=False,
            )
        for metadata_key, run_key in (
            ("sop_id", "sopId"),
            ("sop_version", "sopVersion"),
            ("sop_sha256", "sopSha256"),
        ):
            if str(metadata.get(metadata_key) or "") != str(
                scenario_run.get(run_key) or ""
            ):
                raise DispatcherHTTPError(
                    f"scenario graph {metadata_key} does not match run snapshot",
                    retryable=False,
                )
        participant_node_ids = metadata.get("participant_node_ids")
        if not isinstance(participant_node_ids, dict) or not participant_node_ids:
            raise DispatcherHTTPError(
                "scenario execution graph has no participant node mapping",
                retryable=False,
            )
        nodes = {
            str(node.get("id")): node
            for node in graph.get("nodes") or []
            if isinstance(node, dict) and node.get("id")
        }
        report_ids = {str(node_id) for node_id in participant_node_ids.values()}
        if any(
            node_id not in nodes
            or (nodes[node_id].get("metadata") or {}).get("scenario_role")
            != "participant_report"
            for node_id in report_ids
        ):
            raise DispatcherHTTPError(
                "scenario participant mapping references a non-report node",
                retryable=False,
            )
        synthesis = nodes.get("synthesize")
        if synthesis is None or set(synthesis.get("deps") or []) != report_ids:
            raise DispatcherHTTPError(
                "scenario synthesis node must depend on every participant report",
                retryable=False,
            )
        result = {
            "_dispatcher_plan_status": "planned",
            "planning_mode": metadata.get("planning_mode"),
            "planning_strategy": "sop_compiled",
            "plan_origin": "sop",
            "graph": graph,
            "graph_sha256": declared_digest,
            "assignments": metadata.get("assignments") or {},
            "planner_meta": {
                "provider": "deterministic",
                "model": None,
                "llm_called": False,
                "strategy": "precompiled_sop_projection",
                "scenario_run_id": run_id,
                "sop_id": metadata.get("sop_id"),
                "sop_version": metadata.get("sop_version"),
                "replaces_execution_id": str(
                    (
                        payload.get("control")
                        if isinstance(payload.get("control"), dict)
                        else {}
                    ).get("replacesExecutionId")
                    or ""
                ) or None,
            },
            "validation": {"status": "passed", "issues": []},
        }
        self.dispatch_store.update(
            str(item["id"]),
            consumer=consumer,
            status="plan_ready",
            plan=result,
            graph_sha256=declared_digest,
            idempotency_key=_submission_key(
                str(item["agent_task_id"]),
                declared_digest,
                str(item.get("source_revision") or "scenario-r1"),
            ),
            error=None,
        )
        self.metrics["plansCreated"] += 1

    async def _process_scenario_control(
        self,
        item: dict[str, Any],
        *,
        consumer: str,
    ) -> None:
        payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
        control = payload.get("control") if isinstance(payload.get("control"), dict) else {}
        action = str(control.get("action") or "")
        if action != "cancel":
            raise DispatcherHTTPError(
                f"unsupported scenario execution control: {action or 'missing'}",
                retryable=False,
            )
        target_execution_id = str(control.get("targetExecutionId") or "").strip()
        if target_execution_id:
            await self._request(
                "POST",
                (
                    f"{self.config.execution_api_base}/api/tasks/"
                    f"{quote(target_execution_id, safe='')}/cancel"
                ),
            )
            self.dispatch_store.supersede_execution(
                target_execution_id,
                replacement_dispatch_id=str(item["id"]),
            )
        await self._post_task_event(
            item,
            execution_id=(target_execution_id or f"cancelled-{item['id']}"),
            status="cancelled",
            error=str(control.get("reason") or "scenario cancelled by requester"),
        )
        self.dispatch_store.update(
            str(item["id"]),
            consumer=consumer,
            status="cancelled",
            execution_id=None,
            execution_status="cancelled",
            error=None,
            completed=True,
        )

    async def _process_goal_control(
        self,
        item: dict[str, Any],
        *,
        consumer: str,
    ) -> None:
        """Apply cancellation/suspension without creating a replacement DAG."""
        await self._current_goal(item)
        payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
        command = payload.get("command") if isinstance(payload.get("command"), dict) else {}
        command_payload = (
            command.get("payload")
            if isinstance(command.get("payload"), dict)
            else {}
        )
        target_execution_id = str(
            command_payload.get("target_execution_id") or ""
        ).strip()
        if target_execution_id:
            await self._request(
                "POST",
                (
                    f"{self.config.execution_api_base}/api/tasks/"
                    f"{quote(target_execution_id, safe='')}/cancel"
                ),
            )
        self.dispatch_store.update(
            str(item["id"]),
            consumer=consumer,
            status="cancelled",
            execution_id=target_execution_id or None,
            execution_status=("cancelled" if target_execution_id else None),
            error=None,
            completed=True,
        )

    async def _publish_goal_plan(
        self,
        item: dict[str, Any],
        *,
        consumer: str,
    ) -> None:
        await self._current_goal(item)
        auto_submit_allowed = self._auto_submit_allowed(item)
        self.dispatch_store.update(
            str(item["id"]),
            consumer=consumer,
            status="ready_to_submit" if auto_submit_allowed else "awaiting_dispatch",
            error=None,
        )

    async def _publish_scenario_plan(
        self,
        item: dict[str, Any],
        *,
        consumer: str,
    ) -> None:
        self.dispatch_store.update(
            str(item["id"]),
            consumer=consumer,
            status=(
                "ready_to_submit"
                if self._auto_submit_allowed(item)
                else "awaiting_dispatch"
            ),
            error=None,
        )

    async def _plan(
        self,
        item: dict[str, Any],
        *,
        consumer: str,
    ) -> None:
        if self.config.defer_planning_until_group_idle:
            overview = await self._request(
                "GET",
                (
                    f"{self.config.gm_api_base}/api/v1/groups/"
                    f"{quote(str(item['group_key']), safe='')}/"
                    "processing-overview"
                ),
            )
            if int(overview.get("pendingTotal") or 0) > 0:
                self.dispatch_store.update(
                    str(item["id"]),
                    consumer=consumer,
                    status="received",
                    error="waiting for group message processing to become idle",
                    next_attempt_seconds=(
                        self.config.planning_idle_retry_seconds
                    ),
                )
                self.metrics["plansDeferredForGroupActivity"] += 1
                return
        agent_task = await self._current_agent_task(item)
        current_status = str(agent_task.get("status") or "")
        if current_status in AGENT_TASK_TERMINAL_STATUSES:
            self.dispatch_store.update(
                str(item["id"]),
                consumer=consumer,
                status=(
                    "cancelled"
                    if current_status in {"cancelled", "canceled"}
                    else "completed"
                    if current_status == "completed"
                    else "blocked"
                ),
                error=f"agent task is already {current_status}",
                completed=True,
            )
            return
        try:
            result = await self._request(
                "POST",
                (
                    f"{self.config.gm_api_base}/api/v1/groups/"
                    f"{quote(str(item['group_key']), safe='')}/"
                    "task-decompositions"
                ),
                json={
                    "agentTaskId": item["agent_task_id"],
                    "persist": True,
                    "validateRemote": self.config.validate_remote,
                    "forceMock": False,
                },
            )
        except DispatcherHTTPError as exc:
            if exc.status_code == 409 and _is_planning_blocked(exc.body):
                blocked = {
                    "_dispatcher_plan_status": "blocked",
                    "error": _planning_error(exc.body),
                    "validation": _planning_validation(exc.body),
                }
                self.dispatch_store.update(
                    str(item["id"]),
                    consumer=consumer,
                    status="plan_ready",
                    plan=blocked,
                    error=blocked["error"],
                )
                return
            raise
        graph = result.get("graph")
        digest = str(result.get("graph_sha256") or "")
        if not isinstance(graph, dict) or not graph.get("id") or not digest:
            raise DispatcherHTTPError(
                "task decomposition response is missing graph/graph_sha256",
                body=result,
                retryable=False,
            )
        calculated = hashlib.sha256(
            json.dumps(
                graph,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        if digest != calculated:
            raise DispatcherHTTPError(
                "task decomposition graph sha256 mismatch",
                body={
                    "declared": digest,
                    "calculated": calculated,
                },
                retryable=False,
            )
        result["_dispatcher_plan_status"] = "planned"
        self.dispatch_store.update(
            str(item["id"]),
            consumer=consumer,
            status="plan_ready",
            plan=result,
            graph_sha256=digest,
            idempotency_key=_submission_key(
                str(item["agent_task_id"]),
                digest,
                str(item.get("source_revision") or "task-0"),
            ),
            error=None,
        )
        self.metrics["plansCreated"] += 1

    async def _publish_plan(
        self,
        item: dict[str, Any],
        *,
        consumer: str,
    ) -> None:
        await self._current_agent_task(item)
        plan = item.get("plan") or {}
        plan_status = str(
            plan.get("_dispatcher_plan_status") or "planned"
        )
        auto_submit_allowed = self._auto_submit_allowed(item)
        if plan_status == "blocked":
            event = {
                "schemaVersion": "1.0",
                "eventId": f"{item['id']}:plan-blocked",
                "groupKey": item["group_key"],
                "agentTaskId": item["agent_task_id"],
                "status": "blocked",
                "dispatchReady": False,
                "error": plan.get("error") or item.get("last_error"),
                "validation": plan.get("validation") or {},
                "metadata": {"dispatchId": item["id"]},
            }
        else:
            graph = plan.get("graph") or {}
            digest = str(
                plan.get("graph_sha256")
                or item.get("graph_sha256")
                or ""
            )
            event = {
                "schemaVersion": "1.0",
                "eventId": f"{item['id']}:plan:{digest[:16]}",
                "groupKey": item["group_key"],
                "agentTaskId": item["agent_task_id"],
                "status": "planned",
                "planId": f"plan_{digest[:24]}",
                "planVersion": int(
                    (graph.get("metadata") or {}).get("plan_version") or 1
                ),
                "graphId": graph.get("id"),
                "graphSha256": digest,
                "graphUri": plan.get("graph_path"),
                "planningMode": plan.get("planning_mode"),
                "planningStrategy": plan.get("planning_strategy"),
                "validation": plan.get("validation") or {},
                "dispatchReady": auto_submit_allowed,
                "metadata": {
                    "dispatchId": item["id"],
                    "sourceRevision": item.get("source_revision"),
                    "assignments": plan.get("assignments") or [],
                    "plannerMeta": plan.get("planner_meta") or {},
                },
            }
        try:
            await self._request(
                "POST",
                (
                    f"{self.config.gm_api_base}/api/v1/groups/"
                    f"{quote(str(item['group_key']), safe='')}/agent-tasks/"
                    f"{quote(str(item['agent_task_id']), safe='')}/"
                    "plan-events"
                ),
                json=event,
            )
        except DispatcherHTTPError as exc:
            if (
                exc.status_code == 409
                and _error_detail(exc.body) == "stale_agent_task_revision"
            ):
                raise StaleDispatchError(
                    "agent task revision changed before plan publication"
                ) from exc
            raise
        current = self.dispatch_store.get(str(item["id"])) or item
        if plan_status == "blocked":
            next_status = "blocked"
            completed = True
        elif (
            str(current.get("event_type"))
            == "gm.agent-task.dispatch-requested"
            and current.get("plan")
            and auto_submit_allowed
        ):
            next_status = "ready_to_submit"
            completed = False
        else:
            next_status = "awaiting_dispatch"
            completed = False
        self.dispatch_store.update(
            str(item["id"]),
            consumer=consumer,
            status=next_status,
            error=(
                str(plan.get("error") or "")
                if plan_status == "blocked"
                else None
            ),
            completed=completed,
        )

    def _auto_submit_allowed(self, item: dict[str, Any]) -> bool:
        """Keep WebUI simulation Agents in plan-only mode by default.

        Simulator member profiles describe capabilities but do not provide real
        runtime bindings. Submitting those nodes makes the execution core fall
        back to unavailable Hermes/MultiCA backends and produces misleading
        failure messages. Real IM groups and explicit dispatcher events retain
        the configured auto-submit behavior.
        """
        if not self.config.auto_submit:
            return False
        payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
        if _is_scenario_dispatch(item):
            policy = (
                payload.get("dispatchPolicy")
                if isinstance(payload.get("dispatchPolicy"), dict)
                else {}
            )
            return bool(policy.get("autoSubmit", True))
        group = payload.get("group") if isinstance(payload.get("group"), dict) else {}
        return str(group.get("platform") or "") != "gm-chat-simulator"

    async def _submit(
        self,
        item: dict[str, Any],
        *,
        consumer: str,
    ) -> None:
        if _is_goal_dispatch(item):
            await self._current_goal(item)
        elif not _is_scenario_dispatch(item):
            current_task = await self._current_agent_task(item)
            current_status = str(current_task.get("status") or "")
            if current_status in {"cancelled", "canceled", "rejected"}:
                self.dispatch_store.update(
                    str(item["id"]),
                    consumer=consumer,
                    status="cancelled",
                    error=f"submission suppressed: agent task is {current_status}",
                    completed=True,
                )
                return
        plan = item.get("plan") or {}
        graph = plan.get("graph")
        if not isinstance(graph, dict):
            raise DispatcherHTTPError(
                "ready_to_submit record has no graph",
                retryable=False,
            )
        idempotency_key = str(
            item.get("idempotency_key")
            or _submission_key(
                str(item["agent_task_id"]),
                str(item.get("graph_sha256") or ""),
                str(item.get("source_revision") or "task-0"),
            )
        )
        planner_meta = (
            plan.get("planner_meta")
            if isinstance(plan.get("planner_meta"), dict)
            else {}
        )
        replaces_execution_id = str(
            planner_meta.get("replaces_execution_id") or ""
        ).strip()
        if replaces_execution_id:
            # The execution core has cancel/create lifecycle operations but no
            # in-place DAG amendment API.  Cancel the superseded execution only
            # after the replacement graph is fully compiled and validated.
            await self._request(
                "POST",
                (
                    f"{self.config.execution_api_base}/api/tasks/"
                    f"{quote(replaces_execution_id, safe='')}/cancel"
                ),
            )
            self.dispatch_store.supersede_execution(
                replaces_execution_id,
                replacement_dispatch_id=str(item["id"]),
            )
        result = await self._request(
            "POST",
            f"{self.config.execution_api_base}/api/tasks",
            headers={"Idempotency-Key": idempotency_key},
            json={
                "graphs": [graph],
                "idempotencyKey": idempotency_key,
                "source": {
                    "system": "gmagent",
                    "groupKey": item["group_key"],
                    "agentTaskId": (
                        None
                        if _is_goal_dispatch(item) or _is_scenario_dispatch(item)
                        else item["agent_task_id"]
                    ),
                    "goalId": _goal_id(item),
                    "commandId": _goal_command_id(item),
                    "scenarioRunId": _scenario_run_id(item),
                    "dispatchId": item["id"],
                    "graphSha256": item.get("graph_sha256"),
                },
            },
        )
        task_ids = result.get("task_ids") or result.get("taskIds") or []
        if not task_ids:
            raise DispatcherHTTPError(
                "execution core returned no task ids",
                body=result,
                retryable=False,
            )
        execution_id = str(task_ids[0])
        queued_result = {"idempotencyKey": idempotency_key}
        if not _is_scenario_dispatch(item):
            queued_result["duplicateSubmission"] = bool(result.get("duplicate"))
        await self._post_task_event(
            item,
            execution_id=execution_id,
            status="queued",
            result=queued_result,
        )
        self.dispatch_store.update(
            str(item["id"]),
            consumer=consumer,
            status="queued",
            idempotency_key=idempotency_key,
            execution_id=execution_id,
            execution_status="queued",
            next_attempt_seconds=self.config.execution_poll_seconds,
            error=None,
        )
        self.metrics["submissionsCreated"] += 1

    async def _poll_execution(
        self,
        item: dict[str, Any],
        *,
        consumer: str,
    ) -> None:
        execution_id = str(item.get("execution_id") or "")
        if not execution_id:
            raise DispatcherHTTPError(
                "execution polling record has no execution_id",
                retryable=False,
            )
        if _is_goal_dispatch(item):
            await self._current_goal(item)
        elif not _is_scenario_dispatch(item):
            agent_task = await self._current_agent_task(item)
            if str(agent_task.get("status") or "") in {
                "cancelled",
                "canceled",
            }:
                await self._request(
                    "POST",
                    (
                        f"{self.config.execution_api_base}/api/tasks/"
                        f"{quote(execution_id, safe='')}/cancel"
                    ),
                )
        body = await self._request(
            "GET",
            (
                f"{self.config.execution_api_base}/api/tasks/"
                f"{quote(execution_id, safe='')}"
            ),
        )
        self.metrics["executionPolls"] += 1
        execution_status = _execution_status(body)
        progress = _execution_progress(body)
        result = _execution_result(body)
        error = _execution_error(body)
        node_results = execution_node_results(body)
        if _is_scenario_dispatch(item):
            # MAOS exposes incrementally changing node snapshots while a DAG is
            # running.  Publishing those snapshots with a stable outbox dedupe
            # key can either leak partial reports or trip enqueue_once when the
            # same node later has different content.  Project only the terminal
            # immutable snapshot.
            if execution_status in {"completed", "failed", "cancelled", "blocked"}:
                self._project_scenario_outputs(
                    item,
                    body=body,
                    execution_id=execution_id,
                )
            # A running snapshot is polled repeatedly. Its occurredAt changes,
            # while the durable outbox key intentionally does not; re-enqueueing
            # therefore violates enqueue_once. Scenario state only needs the
            # lifecycle transition here and the immutable terminal snapshot.
            if (
                execution_status != str(item.get("execution_status") or "")
                or execution_status in {"completed", "failed", "cancelled", "blocked"}
            ):
                await self._post_task_event(
                    item,
                    execution_id=execution_id,
                    status=execution_status,
                    progress=progress,
                    result=result,
                    error=error,
                    node_results=node_results,
                )
        if execution_status in {"completed", "failed", "cancelled", "blocked"}:
            if not _is_scenario_dispatch(item):
                await self._post_task_event(
                    item,
                    execution_id=execution_id,
                    status=execution_status,
                    progress=progress,
                    result=result,
                    error=error,
                )
            self.dispatch_store.update(
                str(item["id"]),
                consumer=consumer,
                status=execution_status,
                execution_status=execution_status,
                error=error,
                completed=True,
            )
            self.metrics["terminalExecutions"] += 1
            return
        normalized = "running" if execution_status == "running" else "queued"
        if (
            not _is_scenario_dispatch(item)
            and normalized != str(item.get("execution_status") or "")
        ):
            await self._post_task_event(
                item,
                execution_id=execution_id,
                status=normalized,
                progress=progress,
                result=result,
            )
        self.dispatch_store.update(
            str(item["id"]),
            consumer=consumer,
            status=normalized,
            execution_status=normalized,
            next_attempt_seconds=self.config.execution_poll_seconds,
            error=None,
        )

    async def _current_agent_task(
        self,
        item: dict[str, Any],
    ) -> dict[str, Any]:
        state = await self._request(
            "GET",
            (
                f"{self.config.gm_api_base}/api/v1/groups/"
                f"{quote(str(item['group_key']), safe='')}/state"
            ),
        )
        tasks = state.get("agentTasks") or state.get("agent_tasks") or []
        task = next(
            (
                candidate
                for candidate in tasks
                if str(candidate.get("id") or "")
                == str(item["agent_task_id"])
            ),
            None,
        )
        if task is None:
            raise DispatcherHTTPError(
                f"agent task no longer exists: {item['agent_task_id']}",
                status_code=404,
                retryable=False,
            )
        expected_revision = str(item.get("source_revision") or "task-0")
        current_revision = agent_task_revision(task)
        if expected_revision != current_revision:
            raise StaleDispatchError(
                "agent task revision changed from "
                f"{expected_revision} to {current_revision}"
            )
        return task

    async def _current_goal(
        self,
        item: dict[str, Any],
    ) -> dict[str, Any]:
        state = await self._request(
            "GET",
            (
                f"{self.config.gm_api_base}/api/v1/groups/"
                f"{quote(str(item['group_key']), safe='')}/state"
            ),
        )
        goal_id = _goal_id(item)
        command_id = _goal_command_id(item)
        goals = state.get("goalTracks") or state.get("goal_tracks") or []
        goal = next(
            (
                candidate
                for candidate in goals
                if str(candidate.get("id") or "") == goal_id
            ),
            None,
        )
        if goal is None:
            raise DispatcherHTTPError(
                f"goal no longer exists: {goal_id}",
                status_code=404,
                retryable=False,
            )
        binding = goal.get("execution_binding") if isinstance(goal.get("execution_binding"), dict) else {}
        active_command = str(
            binding.get("command_id")
            or goal.get("last_execution_command_id")
            or ""
        )
        if active_command != command_id:
            raise StaleDispatchError(
                f"goal command changed from {command_id} to {active_command or 'none'}"
            )
        expected_revision = str(item.get("source_revision") or "goal-r0-g0")
        current_revision = (
            f"goal-r{int(binding.get('goal_revision') or goal.get('revision') or 0)}"
            f"-g{int(binding.get('generation') or goal.get('execution_generation') or 0)}"
        )
        if expected_revision != current_revision:
            raise StaleDispatchError(
                "goal revision changed from "
                f"{expected_revision} to {current_revision}"
            )
        return goal

    async def _post_task_event(
        self,
        item: dict[str, Any],
        *,
        execution_id: str,
        status: str,
        progress: float | None = None,
        result: dict[str, Any] | None = None,
        error: str | None = None,
        node_results: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if _is_scenario_dispatch(item):
            return await self._post_scenario_execution_event(
                item,
                execution_id=execution_id,
                status=status,
                progress=progress,
                result=result,
                error=error,
                node_results=node_results or {},
            )
        if _is_goal_dispatch(item):
            return await self._request(
                "POST",
                f"{self.config.gm_api_base}/api/v1/goal-events",
                json={
                    "schemaVersion": "1.0",
                    "eventId": f"{item['id']}:execution:{execution_id}:{status}",
                    "groupKey": item["group_key"],
                    "goalId": _goal_id(item),
                    "commandId": _goal_command_id(item),
                    "executionId": execution_id,
                    "status": status,
                    "progress": progress,
                    "result": result,
                    "error": error,
                    "actor": "task-execution-dispatcher",
                    "metadata": {
                        "dispatchId": item["id"],
                        "graphSha256": item.get("graph_sha256"),
                        "sourceRevision": item.get("source_revision"),
                    },
                },
            )
        return await self._request(
            "POST",
            f"{self.config.gm_api_base}/api/v1/task-events",
            json={
                "schemaVersion": "1.0",
                "eventId": (
                    f"{item['id']}:execution:{execution_id}:{status}"
                ),
                "groupKey": item["group_key"],
                "agentTaskId": item["agent_task_id"],
                "executionId": execution_id,
                "status": status,
                "progress": progress,
                "result": result,
                "error": error,
                "actor": "task-execution-dispatcher",
                "metadata": {
                    "dispatchId": item["id"],
                    "graphSha256": item.get("graph_sha256"),
                    "sourceRevision": item.get("source_revision"),
                },
            },
        )

    async def _post_scenario_execution_event(
        self,
        item: dict[str, Any],
        *,
        execution_id: str,
        status: str,
        progress: float | None,
        result: dict[str, Any] | None,
        error: str | None,
        node_results: dict[str, Any],
    ) -> dict[str, Any]:
        payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
        scenario_run = (
            payload.get("scenarioRun")
            if isinstance(payload.get("scenarioRun"), dict)
            else {}
        )
        group = payload.get("group") if isinstance(payload.get("group"), dict) else {}
        run_id = _scenario_run_id(item)
        result_digest = hashlib.sha256(json.dumps(
            {
                "nodeResults": node_results,
                "result": result,
                "error": error,
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        ).encode("utf-8")).hexdigest()[:16]
        event_id = (
            f"{item['id']}:execution:{execution_id}:{status}:{result_digest}"
        )
        terminal = status in {"completed", "failed", "cancelled", "blocked"}
        event_payload = {
            "schemaVersion": "1.0",
            "eventId": event_id,
            "group": group,
            "scenarioRunId": run_id,
            "executionId": execution_id,
            "status": status,
            "progress": progress,
            "result": result,
            "nodeResults": node_results,
            "error": error if terminal else None,
            "actor": "task-execution-dispatcher",
            "occurredAt": _now(),
            "metadata": {
                "dispatchId": item["id"],
                "graphSha256": item.get("graph_sha256"),
                "sourceRevision": item.get("source_revision"),
                "replacesExecutionId": str(
                    (
                        payload.get("control")
                        if isinstance(payload.get("control"), dict)
                        else {}
                    ).get("replacesExecutionId")
                    or ""
                ) or None,
            },
        }
        emitted_ids = [self.integration_store.enqueue_once(
            str(item["group_key"]),
            "memory",
            "gm.scenario.execution.observed",
            event_payload,
            dedupe_key=f"scenario-execution-status:{event_id}",
        )]
        if status == "queued":
            graph = (item.get("plan") or {}).get("graph") or {}
            project = (
                scenario_run.get("project")
                if isinstance(scenario_run.get("project"), dict)
                else {}
            )
            project_name = str(project.get("name") or "指定项目")
            for participant in _scenario_participants(graph):
                participant_id = str(participant["id"])
                participant_name = str(participant["name"])
                acknowledgement = {
                    "schemaVersion": "1.0",
                    "group": group,
                    "mode": "group_message",
                    "content": (
                        f"{participant_name}：收到，正在汇总{project_name}在指定时间段内的"
                        "工作进展。"
                    ),
                    "actor": {
                        "id": participant_id,
                        "displayName": participant_name,
                        "actorType": "agent",
                    },
                    "synthetic": True,
                    "source": "execution_status",
                    "sourceExecutionId": execution_id,
                    "sourceScenarioRunId": run_id,
                    "sourceNodeId": participant["node_id"],
                    "executionStatus": "queued",
                    "reasonCodes": ["scenario_started", "execution_status_projection"],
                    "metadata": {
                        "synthetic": True,
                        "source": "execution_status",
                        "dispatchId": item["id"],
                    },
                }
                emitted_ids.append(self.integration_store.enqueue_once(
                    str(item["group_key"]),
                    "im",
                    "gm.collaboration.requested",
                    acknowledgement,
                    dedupe_key=(
                        f"scenario-agent-ack:{run_id}:{execution_id}:"
                        f"{participant_id}:queued"
                    ),
                ))
        elif terminal:
            status_text = {
                "failed": "执行失败",
                "blocked": "执行受阻",
                "cancelled": "已取消",
            }.get(status)
            if status_text:
                detail = str(error or "未提供具体原因").strip()
                terminal_message = {
                    "schemaVersion": "1.0",
                    "group": group,
                    "mode": "group_message",
                    "content": f"本次{_scenario_title(scenario_run)}{status_text}：{detail}",
                    "actor": {
                        "id": "gm-system",
                        "displayName": "GM",
                        "actorType": "system",
                    },
                    "synthetic": True,
                    "source": "execution_status",
                    "sourceExecutionId": execution_id,
                    "sourceScenarioRunId": run_id,
                    "executionStatus": status,
                    "reasonCodes": [
                        "scenario_terminal_status",
                        f"scenario_{status}",
                    ],
                    "metadata": {
                        "synthetic": True,
                        "source": "execution_status",
                        "dispatchId": item["id"],
                    },
                }
                emitted_ids.append(self.integration_store.enqueue_once(
                    str(item["group_key"]),
                    "im",
                    "gm.collaboration.requested",
                    terminal_message,
                    dedupe_key=(
                        f"scenario-terminal-status:{run_id}:{execution_id}:{status}"
                    ),
                ))
        event_payload["metadata"]["emittedOutboxIds"] = emitted_ids
        callback_result: dict[str, Any] | None = None
        if self.config.scenario_callback_enabled and run_id:
            callback_result = await self._request(
                "POST",
                (
                    f"{self.config.scenario_api_base}/api/v1/scenario-runs/"
                    f"{quote(str(run_id), safe='')}/execution-events"
                ),
                json=event_payload,
                headers=self._scenario_headers(),
            )
            self.metrics["scenarioCallbacks"] += 1
        return {
            "duplicate": False,
            "eventId": event_id,
            "emittedOutboxIds": emitted_ids,
            "scenarioCallback": callback_result,
        }

    def _project_scenario_outputs(
        self,
        item: dict[str, Any],
        *,
        body: dict[str, Any],
        execution_id: str,
    ) -> list[str]:
        """Project newly completed scenario node outputs into group messages."""

        plan = item.get("plan") if isinstance(item.get("plan"), dict) else {}
        graph = plan.get("graph") if isinstance(plan.get("graph"), dict) else {}
        graph_input = graph.get("input") if isinstance(graph.get("input"), dict) else {}
        parameters = (
            graph_input.get("parameters")
            if isinstance(graph_input.get("parameters"), dict)
            else {}
        )
        presentation_mode = str(
            parameters.get("presentationMode") or "individual_then_summary"
        )
        publish_summary = bool(parameters.get("publishSummary", True))
        approval_mode = str(parameters.get("approvalMode") or "none")
        if approval_mode != "none":
            return []
        min_chars = _bounded_int(
            parameters.get("reportMinChars"),
            default=60,
            low=1,
            high=2_000,
        )
        max_chars = _bounded_int(
            parameters.get("reportMaxChars"),
            default=300,
            low=20,
            high=2_000,
        )
        min_chars = min(min_chars, max_chars)
        results = execution_node_results(body)
        if not results:
            return []
        payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
        group = copy.deepcopy(payload.get("group")) if isinstance(payload.get("group"), dict) else {}
        scenario_run = payload.get("scenarioRun") if isinstance(payload.get("scenarioRun"), dict) else {}
        group.setdefault("originConversationId", group.get("groupKey"))
        group.setdefault("sourceMessageId", scenario_run.get("sourceMessageId"))
        run_id = _scenario_run_id(item)
        emitted: list[str] = []

        if presentation_mode == "individual_then_summary":
            for participant in _scenario_participants(graph):
                node_id = str(participant["node_id"])
                if node_id not in results:
                    continue
                report = extract_natural_report(
                    results[node_id],
                    min_chars=min_chars,
                    max_chars=max_chars,
                )
                if report is None:
                    continue
                participant_id = str(participant["id"])
                participant_name = str(participant["name"])
                failed = report["status"] == "failed"
                message_payload = {
                    "schemaVersion": "1.0",
                    "group": group,
                    "mode": "group_message",
                    "content": (
                        f"{participant_name} 未能完成本次晨会汇报：{report['content']}"
                        if failed
                        else f"{participant_name}：{report['content']}"
                    ),
                    "actor": (
                        {
                            "id": "gm-system",
                            "displayName": "GM",
                            "actorType": "system",
                        }
                        if failed
                        else {
                            "id": participant_id,
                            "displayName": participant_name,
                            "actorType": "agent",
                        }
                    ),
                    "synthetic": failed,
                    "agentGenerated": not failed,
                    "projected": True,
                    "source": "execution_result",
                    "sourceExecutionId": execution_id,
                    "sourceScenarioRunId": run_id,
                    "sourceNodeId": node_id,
                    "reportStatus": report["status"],
                    "evidenceRefs": report["evidenceRefs"],
                    "signals": report["signals"],
                    "qualityStatus": report["qualityStatus"],
                    "qualityIssues": report["qualityIssues"],
                    "metadata": {
                        "synthetic": failed,
                        "source": "execution_result",
                        "dispatchId": item["id"],
                        "originalChars": report["originalChars"],
                        "publishedChars": report["publishedChars"],
                        "contentTruncated": report["contentTruncated"],
                        "lengthBelowMinimum": report["lengthBelowMinimum"],
                        "qualityStatus": report["qualityStatus"],
                        "qualityIssues": report["qualityIssues"],
                    },
                }
                emitted.append(self.integration_store.enqueue_once(
                    str(item["group_key"]),
                    "im",
                    "gm.collaboration.requested",
                    message_payload,
                    dedupe_key=(
                        f"scenario-agent-report:{run_id}:{execution_id}:{node_id}"
                    ),
                ))

        if publish_summary and "synthesize" in results:
            summary = extract_summary_markdown(results["synthesize"])
            if summary:
                coordinator = _scenario_synthesis_agent(graph)
                coordinator_name = coordinator["name"]
                summary_payload = {
                    "schemaVersion": "1.0",
                    "group": group,
                    "mode": "group_message",
                    "content": f"{coordinator_name}：\n{summary}",
                    "actor": {
                        "id": coordinator["id"],
                        "displayName": coordinator_name,
                        "actorType": "agent",
                    },
                    "synthetic": False,
                    "agentGenerated": True,
                    "projected": True,
                    "source": "execution_result",
                    "sourceExecutionId": execution_id,
                    "sourceScenarioRunId": run_id,
                    "sourceNodeId": "synthesize",
                    "reportStatus": "summary",
                    "metadata": {
                        "synthetic": False,
                        "source": "execution_result",
                        "dispatchId": item["id"],
                        "presentationMode": presentation_mode,
                    },
                }
                emitted.append(self.integration_store.enqueue_once(
                    str(item["group_key"]),
                    "im",
                    "gm.collaboration.requested",
                    summary_payload,
                    dedupe_key=(
                        f"scenario-summary:{run_id}:{execution_id}:synthesize"
                    ),
                ))
        return emitted

    async def _handle_failure(
        self,
        item: dict[str, Any],
        *,
        consumer: str,
        exc: Exception,
    ) -> None:
        if isinstance(exc, StaleDispatchError):
            if item.get("execution_id"):
                with suppress(Exception):
                    await self._request(
                        "POST",
                        (
                            f"{self.config.execution_api_base}/api/tasks/"
                            f"{quote(str(item['execution_id']), safe='')}/"
                            "cancel"
                        ),
                    )
            self.dispatch_store.update(
                str(item["id"]),
                consumer=consumer,
                status="cancelled",
                error=str(exc)[:2000],
                completed=True,
            )
            return
        retryable = not isinstance(exc, DispatcherHTTPError) or exc.retryable
        attempts = int(item.get("attempts") or 0)
        retry_after = min(
            self.config.retry_max_seconds,
            self.config.retry_base_seconds * (2 ** attempts),
        )
        error = f"{type(exc).__name__}: {exc}"[:2000]
        max_attempts = self.config.max_attempts if retryable else 1
        updated = self.dispatch_store.retry(
            str(item["id"]),
            consumer=consumer,
            error=error,
            retry_after_seconds=retry_after,
            max_attempts=max_attempts,
        )
        if updated["status"] == "failed":
            self.metrics["failures"] += 1
            if item.get("execution_id"):
                with suppress(Exception):
                    await self._post_task_event(
                        item,
                        execution_id=str(item["execution_id"]),
                        status="failed",
                        error=error,
                    )
            else:
                with suppress(Exception):
                    if _is_goal_dispatch(item) or _is_scenario_dispatch(item):
                        await self._post_task_event(
                            item,
                            execution_id=f"dispatcher-failed-{item['id']}",
                            status="failed",
                            error=error,
                        )
                    else:
                        await self._publish_terminal_planning_failure(item, error)
        else:
            self.metrics["retries"] += 1

    async def _publish_terminal_planning_failure(
        self,
        item: dict[str, Any],
        error: str,
    ) -> None:
        await self._request(
            "POST",
            (
                f"{self.config.gm_api_base}/api/v1/groups/"
                f"{quote(str(item['group_key']), safe='')}/agent-tasks/"
                f"{quote(str(item['agent_task_id']), safe='')}/plan-events"
            ),
            json={
                "schemaVersion": "1.0",
                "eventId": f"{item['id']}:dispatcher-failed",
                "groupKey": item["group_key"],
                "agentTaskId": item["agent_task_id"],
                "status": "blocked",
                "dispatchReady": False,
                "error": error,
                "metadata": {
                    "dispatchId": item["id"],
                    "terminalDispatcherFailure": True,
                },
            },
        )

    async def _request(
        self,
        method: str,
        url: str,
        **kwargs: Any,
    ) -> dict[str, Any]:
        if self._client is None:
            raise RuntimeError("dispatcher HTTP client is not started")
        target = (
            "gmagent"
            if url.startswith(self.config.gm_api_base)
            else "execution-core"
        )
        started = time.perf_counter()
        status_code = 502
        try:
            response = await self._client.request(method, url, **kwargs)
            status_code = response.status_code
        except httpx.HTTPError as exc:
            log_request(target, method, url, status_code, int((time.perf_counter() - started) * 1000), error=type(exc).__name__)
            raise DispatcherHTTPError(
                f"{method} {url} failed: {type(exc).__name__}: {exc}",
            ) from exc
        log_request(target, method, url, status_code, int((time.perf_counter() - started) * 1000))
        try:
            body = response.json()
        except ValueError:
            body = {"raw": response.text[:2000]}
        if response.status_code >= 400:
            raise DispatcherHTTPError(
                f"{method} {url} returned HTTP {response.status_code}",
                status_code=response.status_code,
                body=body,
                retryable=(
                    response.status_code >= 500
                    or response.status_code in {408, 409, 425, 429}
                ),
            )
        if not isinstance(body, dict):
            raise DispatcherHTTPError(
                f"{method} {url} returned a non-object JSON response",
                body=body,
                retryable=False,
            )
        return body

    def _scenario_headers(self) -> dict[str, str]:
        token = str(self.config.scenario_api_bearer_token or "").strip()
        return {"Authorization": f"Bearer {token}"} if token else {}

    def health(self) -> dict[str, Any]:
        active = sum(1 for task in self._tasks if not task.done())
        return {
            "ok": (
                active == len(self._tasks)
                and bool(self._tasks)
                and self.last_error is None
            ),
            "service": "gm-task-execution-dispatcher",
            "instanceId": self.instance_id,
            "startedAt": self.started_at,
            "activeLoops": active,
            "expectedLoops": (
                self.config.worker_count + 1 if self._tasks else 0
            ),
            "lastError": self.last_error,
            "metrics": dict(self.metrics),
            "configuration": {
                "workerCount": self.config.worker_count,
                "autoSubmit": self.config.auto_submit,
                "validateRemote": self.config.validate_remote,
                "gmApiBase": self.config.gm_api_base,
                "executionApiBase": self.config.execution_api_base,
                "scenarioApiBase": self.config.scenario_api_base,
                "scenarioCallbackEnabled": self.config.scenario_callback_enabled,
                "deferPlanningUntilGroupIdle": (
                    self.config.defer_planning_until_group_idle
                ),
                "planningIdleRetrySeconds": (
                    self.config.planning_idle_retry_seconds
                ),
            },
        }


def _is_goal_dispatch(item: dict[str, Any]) -> bool:
    return str(item.get("event_type") or "").startswith("gm.goal-execution.")


def _is_scenario_dispatch(item: dict[str, Any]) -> bool:
    return str(item.get("event_type") or "") in {
        SCENARIO_EXECUTION_EVENT,
        SCENARIO_EXECUTION_REVISION_EVENT,
        SCENARIO_EXECUTION_CANCEL_EVENT,
    }


def _is_scenario_control_dispatch(item: dict[str, Any]) -> bool:
    return str(item.get("event_type") or "") == SCENARIO_EXECUTION_CANCEL_EVENT


def _is_goal_control_dispatch(item: dict[str, Any]) -> bool:
    payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
    command = payload.get("command") if isinstance(payload.get("command"), dict) else {}
    return str(command.get("command_type") or "") in {
        "cancel_execution",
        "suspend_execution",
    }


def _goal_id(item: dict[str, Any]) -> str:
    payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
    command = payload.get("command") if isinstance(payload.get("command"), dict) else {}
    return str(payload.get("goalId") or command.get("goal_id") or "")


def _goal_command_id(item: dict[str, Any]) -> str:
    payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
    command = payload.get("command") if isinstance(payload.get("command"), dict) else {}
    return str(command.get("id") or "")


def _scenario_run_id(item: dict[str, Any]) -> str | None:
    if not _is_scenario_dispatch(item):
        return None
    payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
    run = payload.get("scenarioRun") if isinstance(payload.get("scenarioRun"), dict) else {}
    return str(run.get("id") or "") or None


def _scenario_title(run: dict[str, Any]) -> str:
    return {
        "meeting.daily_standup": "晨会",
        "report.daily_project_status": "项目日报",
        "report.weekly_project_status": "项目周报",
    }.get(str(run.get("scenarioType") or ""), "特殊场景任务")


def _scenario_participants(graph: dict[str, Any]) -> list[dict[str, str]]:
    metadata = graph.get("metadata") if isinstance(graph.get("metadata"), dict) else {}
    mapping = metadata.get("participant_node_ids")
    if not isinstance(mapping, dict):
        return []
    nodes = {
        str(node.get("id")): node
        for node in graph.get("nodes") or []
        if isinstance(node, dict) and node.get("id")
    }
    participants: list[dict[str, str]] = []
    for participant_id, node_id in sorted(mapping.items(), key=lambda item: str(item[0])):
        node = nodes.get(str(node_id)) or {}
        node_metadata = (
            node.get("metadata") if isinstance(node.get("metadata"), dict) else {}
        )
        participants.append({
            "id": str(participant_id),
            "name": str(
                node_metadata.get("gmagent_member_name")
                or node.get("label")
                or participant_id
            ),
            "node_id": str(node_id),
        })
    return participants


def _scenario_synthesis_agent(graph: dict[str, Any]) -> dict[str, str]:
    synthesis = next(
        (
            node
            for node in graph.get("nodes") or []
            if isinstance(node, dict) and node.get("id") == "synthesize"
        ),
        {},
    )
    metadata = (
        synthesis.get("metadata")
        if isinstance(synthesis.get("metadata"), dict)
        else {}
    )
    return {
        "id": str(metadata.get("gmagent_member_id") or "scenario-coordinator"),
        "name": str(metadata.get("gmagent_member_name") or "CoordinatorAgent"),
    }


def _bounded_int(value: Any, *, default: int, low: int, high: int) -> int:
    try:
        resolved = int(value)
    except (TypeError, ValueError):
        resolved = default
    return max(low, min(resolved, high))


def _submission_key(
    agent_task_id: str,
    graph_sha256: str,
    source_revision: str,
) -> str:
    return f"gm:{agent_task_id}:{source_revision}:{graph_sha256}"


def _is_planning_blocked(body: Any) -> bool:
    detail = body.get("detail") if isinstance(body, dict) else None
    return (
        isinstance(detail, dict)
        and detail.get("code") == "task_planning_blocked"
    )


def _planning_error(body: Any) -> str:
    detail = body.get("detail") if isinstance(body, dict) else {}
    issues = detail.get("issues") if isinstance(detail, dict) else None
    if isinstance(issues, list) and issues:
        return "; ".join(str(issue) for issue in issues)[:2000]
    return "task planning was blocked"


def _planning_validation(body: Any) -> dict[str, Any]:
    detail = body.get("detail") if isinstance(body, dict) else {}
    if not isinstance(detail, dict):
        return {}
    return {
        "issues": detail.get("issues") or [],
        "plannerMeta": detail.get("plannerMeta") or {},
    }


def _error_detail(body: Any) -> str:
    if not isinstance(body, dict):
        return ""
    detail = body.get("detail")
    return detail if isinstance(detail, str) else ""


def _execution_status(body: dict[str, Any]) -> str:
    candidates = [
        body.get("status"),
        (body.get("task") or {}).get("status")
        if isinstance(body.get("task"), dict)
        else None,
        (body.get("state") or {}).get("workflow_status")
        if isinstance(body.get("state"), dict)
        else None,
        (body.get("result") or {}).get("status")
        if isinstance(body.get("result"), dict)
        else None,
    ]
    raw = next(
        (str(value).strip().lower() for value in candidates if value),
        "running",
    )
    if raw in {"completed", "complete", "succeeded", "success"}:
        return "completed"
    if raw in {"failed", "error", "terminated", "timed_out", "timeout"}:
        return "failed"
    if raw in {"cancelled", "canceled"}:
        return "cancelled"
    if raw in {"blocked"}:
        return "blocked"
    if raw in {"queued", "pending", "submitted", "starting"}:
        return "queued"
    return "running"


def _execution_progress(body: dict[str, Any]) -> float | None:
    value = body.get("progress")
    if isinstance(value, (int, float)):
        return max(0.0, min(1.0, float(value)))
    state = body.get("state") if isinstance(body.get("state"), dict) else {}
    node_statuses = state.get("node_statuses")
    if not isinstance(node_statuses, dict) or not node_statuses:
        return None
    terminal = {
        "completed",
        "failed",
        "cancelled",
        "canceled",
        "skipped",
    }
    done = sum(
        1
        for status in node_statuses.values()
        if str(status).lower() in terminal
    )
    return done / len(node_statuses)


def _execution_result(body: dict[str, Any]) -> dict[str, Any]:
    result = body.get("result")
    if isinstance(result, dict):
        return result
    return {
        key: body[key]
        for key in ("task_id", "graph_id", "graph_name", "status")
        if key in body
    }


def _execution_error(body: dict[str, Any]) -> str | None:
    candidates = [
        body.get("error"),
        (body.get("result") or {}).get("error")
        if isinstance(body.get("result"), dict)
        else None,
        (body.get("state") or {}).get("error")
        if isinstance(body.get("state"), dict)
        else None,
    ]
    return next((str(value) for value in candidates if value), None)


__all__ = [
    "DISPATCH_EVENT_TYPES",
    "DispatcherHTTPError",
    "StaleDispatchError",
    "TaskDispatcherConfig",
    "TaskExecutionDispatcher",
]
