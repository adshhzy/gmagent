from __future__ import annotations

import asyncio
import hashlib
import json
import os
import socket
import threading
from datetime import date, datetime, time, timedelta
from typing import Any, Callable
from zoneinfo import ZoneInfo

from .contracts import (
    CreateScenarioScheduleRequest,
    DailyStandupParameters,
    ScenarioRecurrence,
    ScenarioSchedule,
    ScenarioScheduleControlRequest,
    ScenarioTimeWindow,
    StartScenarioRunRequest,
    utc_now,
)
from .errors import (
    ScenarioAuthorizationError,
    ScenarioConflictError,
    ScenarioStateError,
)
from .service import ScenarioService
from .store import ScenarioStore


class ScenarioScheduler:
    """Deterministic daily/weekly scheduler with latest-only misfire handling."""

    def __init__(
        self,
        *,
        service: ScenarioService,
        store: ScenarioStore | None = None,
        member_resolver: Callable[[str, str], list[dict[str, Any]] | None] | None = None,
        instance_id: str | None = None,
        occurrence_lease_seconds: int = 60,
    ) -> None:
        self.service = service
        self.store = store or service.store
        self.member_resolver = member_resolver
        self.instance_id = instance_id or f"{socket.gethostname()}-{os.getpid()}"
        self.occurrence_lease_seconds = max(10, int(occurrence_lease_seconds))
        self._lock = threading.RLock()

    def create(self, request: CreateScenarioScheduleRequest) -> ScenarioSchedule:
        with self._lock:
            idempotency_key = request.idempotency_key or (
                f"{request.tenant_id}:{request.group_key}:"
                f"{request.scenario_type}:{request.event_id}"
            )
            request_sha = _schedule_request_sha(request)
            existing = self.store.get_schedule_by_idempotency(idempotency_key)
            if existing is not None:
                if existing.request_sha256 != request_sha:
                    raise ScenarioConflictError(
                        "schedule idempotency key was used with a different request",
                    )
                return existing
            definition = self.service.definition_manager.match(
                request.scenario_type,
                tenant_id=request.tenant_id,
                group_key=request.group_key,
                selection_key=idempotency_key,
            )
            request = _apply_schedule_defaults(request, definition.defaults)
            _authorize_schedule(request, definition.allowed_roles)
            anchor = request.occurred_at
            if request.starts_at and request.starts_at > anchor:
                anchor = request.starts_at - timedelta(microseconds=1)
            next_fire = next_occurrence(request.recurrence, after=anchor)
            if request.ends_at and next_fire > request.ends_at:
                raise ScenarioStateError("schedule has no occurrence before endsAt")
            schedule = ScenarioSchedule(
                id=_stable_id("scenario_schedule", idempotency_key),
                idempotencyKey=idempotency_key,
                requestSha256=request_sha,
                tenantId=request.tenant_id,
                groupKey=request.group_key,
                requester=request.requester,
                scenarioType=request.scenario_type,
                parameters=request.parameters,
                recurrence=request.recurrence,
                groupMembers=request.group_members,
                status="active",
                nextFireAt=next_fire,
                startsAt=request.starts_at,
                endsAt=request.ends_at,
                createdAt=request.occurred_at,
                updatedAt=request.occurred_at,
            )
            try:
                self.store.create_schedule(schedule)
            except ScenarioConflictError:
                raced = self.store.get_schedule_by_idempotency(idempotency_key)
                if raced is None or raced.request_sha256 != request_sha:
                    raise
                return raced
            return schedule

    def control(
        self,
        schedule_id: str,
        request: ScenarioScheduleControlRequest,
    ) -> ScenarioSchedule:
        with self._lock:
            schedule = self.store.require_schedule(schedule_id)
            _authorize_schedule_control(schedule, request.actor)
            if schedule.revision != request.expected_revision:
                raise ScenarioConflictError(
                    f"expected schedule revision {request.expected_revision}, "
                    f"got {schedule.revision}",
                )
            if schedule.status in {"cancelled", "expired"}:
                if request.action == "cancel" and schedule.status == "cancelled":
                    return schedule
                raise ScenarioStateError(
                    f"cannot {request.action} schedule in status {schedule.status}",
                )
            previous_revision = schedule.revision
            if request.action == "pause":
                if schedule.status == "paused":
                    return schedule
                schedule.status = "paused"
            elif request.action == "resume":
                schedule.status = "active"
                schedule.next_fire_at = next_occurrence(
                    schedule.recurrence,
                    after=request.occurred_at,
                )
            else:
                schedule.status = "cancelled"
                schedule.next_fire_at = None
            schedule.updated_at = request.occurred_at
            schedule.revision += 1
            self.store.save_schedule(schedule, expected_revision=previous_revision)
            return schedule

    def tick(
        self,
        *,
        now: datetime | None = None,
        limit: int = 100,
    ) -> dict[str, object]:
        current = now or utc_now()
        fired: list[dict[str, str]] = []
        claimed_count = 0
        refreshed_member_runs = 0
        with self._lock:
            due = self.store.list_schedules(
                status="active",
                due_at=current,
                limit=limit,
            )
            for schedule in due:
                fire_at = schedule.next_fire_at
                if fire_at is None:
                    continue
                if schedule.ends_at and fire_at > schedule.ends_at:
                    previous_revision = schedule.revision
                    schedule.status = "expired"
                    schedule.next_fire_at = None
                    schedule.updated_at = current
                    schedule.revision += 1
                    self.store.save_schedule(
                        schedule,
                        expected_revision=previous_revision,
                    )
                    continue
                if not self.store.claim_schedule_occurrence(
                    schedule.id,
                    fire_at,
                    owner=self.instance_id,
                    now=current,
                    lease_seconds=self.occurrence_lease_seconds,
                ):
                    continue
                claimed_count += 1
                try:
                    resolved_members = None
                    if self.member_resolver is not None:
                        resolved_members = self.member_resolver(
                            schedule.tenant_id,
                            schedule.group_key,
                        )
                        if resolved_members is not None:
                            refreshed_member_runs += 1
                    request = _run_request_for_schedule(
                        schedule,
                        fire_at=fire_at,
                        occurred_at=current,
                        group_members=resolved_members,
                    )
                    result = self.service.start(request)
                    previous_revision = schedule.revision
                    schedule.last_fire_at = fire_at
                    schedule.last_run_id = result.run.id
                    schedule.next_fire_at = next_occurrence(
                        schedule.recurrence,
                        after=current,
                    )
                    if schedule.ends_at and schedule.next_fire_at > schedule.ends_at:
                        schedule.status = "expired"
                        schedule.next_fire_at = None
                    schedule.updated_at = current
                    schedule.revision += 1
                    self.store.save_schedule(
                        schedule,
                        expected_revision=previous_revision,
                    )
                    self.store.complete_schedule_occurrence(
                        schedule.id,
                        fire_at,
                        owner=self.instance_id,
                        run_id=result.run.id,
                        now=current,
                    )
                    fired.append({
                        "scheduleId": schedule.id,
                        "runId": result.run.id,
                        "scheduledFor": fire_at.isoformat(),
                    })
                except Exception as exc:
                    self.store.fail_schedule_occurrence(
                        schedule.id,
                        fire_at,
                        owner=self.instance_id,
                        error=f"{type(exc).__name__}: {exc}",
                        now=current,
                    )
                    raise
        return {
            "now": current.isoformat(),
            "dueCount": len(due),
            "claimedCount": claimed_count,
            "firedCount": len(fired),
            "refreshedMemberRuns": refreshed_member_runs,
            "fired": fired,
        }


class ScenarioSchedulerRunner:
    """Optional single-process scheduler loop for the standalone service."""

    def __init__(
        self,
        scheduler: ScenarioScheduler,
        *,
        enabled: bool,
        interval_seconds: float = 5.0,
    ) -> None:
        self.scheduler = scheduler
        self.enabled = enabled
        self.interval_seconds = max(0.1, interval_seconds)
        self._task: asyncio.Task[None] | None = None
        self.tick_count = 0
        self.fired_count = 0
        self.last_error: str | None = None
        self.last_tick_at: str | None = None
        self.claimed_count = 0
        self.refreshed_member_runs = 0

    async def start(self) -> None:
        if not self.enabled or self._task is not None:
            return
        self._task = asyncio.create_task(
            self._run(),
            name="gm-scenario-scheduler",
        )

    async def stop(self) -> None:
        task = self._task
        self._task = None
        if task is None:
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    def health(self) -> dict[str, object]:
        return {
            "enabled": self.enabled,
            "running": self._task is not None and not self._task.done(),
            "intervalSeconds": self.interval_seconds,
            "tickCount": self.tick_count,
            "firedCount": self.fired_count,
            "claimedCount": self.claimed_count,
            "refreshedMemberRuns": self.refreshed_member_runs,
            "lastTickAt": self.last_tick_at,
            "lastError": self.last_error,
        }

    async def _run(self) -> None:
        while True:
            current = utc_now()
            try:
                result = self.scheduler.tick(now=current)
                self.tick_count += 1
                self.fired_count += int(result["firedCount"])
                self.claimed_count += int(result["claimedCount"])
                self.refreshed_member_runs += int(result["refreshedMemberRuns"])
                self.last_tick_at = current.isoformat()
                self.last_error = None
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # pragma: no cover - operational safety net
                self.last_error = f"{type(exc).__name__}: {exc}"
            await asyncio.sleep(self.interval_seconds)


def next_occurrence(
    recurrence: ScenarioRecurrence,
    *,
    after: datetime,
) -> datetime:
    if after.tzinfo is None:
        raise ValueError("after must be timezone-aware")
    zone = ZoneInfo(recurrence.timezone_name)
    local_after = after.astimezone(zone)
    hour, minute = (int(part) for part in recurrence.local_time.split(":"))
    for offset in range(0, 371):
        candidate_date = local_after.date() + timedelta(days=offset)
        if recurrence.cadence == "weekly" and candidate_date.weekday() not in (
            recurrence.days_of_week
        ):
            continue
        if recurrence.cadence == "business_daily" and candidate_date.weekday() >= 5:
            continue
        candidate = datetime.combine(
            candidate_date,
            time(hour=hour, minute=minute),
            tzinfo=zone,
        )
        if candidate > local_after:
            return candidate
    raise ScenarioStateError("could not calculate the next schedule occurrence")


def derive_time_window(
    recurrence: ScenarioRecurrence,
    *,
    fire_at: datetime,
) -> ScenarioTimeWindow:
    zone = ZoneInfo(recurrence.timezone_name)
    local_fire = fire_at.astimezone(zone)
    local_day = local_fire.date()
    if recurrence.window_policy == "previous_calendar_day":
        end_date = local_day
        start_date = end_date - timedelta(days=1)
        raw = "previous calendar day"
    elif recurrence.window_policy == "previous_business_day":
        start_date = local_day - timedelta(days=1)
        while start_date.weekday() >= 5:
            start_date -= timedelta(days=1)
        end_date = start_date + timedelta(days=1)
        raw = "previous business day"
    else:
        end_date = local_day - timedelta(days=local_day.weekday())
        start_date = end_date - timedelta(days=7)
        raw = "previous calendar week"
    return ScenarioTimeWindow(
        start=_start_of_day(start_date, zone),
        end=_start_of_day(end_date, zone),
        timezone=recurrence.timezone_name,
        raw=raw,
    )


def _run_request_for_schedule(
    schedule: ScenarioSchedule,
    *,
    fire_at: datetime,
    occurred_at: datetime,
    group_members: list[dict[str, Any]] | None = None,
) -> StartScenarioRunRequest:
    window = derive_time_window(schedule.recurrence, fire_at=fire_at)
    parameters = DailyStandupParameters(
        project=schedule.parameters.project,
        timeWindow=window,
        participantScope=schedule.parameters.participant_scope,
        participantIds=schedule.parameters.participant_ids,
        participantRoles=schedule.parameters.participant_roles,
        excludedParticipantIds=schedule.parameters.excluded_participant_ids,
        reportTimeoutSeconds=schedule.parameters.report_timeout_seconds,
        minimumSuccessRatio=schedule.parameters.minimum_success_ratio,
        presentationMode=schedule.parameters.presentation_mode,
        reportMinChars=schedule.parameters.report_min_chars,
        reportMaxChars=schedule.parameters.report_max_chars,
        coordinatorAgentId=schedule.parameters.coordinator_agent_id,
        publishSummary=schedule.parameters.publish_summary,
        approvalMode=schedule.parameters.approval_mode,
    )
    occurrence_key = fire_at.isoformat()
    return StartScenarioRunRequest(
        eventId=f"{schedule.id}:{occurrence_key}",
        tenantId=schedule.tenant_id,
        groupKey=schedule.group_key,
        sourceMessageId=f"schedule:{schedule.id}:{occurrence_key}",
        requester=schedule.requester,
        scenarioType=schedule.scenario_type,
        parameters=parameters,
        groupMembers=(
            group_members
            if group_members is not None
            else schedule.group_members
        ),
        idempotencyKey=f"schedule:{schedule.id}:{occurrence_key}",
        occurredAt=occurred_at,
        triggerSource="schedule",
        scheduleId=schedule.id,
        scheduledFor=fire_at,
    )


def _authorize_schedule(
    request: CreateScenarioScheduleRequest,
    allowed_roles: list[str],
) -> None:
    actor = request.requester
    if actor.actor_type != "human":
        raise ScenarioAuthorizationError("scenario schedules require a human requester")
    if os.getenv(
        "GM_SPECIAL_SCENARIO_REQUIRE_START_AUTHORITY", "false"
    ).strip().lower() not in {"1", "true", "yes", "on"}:
        return
    if actor.decision_authority or set(actor.roles).intersection(allowed_roles):
        return
    raise ScenarioAuthorizationError("requester lacks authority to create this schedule")


def _authorize_schedule_control(schedule: ScenarioSchedule, actor: object) -> None:
    actor_type = getattr(actor, "actor_type", None)
    actor_id = getattr(actor, "id", None)
    decision_authority = bool(getattr(actor, "decision_authority", False))
    if actor_type != "human":
        raise ScenarioAuthorizationError("schedule control requires a human actor")
    if actor_id == schedule.requester.id or decision_authority:
        return
    raise ScenarioAuthorizationError("actor cannot control this schedule")


def _schedule_request_sha(request: CreateScenarioScheduleRequest) -> str:
    payload = request.model_dump(
        mode="json",
        by_alias=True,
        exclude={"idempotency_key", "occurred_at"},
    )
    payload["groupMembers"] = sorted(
        payload.get("groupMembers") or [],
        key=lambda item: str(item.get("id") or ""),
    )
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _apply_schedule_defaults(
    request: CreateScenarioScheduleRequest,
    defaults: dict[str, object],
) -> CreateScenarioScheduleRequest:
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


def _start_of_day(day: date, zone: ZoneInfo) -> datetime:
    return datetime.combine(day, time.min, tzinfo=zone)


def _stable_id(prefix: str, value: str) -> str:
    return f"{prefix}_{hashlib.sha256(value.encode('utf-8')).hexdigest()[:24]}"
