from __future__ import annotations

import copy
import hashlib
import json
import threading
from datetime import datetime
from typing import Any

from .binder import bind_daily_standup
from .compiler import (
    compile_status_collection_plan,
    revise_status_collection_plan,
)
from .contracts import (
    AmendScenarioRunRequest,
    ApprovalDecisionRequest,
    CancelScenarioRunRequest,
    ExtendScenarioDeadlineRequest,
    ParticipantResultRequest,
    PublishResultRequest,
    ScenarioExecutionEventRequest,
    ScenarioOutboxCommand,
    ScenarioParticipant,
    ScenarioRun,
    StartScenarioRunRequest,
    StartScenarioRunResponse,
    SynthesisResultRequest,
    utc_now,
)
from .errors import (
    ScenarioAuthorizationError,
    ScenarioConflictError,
    ScenarioStateError,
)
from .execution import ScenarioExecutionBridge
from .registry import ScenarioRegistry
from .management import ScenarioDefinitionManager
from .reporting import extract_natural_report, extract_summary_markdown
from .store import ScenarioStore


_TERMINAL_RUN_STATUSES = {
    "completed",
    "partial_completed",
    "blocked",
    "failed",
    "cancelled",
    "rejected",
}
_TERMINAL_PARTICIPANT_STATUSES = {
    "reported",
    "no_activity",
    "failed",
    "timed_out",
    "skipped",
}
_SUCCESSFUL_PARTICIPANT_STATUSES = {"reported", "no_activity"}


class ScenarioService:
    """Standalone phase-one scenario state machine.

    The service emits durable commands but deliberately does not import or call
    the intent engine, TaskStateStore, or the existing dispatcher.
    """

    def __init__(
        self,
        *,
        store: ScenarioStore | None = None,
        registry: ScenarioRegistry | None = None,
        definition_manager: ScenarioDefinitionManager | None = None,
        execution_bridge: ScenarioExecutionBridge | None = None,
    ) -> None:
        self.store = store or ScenarioStore()
        self.registry = registry or ScenarioRegistry()
        self.definition_manager = definition_manager or ScenarioDefinitionManager(
            store=self.store,
            registry=self.registry,
        )
        self.execution_bridge = execution_bridge
        self._lock = threading.RLock()
        self.metrics = {
            "runsStarted": 0,
            "executionEventsApplied": 0,
            "executionEventDuplicates": 0,
            "terminalExecutions": 0,
            "approvedPublications": 0,
        }

    def start(self, request: StartScenarioRunRequest) -> StartScenarioRunResponse:
        with self._lock:
            idempotency_key = request.idempotency_key or (
                f"{request.tenant_id}:{request.group_key}:{request.source_message_id}:"
                f"{request.scenario_type}:{request.action}"
            )
            request_sha = _request_sha256(request)
            existing = self.store.get_run_by_idempotency(idempotency_key)
            if existing is not None:
                if existing.request_sha256 != request_sha:
                    raise ScenarioConflictError(
                        "idempotency key was already used with a different request",
                    )
                commands = self.store.list_commands(
                    run_id=existing.id,
                    event_type="gm.scenario.agent-report.requested",
                    limit=500,
                )
                dispatch_id, execution_plan = self._dispatch_execution(existing)
                return StartScenarioRunResponse(
                    duplicate=True,
                    run=existing,
                    emittedCommandIds=[item.id for item in commands],
                    executionDispatchOutboxId=dispatch_id,
                    executionPlan=execution_plan,
                )

            definition = self.definition_manager.match(
                request.scenario_type,
                tenant_id=request.tenant_id,
                group_key=request.group_key,
                selection_key=(
                    request.idempotency_key
                    or request.source_message_id
                    or request.event_id
                ),
            )
            request = _apply_definition_defaults(request, definition.defaults)
            bound = bind_daily_standup(request, definition)
            run_id = _stable_id("scenario_run", idempotency_key)
            parameters = request.parameters.model_dump(mode="json", by_alias=True)
            plan = compile_status_collection_plan(
                run_id=run_id,
                group_key=request.group_key,
                definition=definition,
                parameters=parameters,
                participants=bound.participants,
                coordinator_agent_id=bound.coordinator_agent_id,
                report_deadline=bound.report_deadline.isoformat(),
            )
            now = request.occurred_at
            run = ScenarioRun(
                id=run_id,
                idempotencyKey=idempotency_key,
                requestSha256=request_sha,
                eventId=request.event_id,
                tenantId=request.tenant_id,
                groupKey=request.group_key,
                sourceMessageId=request.source_message_id,
                requester=request.requester,
                scenarioType=request.scenario_type,
                sopId=definition.id,
                sopVersion=definition.version,
                sopSha256=definition.sha256,
                status="collecting",
                parameters=request.parameters,
                participants=bound.participants,
                excludedMembers=bound.excluded_members,
                coordinatorAgentId=bound.coordinator_agent_id,
                reportDeadline=bound.report_deadline,
                minimumSuccessRatio=request.parameters.minimum_success_ratio,
                approvalMode=request.parameters.approval_mode,
                triggerSource=request.trigger_source,
                scheduleId=request.schedule_id,
                scheduledFor=request.scheduled_for,
                plan=plan,
                createdAt=now,
                updatedAt=now,
            )
            commands = [
                self._report_command(run, participant)
                for participant in run.participants
            ]
            try:
                self.store.create_run(run, commands)
            except ScenarioConflictError:
                raced = self.store.get_run_by_idempotency(idempotency_key)
                if raced is None or raced.request_sha256 != request_sha:
                    raise
                commands = self.store.list_commands(
                    run_id=raced.id,
                    event_type="gm.scenario.agent-report.requested",
                    limit=500,
                )
                dispatch_id, execution_plan = self._dispatch_execution(raced)
                return StartScenarioRunResponse(
                    duplicate=True,
                    run=raced,
                    emittedCommandIds=[item.id for item in commands],
                    executionDispatchOutboxId=dispatch_id,
                    executionPlan=execution_plan,
                )
            dispatch_id, execution_plan = self._dispatch_execution(run)
            self.metrics["runsStarted"] += 1
            return StartScenarioRunResponse(
                duplicate=False,
                run=run,
                emittedCommandIds=[item.id for item in commands],
                executionDispatchOutboxId=dispatch_id,
                executionPlan=execution_plan,
            )

    def dispatch_execution(self, run_id: str) -> tuple[str, Any]:
        """Idempotently publish an existing run to the durable dispatcher."""

        with self._lock:
            run = self.store.require_run(run_id)
            if self.execution_bridge is None:
                raise ScenarioStateError("scenario execution bridge is not configured")
            return self.execution_bridge.dispatch(run)

    def _dispatch_execution(self, run: ScenarioRun) -> tuple[str | None, Any | None]:
        if self.execution_bridge is None:
            return None, None
        return self.execution_bridge.dispatch(run)

    def record_execution_event(
        self,
        run_id: str,
        event: ScenarioExecutionEventRequest,
    ) -> tuple[ScenarioRun, bool]:
        """Project one durable execution snapshot back into Scenario state."""

        with self._lock:
            if event.scenario_run_id != run_id:
                raise ScenarioConflictError(
                    "execution event scenarioRunId does not match the request path",
                )
            run = self.store.require_run(run_id)
            if self.store.execution_event_exists(event.event_id):
                self.metrics["executionEventDuplicates"] += 1
                return run, True
            if event.execution_id in run.superseded_execution_ids:
                return run, False
            replacement_of = str(
                event.metadata.get("replacesExecutionId") or ""
            ).strip()
            is_replacement = bool(
                run.execution_id
                and replacement_of == run.execution_id
                and event.execution_id != run.execution_id
            )
            if run.status == "cancelled" and event.status != "cancelled":
                return run, False
            if run.execution_id and run.execution_id != event.execution_id and not is_replacement:
                raise ScenarioConflictError(
                    "scenario run is already bound to another execution",
                )
            if (
                run.execution_status in {"completed", "failed", "cancelled", "blocked"}
                and event.status not in {"completed", "failed", "cancelled", "blocked"}
            ):
                return run, False

            previous_revision = run.revision
            if is_replacement:
                run.superseded_execution_ids = list(dict.fromkeys([
                    *run.superseded_execution_ids,
                    str(run.execution_id),
                ]))
                for participant in run.participants:
                    participant.status = "pending"
                    participant.report = None
                    participant.error = None
                    participant.responded_at = None
                run.summary_markdown = None
                run.followup_suggestions = []
                run.completion_mode = None
                run.blocking_reason = None
                run.execution_started_at = None
                run.execution_completed_at = None
            run.execution_id = event.execution_id
            run.execution_status = event.status
            run.execution_progress = event.progress
            run.execution_dispatch_id = str(
                event.metadata.get("dispatchId") or run.execution_dispatch_id or ""
            ) or None
            run.execution_started_at = run.execution_started_at or event.occurred_at
            run.last_execution_event_id = event.event_id
            run.last_execution_event_at = event.occurred_at

            _apply_execution_node_results(run, event)
            commands = _apply_execution_run_status(self, run, event)
            if event.status in {"completed", "failed", "cancelled", "blocked"}:
                run.execution_completed_at = event.occurred_at
                if run.execution_progress is None and event.status == "completed":
                    run.execution_progress = 1.0
            elif run.execution_progress is None:
                terminal_count = sum(
                    item.status in _TERMINAL_PARTICIPANT_STATUSES
                    for item in run.participants
                )
                run.execution_progress = terminal_count / max(1, len(run.participants))

            _touch(run, event.occurred_at)
            stored = self.store.save_execution_event(
                run,
                event,
                expected_revision=previous_revision,
                commands=commands,
            )
            if not stored:
                self.metrics["executionEventDuplicates"] += 1
                return self.store.require_run(run_id), True
            self.metrics["executionEventsApplied"] += 1
            if event.status in {"completed", "failed", "cancelled", "blocked"}:
                self.metrics["terminalExecutions"] += 1
            return run, False

    def record_participant_result(
        self,
        run_id: str,
        result: ParticipantResultRequest,
    ) -> ScenarioRun:
        with self._lock:
            run = self.store.require_run(run_id)
            participant = _participant(run, result.participant_id)
            expected_command = self._report_command(run, participant)
            if result.command_id != expected_command.id:
                raise ScenarioConflictError(
                    "participant result references an unexpected command id",
                )
            if participant.status in _TERMINAL_PARTICIPANT_STATUSES:
                if _same_participant_result(participant, result):
                    return run
                raise ScenarioConflictError(
                    f"participant {result.participant_id} already has a terminal result",
                )
            self._require_status(run, {"collecting"})

            previous_revision = run.revision
            participant.status = result.status
            participant.report = (
                result.report.model_dump(mode="json", by_alias=True)
                if result.report is not None
                else None
            )
            participant.error = result.error
            participant.responded_at = result.occurred_at
            commands = self._advance_collection(run, occurred_at=result.occurred_at)
            _touch(run, result.occurred_at)
            self.store.save_run(
                run,
                expected_revision=previous_revision,
                commands=commands,
            )
            self.store.acknowledge_command(result.command_id, acknowledged_at=result.occurred_at)
            return run

    def sweep(
        self,
        run_id: str,
        *,
        now: datetime | None = None,
        force: bool = False,
    ) -> ScenarioRun:
        with self._lock:
            current = now or utc_now()
            run = self.store.require_run(run_id)
            self._require_status(run, {"collecting"})
            if not force and current < run.report_deadline:
                raise ScenarioStateError("report deadline has not elapsed")
            previous_revision = run.revision
            for participant in run.participants:
                if participant.status == "pending":
                    participant.status = "timed_out"
                    participant.error = "report_deadline_elapsed"
                    participant.responded_at = current
            commands = self._advance_collection(run, occurred_at=current)
            _touch(run, current)
            self.store.save_run(
                run,
                expected_revision=previous_revision,
                commands=commands,
            )
            return run

    def record_synthesis_result(
        self,
        run_id: str,
        result: SynthesisResultRequest,
    ) -> ScenarioRun:
        with self._lock:
            run = self.store.require_run(run_id)
            expected = self._synthesis_command(run)
            if result.command_id != expected.id:
                raise ScenarioConflictError("unexpected synthesis command id")
            if run.status in {
                "awaiting_approval",
                "publishing",
                "completed",
                "partial_completed",
                "rejected",
            }:
                if (
                    run.summary_markdown == result.summary_markdown
                    and run.followup_suggestions == result.followup_suggestions
                ):
                    return run
                raise ScenarioConflictError("scenario run already has a synthesis result")
            self._require_status(run, {"synthesizing"})
            previous_revision = run.revision
            run.summary_markdown = result.summary_markdown
            run.followup_suggestions = list(dict.fromkeys(result.followup_suggestions))
            commands: list[ScenarioOutboxCommand] = []
            if run.approval_mode == "before_publish":
                run.status = "awaiting_approval"
                commands.append(self._approval_command(run))
            elif run.parameters.publish_summary:
                run.status = "publishing"
                commands.append(self._publish_command(run))
            else:
                run.status = (
                    "partial_completed"
                    if run.completion_mode == "partial"
                    else "completed"
                )
            _touch(run, result.occurred_at)
            self.store.save_run(
                run,
                expected_revision=previous_revision,
                commands=commands,
            )
            self.store.acknowledge_command(result.command_id, acknowledged_at=result.occurred_at)
            return run

    def record_approval_decision(
        self,
        run_id: str,
        request: ApprovalDecisionRequest,
    ) -> ScenarioRun:
        with self._lock:
            run = self.store.require_run(run_id)
            self._authorize_control(run, request.actor)
            expected = self._approval_command(run)
            if request.command_id != expected.id:
                raise ScenarioConflictError("unexpected approval command id")
            if run.approval_decision is not None:
                if run.approval_decision == request.decision:
                    if (
                        request.decision == "approve"
                        and run.status == "publishing"
                        and self.execution_bridge is not None
                    ):
                        return self._complete_approved_publication(
                            run,
                            occurred_at=request.occurred_at,
                        )
                    return run
                raise ScenarioConflictError("scenario publication already has a decision")
            self._require_status(run, {"awaiting_approval"})
            previous_revision = run.revision
            run.approval_decision = request.decision
            run.approved_by = request.actor.id
            run.approval_reason = request.reason
            commands: list[ScenarioOutboxCommand] = []
            if request.decision == "reject":
                run.status = "rejected"
                run.blocking_reason = request.reason
            elif self.execution_bridge is not None:
                run.status = "publishing"
            elif run.parameters.publish_summary:
                run.status = "publishing"
                commands.append(self._publish_command(run))
            else:
                run.status = (
                    "partial_completed"
                    if run.completion_mode == "partial"
                    else "completed"
                )
            _touch(run, request.occurred_at)
            self.store.save_run(
                run,
                expected_revision=previous_revision,
                commands=commands,
            )
            self.store.acknowledge_command(
                request.command_id,
                acknowledged_at=request.occurred_at,
            )
            if request.decision == "approve" and self.execution_bridge is not None:
                return self._complete_approved_publication(
                    run,
                    occurred_at=request.occurred_at,
                )
            return run

    def _complete_approved_publication(
        self,
        run: ScenarioRun,
        *,
        occurred_at: datetime,
    ) -> ScenarioRun:
        if self.execution_bridge is None:
            return run
        outbox_ids = self.execution_bridge.publish_approved(run)
        previous_revision = run.revision
        run.publication_outbox_ids = list(dict.fromkeys([
            *run.publication_outbox_ids,
            *outbox_ids,
        ]))
        run.status = (
            "partial_completed"
            if run.completion_mode == "partial"
            else "completed"
        )
        run.blocking_reason = None
        _touch(run, occurred_at)
        self.store.save_run(run, expected_revision=previous_revision)
        self.metrics["approvedPublications"] += 1
        return run

    def amend(
        self,
        run_id: str,
        request: AmendScenarioRunRequest,
    ) -> ScenarioRun:
        with self._lock:
            run = self.store.require_run(run_id)
            self._authorize_control(run, request.actor)
            self._require_status(run, {"collecting"})
            if run.revision != request.expected_revision:
                raise ScenarioConflictError(
                    f"expected run revision {request.expected_revision}, got {run.revision}",
                )
            previous_revision = run.revision
            changed: dict[str, Any] = {}
            if "minimum_success_ratio" in request.model_fields_set:
                assert request.minimum_success_ratio is not None
                run.minimum_success_ratio = request.minimum_success_ratio
                run.parameters.minimum_success_ratio = request.minimum_success_ratio
                changed["minimumSuccessRatio"] = request.minimum_success_ratio
            if "presentation_mode" in request.model_fields_set:
                assert request.presentation_mode is not None
                run.parameters.presentation_mode = request.presentation_mode
                changed["presentationMode"] = request.presentation_mode
            if "publish_summary" in request.model_fields_set:
                assert request.publish_summary is not None
                run.parameters.publish_summary = request.publish_summary
                changed["publishSummary"] = request.publish_summary
            if "approval_mode" in request.model_fields_set:
                assert request.approval_mode is not None
                run.approval_mode = request.approval_mode
                run.parameters.approval_mode = request.approval_mode
                changed["approvalMode"] = request.approval_mode
            run.plan = revise_status_collection_plan(
                run.plan,
                parameters=run.parameters.model_dump(mode="json", by_alias=True),
                plan_revision=previous_revision + 1,
            )
            command = self._command(
                run,
                event_type="gm.scenario.run.amended",
                stage_key=f"amend:{request.event_id}",
                payload={
                    "eventId": request.event_id,
                    "expectedRevision": request.expected_revision,
                    "changes": changed,
                    "reason": request.reason,
                    "actor": request.actor.model_dump(mode="json", by_alias=True),
                    "planId": run.plan.id,
                    "graphSha256": run.plan.graph_sha256,
                },
                created_at=request.occurred_at,
            )
            _touch(run, request.occurred_at)
            self.store.save_run(
                run,
                expected_revision=previous_revision,
                commands=[command],
            )
            if self.execution_bridge is not None:
                self.execution_bridge.revise(
                    run,
                    replaces_execution_id=run.execution_id,
                    reason=request.reason,
                    action="amend",
                )
            return run

    def record_publish_result(
        self,
        run_id: str,
        result: PublishResultRequest,
    ) -> ScenarioRun:
        with self._lock:
            run = self.store.require_run(run_id)
            expected = self._publish_command(run)
            if result.command_id != expected.id:
                raise ScenarioConflictError("unexpected publish command id")
            if run.status in {"completed", "partial_completed", "failed"}:
                if result.success and run.external_message_ids == result.external_message_ids:
                    return run
                if not result.success and run.blocking_reason == result.error:
                    return run
                raise ScenarioConflictError("scenario run already has a publish result")
            self._require_status(run, {"publishing"})
            previous_revision = run.revision
            if result.success:
                run.external_message_ids = list(dict.fromkeys(result.external_message_ids))
                run.status = (
                    "partial_completed"
                    if run.completion_mode == "partial"
                    else "completed"
                )
            else:
                run.status = "failed"
                run.blocking_reason = result.error
            _touch(run, result.occurred_at)
            self.store.save_run(run, expected_revision=previous_revision)
            self.store.acknowledge_command(result.command_id, acknowledged_at=result.occurred_at)
            return run

    def extend_deadline(
        self,
        run_id: str,
        request: ExtendScenarioDeadlineRequest,
    ) -> ScenarioRun:
        with self._lock:
            run = self.store.require_run(run_id)
            self._authorize_control(run, request.actor)
            self._require_status(run, {"collecting"})
            if request.report_deadline <= run.report_deadline:
                raise ScenarioStateError("new report deadline must extend the current deadline")
            previous_revision = run.revision
            run.report_deadline = request.report_deadline
            run.plan = revise_status_collection_plan(
                run.plan,
                parameters=run.parameters.model_dump(mode="json", by_alias=True),
                plan_revision=previous_revision + 1,
                report_deadline=request.report_deadline.isoformat(),
            )
            command = self._command(
                run,
                event_type="gm.scenario.deadline-extended",
                stage_key=f"deadline-r{previous_revision + 1}",
                payload={
                    "eventId": request.event_id,
                    "reportDeadline": request.report_deadline.isoformat(),
                    "reason": request.reason,
                    "actor": request.actor.model_dump(mode="json", by_alias=True),
                    "planId": run.plan.id,
                    "graphSha256": run.plan.graph_sha256,
                },
                created_at=request.occurred_at,
            )
            _touch(run, request.occurred_at)
            self.store.save_run(
                run,
                expected_revision=previous_revision,
                commands=[command],
            )
            if self.execution_bridge is not None:
                self.execution_bridge.revise(
                    run,
                    replaces_execution_id=run.execution_id,
                    reason=request.reason,
                    action="extend_deadline",
                )
            return run

    def cancel(
        self,
        run_id: str,
        request: CancelScenarioRunRequest,
    ) -> ScenarioRun:
        with self._lock:
            run = self.store.require_run(run_id)
            self._authorize_control(run, request.actor)
            if run.status == "cancelled":
                if self.execution_bridge is not None:
                    self.execution_bridge.cancel(
                        run,
                        event_id=request.event_id,
                        reason=request.reason,
                        actor=request.actor.model_dump(mode="json", by_alias=True),
                    )
                return run
            if run.status in _TERMINAL_RUN_STATUSES:
                raise ScenarioStateError(f"cannot cancel terminal run in status {run.status}")
            previous_revision = run.revision
            run.status = "cancelled"
            run.blocking_reason = request.reason
            command = self._command(
                run,
                event_type="gm.scenario.run.cancel-requested",
                stage_key=f"cancel:{request.event_id}",
                payload={
                    "eventId": request.event_id,
                    "reason": request.reason,
                    "actor": request.actor.model_dump(mode="json", by_alias=True),
                },
                created_at=request.occurred_at,
            )
            _touch(run, request.occurred_at)
            self.store.save_run(
                run,
                expected_revision=previous_revision,
                commands=[command],
            )
            if self.execution_bridge is not None:
                self.execution_bridge.cancel(
                    run,
                    event_id=request.event_id,
                    reason=request.reason,
                    actor=request.actor.model_dump(mode="json", by_alias=True),
                )
            return run

    def _advance_collection(
        self,
        run: ScenarioRun,
        *,
        occurred_at: datetime,
    ) -> list[ScenarioOutboxCommand]:
        if not all(
            item.status in _TERMINAL_PARTICIPANT_STATUSES
            for item in run.participants
        ):
            return []
        successful = [
            item
            for item in run.participants
            if item.status in _SUCCESSFUL_PARTICIPANT_STATUSES
        ]
        ratio = len(successful) / len(run.participants)
        if ratio < run.minimum_success_ratio:
            run.status = "blocked"
            run.completion_mode = "partial"
            run.blocking_reason = (
                f"participant success ratio {ratio:.3f} is below required "
                f"{run.minimum_success_ratio:.3f}"
            )
            return []
        run.status = "synthesizing"
        run.completion_mode = (
            "full" if len(successful) == len(run.participants) else "partial"
        )
        return [self._synthesis_command(run, created_at=occurred_at)]

    def _report_command(
        self,
        run: ScenarioRun,
        participant: ScenarioParticipant,
    ) -> ScenarioOutboxCommand:
        node_id = run.plan.graph["metadata"]["participant_node_ids"][participant.member_id]
        node = next(item for item in run.plan.graph["nodes"] if item["id"] == node_id)
        return self._command(
            run,
            event_type="gm.scenario.agent-report.requested",
            stage_key=f"report:{participant.member_id}",
            payload={
                "groupKey": run.group_key,
                "sourceMessageId": run.source_message_id,
                "scenarioType": run.scenario_type,
                "participant": participant.model_dump(mode="json", by_alias=True),
                "project": run.parameters.project.model_dump(mode="json", by_alias=True),
                "timeWindow": run.parameters.time_window.model_dump(
                    mode="json",
                    by_alias=True,
                ),
                "reportDeadline": run.report_deadline.isoformat(),
                "agent": copy.deepcopy(node["agent"]),
                "prompt": node["prompt"],
                "responseSchema": copy.deepcopy(node["response_schema"]),
            },
            created_at=run.created_at,
        )

    def _synthesis_command(
        self,
        run: ScenarioRun,
        *,
        created_at: datetime | None = None,
    ) -> ScenarioOutboxCommand:
        node = next(item for item in run.plan.graph["nodes"] if item["id"] == "synthesize")
        reports = [
            {
                "participantId": item.member_id,
                "participantName": item.display_name,
                "status": item.status,
                "report": copy.deepcopy(item.report),
                "error": item.error,
            }
            for item in run.participants
        ]
        return self._command(
            run,
            event_type="gm.scenario.synthesis.requested",
            stage_key="synthesis",
            payload={
                "groupKey": run.group_key,
                "scenarioType": run.scenario_type,
                "coordinatorAgentId": run.coordinator_agent_id,
                "agent": copy.deepcopy(node["agent"]),
                "prompt": node["prompt"],
                "reports": reports,
                "completionMode": run.completion_mode,
                "followupTaskPolicy": "require_human_confirmation",
            },
            created_at=created_at or run.updated_at,
        )

    def _publish_command(self, run: ScenarioRun) -> ScenarioOutboxCommand:
        individual_reports = [
            {
                "participantId": item.member_id,
                "participantName": item.display_name,
                "status": item.status,
                "report": copy.deepcopy(item.report),
            }
            for item in run.participants
            if item.status in _SUCCESSFUL_PARTICIPANT_STATUSES
        ]
        return self._command(
            run,
            event_type="gm.scenario.publish.requested",
            stage_key="publish",
            payload={
                "groupKey": run.group_key,
                "sourceMessageId": run.source_message_id,
                "presentationMode": run.parameters.presentation_mode,
                "individualReports": individual_reports,
                "summaryMarkdown": run.summary_markdown,
                "followupSuggestions": run.followup_suggestions,
                "createFollowupTasks": False,
            },
            created_at=run.updated_at,
        )

    def _approval_command(
        self,
        run: ScenarioRun,
        *,
        created_at: datetime | None = None,
    ) -> ScenarioOutboxCommand:
        return self._command(
            run,
            event_type="gm.scenario.approval.requested",
            stage_key="approve_publish",
            payload={
                "groupKey": run.group_key,
                "scenarioType": run.scenario_type,
                "requester": run.requester.model_dump(mode="json", by_alias=True),
                "summaryMarkdown": run.summary_markdown,
                "followupSuggestions": run.followup_suggestions,
                "decisionSchema": {"enum": ["approve", "reject"]},
                "requiredActorType": "human",
            },
            created_at=created_at or run.updated_at,
        )

    def _command(
        self,
        run: ScenarioRun,
        *,
        event_type: str,
        stage_key: str,
        payload: dict[str, Any],
        created_at: datetime,
    ) -> ScenarioOutboxCommand:
        dedupe_key = f"{run.id}:{stage_key}"
        command_id = _stable_id("scenario_cmd", dedupe_key)
        return ScenarioOutboxCommand(
            id=command_id,
            runId=run.id,
            eventType=event_type,
            dedupeKey=dedupe_key,
            payload={
                "schemaVersion": "1.0",
                "commandId": command_id,
                "scenarioRunId": run.id,
                "sopId": run.sop_id,
                "sopVersion": run.sop_version,
                "sopSha256": run.sop_sha256,
                **payload,
            },
            createdAt=created_at,
        )

    @staticmethod
    def _require_status(run: ScenarioRun, allowed: set[str]) -> None:
        if run.status not in allowed:
            raise ScenarioStateError(
                f"scenario run {run.id} is {run.status}; expected one of {sorted(allowed)}",
            )

    @staticmethod
    def _authorize_control(run: ScenarioRun, actor: Any) -> None:
        if actor.actor_type != "human":
            raise ScenarioAuthorizationError(
                "scenario control commands must come from a human",
            )
        if actor.id == run.requester.id or actor.decision_authority:
            return
        raise ScenarioAuthorizationError(
            "actor is not authorized to control this scenario run",
        )


def _participant(run: ScenarioRun, participant_id: str) -> ScenarioParticipant:
    participant = next(
        (item for item in run.participants if item.member_id == participant_id),
        None,
    )
    if participant is None:
        raise ScenarioConflictError(
            f"participant {participant_id} is not in the frozen run roster",
        )
    return participant


def _same_participant_result(
    participant: ScenarioParticipant,
    result: ParticipantResultRequest,
) -> bool:
    report = (
        result.report.model_dump(mode="json", by_alias=True)
        if result.report is not None
        else None
    )
    return (
        participant.status == result.status
        and participant.report == report
        and participant.error == result.error
    )


def _apply_execution_node_results(
    run: ScenarioRun,
    event: ScenarioExecutionEventRequest,
) -> None:
    metadata = run.plan.graph.get("metadata")
    mapping = (
        metadata.get("participant_node_ids")
        if isinstance(metadata, dict)
        else {}
    )
    if not isinstance(mapping, dict):
        mapping = {}
    min_chars = run.parameters.report_min_chars
    max_chars = run.parameters.report_max_chars
    for participant in run.participants:
        node_id = str(mapping.get(participant.member_id) or "")
        if not node_id or node_id not in event.node_results:
            continue
        report = extract_natural_report(
            event.node_results[node_id],
            min_chars=min_chars,
            max_chars=max_chars,
        )
        if report is None:
            if participant.status == "pending":
                participant.status = "failed"
                participant.error = "execution_result_missing_report_content"
                participant.responded_at = event.occurred_at
            continue
        participant.status = report["status"]
        participant.report = {
            "schemaVersion": "1.1",
            "status": report["status"],
            "content": report["content"],
            "evidenceRefs": report["evidenceRefs"],
            "signals": report["signals"],
            "quality": {
                "originalChars": report["originalChars"],
                "publishedChars": report["publishedChars"],
                "contentTruncated": report["contentTruncated"],
                "lengthBelowMinimum": report["lengthBelowMinimum"],
                "status": report["qualityStatus"],
                "issues": report["qualityIssues"],
            },
        }
        participant.error = report["error"]
        participant.responded_at = event.occurred_at

    summary_payload = event.node_results.get("synthesize")
    if summary_payload is not None:
        summary = extract_summary_markdown(summary_payload)
        if summary:
            run.summary_markdown = summary
        candidate = _structured_execution_result(summary_payload)
        suggestions = candidate.get("followupSuggestions")
        if not isinstance(suggestions, list):
            suggestions = candidate.get("followup_suggestions")
        if isinstance(suggestions, list):
            run.followup_suggestions = list(dict.fromkeys(
                str(item).strip()
                for item in suggestions
                if item is not None and str(item).strip()
            ))


def _apply_execution_run_status(
    service: ScenarioService,
    run: ScenarioRun,
    event: ScenarioExecutionEventRequest,
) -> list[ScenarioOutboxCommand]:
    commands: list[ScenarioOutboxCommand] = []
    terminal_execution = event.status in {"completed", "failed", "cancelled", "blocked"}
    if not terminal_execution:
        return commands

    if event.status == "cancelled":
        for participant in run.participants:
            if participant.status == "pending":
                participant.status = "skipped"
                participant.error = "scenario_execution_cancelled"
                participant.responded_at = event.occurred_at
        run.status = "cancelled"
        run.blocking_reason = event.error or run.blocking_reason or "execution cancelled"
        return commands

    for participant in run.participants:
        if participant.status == "pending":
            participant.status = "failed"
            participant.error = event.error or "execution_completed_without_participant_result"
            participant.responded_at = event.occurred_at

    successful = [
        participant
        for participant in run.participants
        if participant.status in _SUCCESSFUL_PARTICIPANT_STATUSES
    ]
    ratio = len(successful) / max(1, len(run.participants))
    run.completion_mode = (
        "full" if len(successful) == len(run.participants) else "partial"
    )

    if event.status in {"failed", "blocked"}:
        run.status = event.status
        run.blocking_reason = event.error or f"execution ended with status {event.status}"
        return commands
    if ratio < run.minimum_success_ratio:
        run.status = "blocked"
        run.blocking_reason = (
            f"participant success ratio {ratio:.3f} is below required "
            f"{run.minimum_success_ratio:.3f}"
        )
        return commands
    if run.parameters.publish_summary and not run.summary_markdown:
        run.status = "blocked"
        run.blocking_reason = "execution completed without a synthesis result"
        return commands
    if run.approval_mode == "before_publish" and run.approval_decision is None:
        run.status = "awaiting_approval"
        commands.append(service._approval_command(run, created_at=event.occurred_at))
        return commands
    run.status = "partial_completed" if run.completion_mode == "partial" else "completed"
    run.blocking_reason = None
    return commands


def _structured_execution_result(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {}
    structured = payload.get("structured_output")
    if isinstance(structured, dict):
        return structured
    result = payload.get("result")
    if isinstance(result, dict):
        return result
    return payload


def _touch(run: ScenarioRun, at: datetime) -> None:
    run.updated_at = at
    run.revision += 1


def _apply_definition_defaults(
    request: StartScenarioRunRequest,
    defaults: dict[str, Any],
) -> StartScenarioRunRequest:
    resolved = request.model_copy(deep=True)
    mappings = {
        "report_timeout_seconds": "reportTimeoutSeconds",
        "minimum_success_ratio": "minimumSuccessRatio",
        "presentation_mode": "presentationMode",
        "report_min_chars": "reportMinChars",
        "report_max_chars": "reportMaxChars",
        "approval_mode": "approvalMode",
    }
    original_fields = request.parameters.model_fields_set
    for field_name, alias in mappings.items():
        if field_name not in original_fields and alias in defaults:
            setattr(resolved.parameters, field_name, defaults[alias])
    return resolved


def _request_sha256(request: StartScenarioRunRequest) -> str:
    payload = request.model_dump(
        mode="json",
        by_alias=True,
        exclude={"idempotency_key", "occurred_at"},
    )
    payload["groupMembers"] = sorted(
        payload.get("groupMembers") or [],
        key=lambda item: str(item.get("id") or ""),
    )
    for member in payload["groupMembers"]:
        if isinstance(member.get("roles"), list):
            member["roles"] = sorted(member["roles"])
    requester = payload.get("requester")
    if isinstance(requester, dict) and isinstance(requester.get("roles"), list):
        requester["roles"] = sorted(requester["roles"])
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _stable_id(prefix: str, value: str) -> str:
    return f"{prefix}_{hashlib.sha256(value.encode('utf-8')).hexdigest()[:24]}"
