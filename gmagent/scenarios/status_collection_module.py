from __future__ import annotations

import os
import re
import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from typing import Any, Protocol
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx

from .contracts import (
    CreateScenarioScheduleRequest,
    StartScenarioRunRequest,
)
from .module_runtime import (
    ScenarioClaim,
    ScenarioDecisionProjection,
    ScenarioDispatchContext,
    ScenarioDispatchResult,
    ScenarioInstanceProjection,
    ScenarioModuleDescriptor,
)
from .status_collection_trigger import (
    CompactStatusTriggerInterpreter,
    STATUS_SCENARIO_TYPES,
    detect_status_trigger,
)


_TITLES = {
    "meeting.daily_standup": "项目晨会",
    "report.daily_project_status": "项目日报",
    "report.weekly_project_status": "项目周报",
}
_ALLOWED_START_ROLES = {
    "decision_maker",
    "project_owner",
    "meeting_host",
    "delivery_owner",
}
_WEEKDAY = {
    "一": 0,
    "二": 1,
    "三": 2,
    "四": 3,
    "五": 4,
    "六": 5,
    "日": 6,
    "天": 6,
    "1": 0,
    "2": 1,
    "3": 2,
    "4": 3,
    "5": 4,
    "6": 5,
    "7": 6,
}


class ScenarioCommandError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        detail: Any = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.detail = detail


class ScenarioCommandClient(Protocol):
    def start_run(self, payload: dict[str, Any]) -> dict[str, Any]: ...
    async def start_run_async(self, payload: dict[str, Any]) -> dict[str, Any]: ...
    def create_schedule(self, payload: dict[str, Any]) -> dict[str, Any]: ...
    async def create_schedule_async(
        self,
        payload: dict[str, Any],
    ) -> dict[str, Any]: ...


class HTTPScenarioCommandClient:
    """Small private HTTP adapter; Scenario Service remains the state owner."""

    def __init__(
        self,
        base_url: str | None = None,
        *,
        bearer_token: str | None = None,
        timeout_seconds: float | None = None,
    ) -> None:
        self.base_url = str(
            base_url
            or os.getenv("GM_SCENARIO_API_BASE")
            or "http://127.0.0.1:3050"
        ).rstrip("/")
        self.bearer_token = (
            bearer_token
            if bearer_token is not None
            else os.getenv("GM_SCENARIO_API_BEARER_TOKEN")
        )
        try:
            configured_timeout = float(
                os.getenv("GM_SCENARIO_API_TIMEOUT_SECONDS", "15")
            )
        except ValueError:
            configured_timeout = 15
        self.timeout_seconds = max(
            1.0,
            min(
                configured_timeout
                if timeout_seconds is None
                else timeout_seconds,
                120.0,
            ),
        )

    def start_run(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._post("/api/v1/scenario-runs", payload)

    async def start_run_async(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self._post_async("/api/v1/scenario-runs", payload)

    def create_schedule(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._post("/api/v1/scenario-schedules", payload)

    async def create_schedule_async(
        self,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        return await self._post_async("/api/v1/scenario-schedules", payload)

    def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            with httpx.Client(timeout=self.timeout_seconds) as client:
                response = client.post(
                    f"{self.base_url}{path}",
                    json=payload,
                    headers=self._headers(),
                )
        except httpx.HTTPError as exc:
            raise ScenarioCommandError(f"Scenario Service unavailable: {exc}") from exc
        return self._response(response)

    async def _post_async(
        self,
        path: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        try:
            async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
                response = await client.post(
                    f"{self.base_url}{path}",
                    json=payload,
                    headers=self._headers(),
                )
        except httpx.HTTPError as exc:
            raise ScenarioCommandError(f"Scenario Service unavailable: {exc}") from exc
        return self._response(response)

    def _headers(self) -> dict[str, str]:
        if not str(self.bearer_token or "").strip():
            return {}
        return {"Authorization": f"Bearer {str(self.bearer_token).strip()}"}

    @staticmethod
    def _response(response: httpx.Response) -> dict[str, Any]:
        try:
            body = response.json()
        except ValueError:
            body = {"detail": response.text[:1_000]}
        if response.is_error:
            detail = body.get("detail") if isinstance(body, dict) else body
            raise ScenarioCommandError(
                f"Scenario Service returned HTTP {response.status_code}",
                status_code=response.status_code,
                detail=detail,
            )
        if not isinstance(body, dict):
            raise ScenarioCommandError("Scenario Service returned a non-object body")
        return body


@dataclass(frozen=True)
class ProjectRef:
    id: str
    name: str
    raw: str | None = None


class StatusCollectionScenarioModule:
    """Natural-language pre-intent adapter for one fixed status SOP."""

    def __init__(
        self,
        scenario_type: str,
        command_client: ScenarioCommandClient,
        *,
        trigger_interpreter: CompactStatusTriggerInterpreter | None = None,
    ) -> None:
        if scenario_type not in STATUS_SCENARIO_TYPES:
            raise ValueError(f"unsupported status scenario type: {scenario_type}")
        self.scenario_type = scenario_type
        self.command_client = command_client
        self.trigger_interpreter = (
            trigger_interpreter or CompactStatusTriggerInterpreter()
        )
        self._projections: dict[str, ScenarioInstanceProjection] = {}
        self._descriptor = ScenarioModuleDescriptor(
            scenarioType=scenario_type,
            version="1.0.0",
            title=_TITLES[scenario_type],
            moduleKind="sop",
            triggerMode="pre_intent",
            stateModel="scenario_run",
            capabilities=[
                "natural_language_trigger",
                "deterministic_fast_path",
                "compact_llm_fallback",
                "project_time_resolution",
                "persistent_sop_execution",
            ],
            uiRenderer="status_collection",
        )

    @property
    def descriptor(self) -> ScenarioModuleDescriptor:
        return self._descriptor

    def precheck(
        self,
        context: ScenarioDispatchContext,
    ) -> ScenarioClaim | None:
        if context.requester_type != "human" or context.has_attachments:
            return None
        trigger = detect_status_trigger(context.text, self.scenario_type)
        if not trigger.matched:
            return None
        if trigger.needs_llm:
            return ScenarioClaim(
                scenario_type=self.scenario_type,
                status="candidate",
                action=trigger.action,
                rule_score=trigger.score,
                confidence=trigger.score,
                strength="semantic_candidate",
                reason_codes=trigger.reason_codes,
                evidence_spans=trigger.evidence,
                parameters={},
                requires_llm=True,
                priority=60,
            )
        return self._resolved_claim(
            context,
            action=trigger.action,
            confidence=trigger.score,
            reason_codes=trigger.reason_codes,
            evidence=trigger.evidence,
            priority=80,
        )

    async def refine(
        self,
        context: ScenarioDispatchContext,
        claim: ScenarioClaim,
        *,
        force_mock: bool = False,
    ) -> ScenarioClaim | None:
        if not claim.requires_llm:
            return claim
        projects = _known_projects(context)
        decision = await self.trigger_interpreter.interpret(
            text=context.text,
            candidate_scenario_type=self.scenario_type,
            candidate_action=claim.action,
            known_project_names=[item.name for item in projects],
            timezone_name=_timezone_name(context),
            force_mock=force_mock,
        )
        if decision is None or decision.scenario_type != self.scenario_type:
            return None
        return self._resolved_claim(
            context,
            action=decision.decision,
            confidence=decision.confidence,
            reason_codes=tuple(
                decision.reason_codes or ["compact_status_trigger_match"]
            ),
            evidence=claim.evidence_spans,
            priority=claim.priority,
            project_raw=decision.project_raw,
            time_window_raw=decision.time_window_raw,
            schedule_raw=decision.schedule_raw,
        )

    def handle(
        self,
        context: ScenarioDispatchContext,
        claim: ScenarioClaim,
    ) -> ScenarioDispatchResult:
        if claim.status == "needs_input":
            return self._clarification_result(context, claim)
        blocked = self._local_block_reason(context, claim)
        if blocked is not None:
            return self._blocked_result(context, claim, blocked)
        try:
            body = (
                self.command_client.create_schedule(
                    self._schedule_payload(context, claim)
                )
                if claim.action == "create_schedule"
                else self.command_client.start_run(
                    self._run_payload(context, claim)
                )
            )
        except (ScenarioCommandError, ValueError) as exc:
            return self._blocked_result(context, claim, _error_message(exc))
        return self._success_result(context, claim, body)

    async def handle_async(
        self,
        context: ScenarioDispatchContext,
        claim: ScenarioClaim,
        *,
        force_mock: bool = False,
    ) -> ScenarioDispatchResult:
        del force_mock
        if claim.status == "needs_input":
            return self._clarification_result(context, claim)
        blocked = self._local_block_reason(context, claim)
        if blocked is not None:
            return self._blocked_result(context, claim, blocked)
        try:
            body = (
                await self.command_client.create_schedule_async(
                    self._schedule_payload(context, claim)
                )
                if claim.action == "create_schedule"
                else await self.command_client.start_run_async(
                    self._run_payload(context, claim)
                )
            )
        except (ScenarioCommandError, ValueError) as exc:
            return self._blocked_result(context, claim, _error_message(exc))
        return self._success_result(context, claim, body)

    def project_instance(
        self,
        instance_id: str,
    ) -> ScenarioInstanceProjection | None:
        projection = self._projections.get(instance_id)
        return projection.model_copy(deep=True) if projection is not None else None

    def _resolved_claim(
        self,
        context: ScenarioDispatchContext,
        *,
        action: str,
        confidence: float,
        reason_codes: tuple[str, ...],
        evidence: tuple[str, ...],
        priority: int,
        project_raw: str | None = None,
        time_window_raw: str | None = None,
        schedule_raw: str | None = None,
    ) -> ScenarioClaim:
        project = _resolve_project(context, project_raw=project_raw)
        missing: list[str] = []
        parameters: dict[str, Any] = {}
        if project is None:
            missing.append("project")
        else:
            parameters["project"] = project
        if action == "create_schedule":
            recurrence = _resolve_recurrence(
                context,
                self.scenario_type,
                schedule_raw=schedule_raw,
            )
            if recurrence is None:
                missing.append("schedule")
            else:
                parameters["recurrence"] = recurrence
        else:
            parameters["timeWindow"] = _resolve_time_window(
                context,
                self.scenario_type,
                raw=time_window_raw,
            )
        return ScenarioClaim(
            scenario_type=self.scenario_type,
            status="needs_input" if missing else "ready",
            action=action,
            rule_score=confidence,
            confidence=confidence,
            strength="explicit_action",
            reason_codes=reason_codes,
            evidence_spans=evidence,
            missing_fields=tuple(missing),
            parameters=parameters,
            requires_llm=False,
            priority=priority,
        )

    def _run_payload(
        self,
        context: ScenarioDispatchContext,
        claim: ScenarioClaim,
    ) -> dict[str, Any]:
        project: ProjectRef = claim.parameters["project"]
        event_id = context.event_id or context.message_id
        participant_parameters = _explicit_participant_parameters(context)
        request = StartScenarioRunRequest.model_validate({
            "schemaVersion": "1.0",
            "eventId": event_id,
            "tenantId": context.tenant_id,
            "groupKey": context.origin_group_key,
            "sourceMessageId": context.message_id,
            "requester": _requester(context),
            "scenarioType": self.scenario_type,
            "action": "start",
            "parameters": {
                "project": {
                    "id": project.id,
                    "name": project.name,
                    "raw": project.raw,
                },
                "timeWindow": claim.parameters["timeWindow"],
                **participant_parameters,
                "presentationMode": (
                    "individual_then_summary"
                    if self.scenario_type == "meeting.daily_standup"
                    else "summary_only"
                ),
                "reportTimeoutSeconds": _report_timeout_seconds(),
                "reportMinChars": 60,
                "reportMaxChars": 300,
                "publishSummary": True,
                "approvalMode": "none",
            },
            "groupMembers": _normalize_members(context.group_members),
            "idempotencyKey": (
                f"natural-scenario:{context.tenant_id}:"
                f"{context.origin_group_key}:{context.message_id}:"
                f"{self.scenario_type}:start"
            ),
            "occurredAt": _occurred_at(context).isoformat(),
            "triggerSource": "human",
        })
        return request.model_dump(mode="json", by_alias=True)

    def _schedule_payload(
        self,
        context: ScenarioDispatchContext,
        claim: ScenarioClaim,
    ) -> dict[str, Any]:
        project: ProjectRef = claim.parameters["project"]
        event_id = context.event_id or context.message_id
        participant_parameters = _explicit_participant_parameters(context)
        request = CreateScenarioScheduleRequest.model_validate({
            "schemaVersion": "1.0",
            "eventId": event_id,
            "tenantId": context.tenant_id,
            "groupKey": context.origin_group_key,
            "requester": _requester(context),
            "scenarioType": self.scenario_type,
            "parameters": {
                "project": {
                    "id": project.id,
                    "name": project.name,
                    "raw": project.raw,
                },
                **participant_parameters,
                "presentationMode": "summary_only",
                "reportTimeoutSeconds": _report_timeout_seconds(),
                "reportMinChars": 60,
                "reportMaxChars": 300,
                "publishSummary": True,
                "approvalMode": "none",
            },
            "recurrence": claim.parameters["recurrence"],
            "groupMembers": _normalize_members(context.group_members),
            "idempotencyKey": (
                f"natural-scenario:{context.tenant_id}:"
                f"{context.origin_group_key}:{context.message_id}:"
                f"{self.scenario_type}:schedule"
            ),
            "occurredAt": _occurred_at(context).isoformat(),
        })
        return request.model_dump(mode="json", by_alias=True)

    def _local_block_reason(
        self,
        context: ScenarioDispatchContext,
        claim: ScenarioClaim,
    ) -> str | None:
        require_authority = os.getenv(
            "GM_SPECIAL_SCENARIO_REQUIRE_START_AUTHORITY", "false"
        ).strip().lower() in {"1", "true", "yes", "on"}
        if require_authority and not (
            context.decision_authority
            or _ALLOWED_START_ROLES.intersection(context.requester_roles)
            or _ALLOWED_START_ROLES.intersection(context.requester_permissions)
        ):
            return "当前用户缺少发起该特殊场景所需的项目负责人、会议主持或交付负责人权限"
        project: ProjectRef = claim.parameters["project"]
        if not _eligible_agents(context.group_members, project.id):
            return "当前群没有具备执行后端且有该项目访问权限的 Agent"
        return None

    def _clarification_result(
        self,
        context: ScenarioDispatchContext,
        claim: ScenarioClaim,
    ) -> ScenarioDispatchResult:
        missing_labels = {
            "project": "项目",
            "schedule": "执行周期和时间，例如“每天 9 点”或“每周五 18 点”",
        }
        missing = "、".join(
            missing_labels.get(item, item) for item in claim.missing_fields
        )
        return ScenarioDispatchResult(
            descriptor=self.descriptor,
            projection=ScenarioInstanceProjection(
                scenarioType=self.scenario_type,
                moduleKind="sop",
                moduleVersion=self.descriptor.version,
                phase="trigger_clarification",
                status="needs_input",
                originGroupKey=context.origin_group_key,
                uiRenderer=self.descriptor.ui_renderer,
                attributes={"missingFields": list(claim.missing_fields)},
            ),
            route="special_scenario_status_collection",
            content=(
                f"我已识别到你要{_action_label(claim.action)}"
                f"{_TITLES[self.scenario_type]}，还需要明确：{missing}。"
                "请在一条消息中补充后重新发起。"
            ),
            reason_codes=(*claim.reason_codes, "scenario_parameters_missing"),
            confidence=claim.confidence,
            decision=ScenarioDecisionProjection(
                action="ask_clarification",
                external_action="group_message",
                internal_policy="clarify",
                state_effect="none",
                reason="special scenario parameters are incomplete",
                source="special_scenario_gateway",
            ),
            matched_signal=self.scenario_type,
            prefilter_reason="special_scenario_parameters_missing",
            routing_context={"missingFields": list(claim.missing_fields)},
            outcome="needs_clarification",
        )

    def _blocked_result(
        self,
        context: ScenarioDispatchContext,
        claim: ScenarioClaim,
        reason: str,
    ) -> ScenarioDispatchResult:
        return ScenarioDispatchResult(
            descriptor=self.descriptor,
            projection=ScenarioInstanceProjection(
                scenarioType=self.scenario_type,
                moduleKind="sop",
                moduleVersion=self.descriptor.version,
                phase="trigger_execution",
                status="blocked",
                originGroupKey=context.origin_group_key,
                uiRenderer=self.descriptor.ui_renderer,
                attributes={"reason": reason},
            ),
            route="special_scenario_status_collection",
            content=f"{_TITLES[self.scenario_type]}暂时无法启动：{reason}。",
            reason_codes=(*claim.reason_codes, "scenario_start_blocked"),
            confidence=claim.confidence,
            decision=ScenarioDecisionProjection(
                action="report_blocked",
                external_action="group_message",
                internal_policy="block",
                state_effect="none",
                reason=reason,
                source="special_scenario_gateway",
            ),
            matched_signal=self.scenario_type,
            prefilter_reason="special_scenario_start_blocked",
            routing_context={},
            outcome="blocked",
        )

    def _success_result(
        self,
        context: ScenarioDispatchContext,
        claim: ScenarioClaim,
        body: dict[str, Any],
    ) -> ScenarioDispatchResult:
        if claim.action == "create_schedule":
            instance = body
            instance_id = str(body.get("id") or "")
            status = str(body.get("status") or "active")
            revision = int(body.get("revision") or 1)
            duplicate = False
            dispatch_id = None
            content = (
                f"已创建{_TITLES[self.scenario_type]}计划，"
                f"下一次执行时间为 {body.get('nextFireAt') or '待调度器计算'}。"
            )
        else:
            instance = body.get("run") if isinstance(body.get("run"), dict) else {}
            instance_id = str(instance.get("id") or "")
            status = str(instance.get("status") or "collecting")
            revision = int(instance.get("revision") or 1)
            duplicate = bool(body.get("duplicate"))
            dispatch_id = body.get("executionDispatchOutboxId")
            participants = instance.get("participants") or []
            content = (
                f"{_TITLES[self.scenario_type]}已经发起过，本次返回原运行。"
                if duplicate
                else (
                    f"已发起{_TITLES[self.scenario_type]}，"
                    f"{len(participants)} 个 Agent 的固定 SOP 执行已进入队列。"
                )
            )
        project: ProjectRef = claim.parameters["project"]
        projection = ScenarioInstanceProjection(
            scenarioType=self.scenario_type,
            moduleKind="sop",
            moduleVersion=self.descriptor.version,
            instanceId=instance_id or None,
            rootInstanceId=instance_id or None,
            phase="schedule" if claim.action == "create_schedule" else "execution",
            status=status,
            revision=revision,
            originGroupKey=context.origin_group_key,
            uiRenderer=self.descriptor.ui_renderer,
            attributes={
                "action": claim.action,
                "projectId": project.id,
                "projectName": project.name,
                "duplicate": duplicate,
                "executionDispatchOutboxId": dispatch_id,
            },
        )
        if instance_id:
            self._projections[instance_id] = projection.model_copy(deep=True)
        return ScenarioDispatchResult(
            descriptor=self.descriptor,
            projection=projection,
            route="special_scenario_status_collection",
            content=content,
            reason_codes=(*claim.reason_codes, "scenario_command_accepted"),
            confidence=claim.confidence,
            decision=ScenarioDecisionProjection(
                action=(
                    "create_scenario_schedule"
                    if claim.action == "create_schedule"
                    else "start_scenario_run"
                ),
                external_action="group_message",
                internal_policy="execute",
                state_effect=(
                    "scenario_schedule"
                    if claim.action == "create_schedule"
                    else "scenario_run"
                ),
                reason="special scenario command accepted by Scenario Service",
                source="special_scenario_gateway",
            ),
            matched_signal=self.scenario_type,
            prefilter_reason="special_scenario_command_accepted",
            routing_context={
                "scenarioType": self.scenario_type,
                "scenarioInstanceId": instance_id or None,
                "executionDispatchOutboxId": dispatch_id,
            },
            message_metadata={
                "scenarioType": self.scenario_type,
                "scenarioInstanceId": instance_id or None,
            },
            compatibility_payload={
                "scenarioRunStart": body
                if claim.action == "start"
                else None,
                "scenarioSchedule": body
                if claim.action == "create_schedule"
                else None,
            },
        )


def _requester(context: ScenarioDispatchContext) -> dict[str, Any]:
    roles = list(dict.fromkeys((
        *context.requester_roles,
        *(
            item
            for item in context.requester_permissions
            if item in _ALLOWED_START_ROLES
        ),
    )))
    return {
        "id": context.requester_id,
        "displayName": context.requester_name,
        "actorType": "human",
        "roles": roles,
        "decisionAuthority": context.decision_authority,
    }


def _normalize_members(
    members: tuple[dict[str, Any], ...],
) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for member in members:
        metadata = (
            member.get("metadata")
            if isinstance(member.get("metadata"), dict)
            else {}
        )
        roles = member.get("roles") if isinstance(member.get("roles"), list) else []
        normalized.append({
            "id": str(
                member.get("id")
                or member.get("user_id")
                or member.get("name")
                or ""
            ),
            "displayName": str(
                member.get("displayName")
                or member.get("display_name")
                or member.get("name")
                or member.get("id")
                or ""
            ),
            "actorType": str(
                member.get("actorType")
                or member.get("actor_type")
                or "human"
            ),
            "roles": roles,
            "enabled": bool(member.get("enabled", True)),
            "metadata": metadata,
        })
    return [item for item in normalized if item["id"] and item["displayName"]]


def _explicit_participant_parameters(
    context: ScenarioDispatchContext,
) -> dict[str, Any]:
    mentioned_ids: set[str] = set()
    for key in ("mentionedActorIds", "mentioned_actor_ids", "mentions"):
        values = context.external_context.get(key)
        if isinstance(values, list):
            for value in values:
                if isinstance(value, dict):
                    value = value.get("id") or value.get("actorId")
                normalized = str(value or "").strip()
                if normalized:
                    mentioned_ids.add(normalized)
    text = context.text
    for member in _normalize_members(context.group_members):
        if member["actorType"] != "agent":
            continue
        member_id = str(member["id"])
        display_name = str(member["displayName"])
        if f"@{display_name}" in text or f"@{member_id}" in text:
            mentioned_ids.add(member_id)
    selected = [
        member["id"]
        for member in _normalize_members(context.group_members)
        if member["actorType"] == "agent" and member["id"] in mentioned_ids
    ]
    if selected:
        return {
            "participantScope": "selected_agents",
            "participantIds": selected,
        }
    return {"participantScope": "all_active_group_agents"}


def _eligible_agents(
    members: tuple[dict[str, Any], ...],
    project_id: str,
) -> list[dict[str, Any]]:
    result = []
    for item in _normalize_members(members):
        if item["actorType"] != "agent" or not item["enabled"]:
            continue
        metadata = item["metadata"]
        reporting = metadata.get("reporting")
        if isinstance(reporting, dict) and reporting.get("enabled") is False:
            continue
        execution = metadata.get("execution")
        if not isinstance(execution, dict) or not str(
            execution.get("backend") or ""
        ).strip():
            continue
        project_ids = metadata.get("projectIds", metadata.get("project_ids"))
        if (
            isinstance(project_ids, list)
            and project_ids
            and not project_id.startswith("text-project-")
        ):
            if project_id not in {str(value) for value in project_ids}:
                continue
        result.append(item)
    return result


def _known_projects(context: ScenarioDispatchContext) -> list[ProjectRef]:
    found: dict[str, ProjectRef] = {}

    def add(project_id: Any, name: Any, raw: Any = None) -> None:
        project_id = str(project_id or "").strip()
        name = str(name or project_id).strip()
        if project_id and name:
            found.setdefault(
                project_id,
                ProjectRef(
                    id=project_id,
                    name=name,
                    raw=str(raw).strip() if raw else None,
                ),
            )

    def visit(value: Any, *, project_hint: bool = False, depth: int = 0) -> None:
        if depth > 5:
            return
        if isinstance(value, list):
            for item in value[:100]:
                visit(item, project_hint=project_hint, depth=depth + 1)
            return
        if not isinstance(value, dict):
            return
        project_id = value.get("projectId", value.get("project_id"))
        project_name = value.get("projectName", value.get("project_name"))
        if project_id:
            add(project_id, project_name or project_id)
        if project_hint and value.get("id"):
            add(value.get("id"), value.get("name") or value.get("displayName"))
        for key, child in value.items():
            lowered = str(key).lower()
            hinted = project_hint or "project" in lowered
            if hinted or lowered in {
                "metadata",
                "activetaskreferences",
                "active_task_references",
            }:
                visit(child, project_hint=hinted, depth=depth + 1)

    visit(context.group_metadata)
    visit(context.external_context)
    member_project_ids: set[str] = set()
    for member in context.group_members:
        metadata = member.get("metadata")
        if not isinstance(metadata, dict):
            continue
        visit(metadata.get("projects"), project_hint=True)
        values = metadata.get("projectIds", metadata.get("project_ids"))
        if isinstance(values, list):
            member_project_ids.update(
                str(item).strip() for item in values if str(item).strip()
            )
    for project_id in sorted(member_project_ids):
        add(project_id, project_id)
    return list(found.values())


def _resolve_project(
    context: ScenarioDispatchContext,
    *,
    project_raw: str | None = None,
) -> ProjectRef | None:
    projects = _known_projects(context)
    text = " ".join((context.text, project_raw or "")).lower()
    explicit_matches = [
        item
        for item in projects
        if item.id.lower() in text or item.name.lower() in text
    ]
    if explicit_matches:
        return sorted(explicit_matches, key=lambda item: len(item.name), reverse=True)[0]
    if len(projects) == 1:
        return projects[0]
    # IM events do not always carry a project catalog.  An explicitly named
    # project in the current human instruction is still unambiguous and must
    # not be turned into a clarification loop.  Do not infer pronouns such as
    # "本项目" or "这个项目"; those still require structured context.
    raw_text = " ".join((context.text, project_raw or ""))
    candidates = re.findall(
        r"(?:^|[，。！？；：,!?;:\s])([A-Za-z0-9\u4e00-\u9fff_-]{1,40}项目)",
        raw_text,
    )
    ignored = {"项目", "本项目", "该项目", "这个项目", "当前项目"}
    normalized_candidates: list[str] = []
    for item in candidates:
        value = re.sub(
            r"^(?:请|帮我|现在|立即|马上|发起|开始|召开|开)+",
            "",
            item.strip(),
        )
        if (
            value
            and value not in ignored
            and not re.fullmatch(r"(?:另一个|某个|一个|其他)项目", value)
        ):
            normalized_candidates.append(value)
    explicit = normalized_candidates[0] if normalized_candidates else None
    if explicit:
        digest = hashlib.sha256(explicit.encode("utf-8")).hexdigest()[:16]
        return ProjectRef(id=f"text-project-{digest}", name=explicit, raw=explicit)
    return None


def _timezone_name(context: ScenarioDispatchContext) -> str:
    candidates = [
        context.group_metadata.get("timezone"),
        context.group_metadata.get("timeZone"),
        (
            context.external_context.get("metadata", {}).get("timezone")
            if isinstance(context.external_context.get("metadata"), dict)
            else None
        ),
        os.getenv("GM_SPECIAL_SCENARIO_DEFAULT_TIMEZONE"),
        "Asia/Shanghai",
    ]
    for candidate in candidates:
        name = str(candidate or "").strip()
        if not name:
            continue
        try:
            ZoneInfo(name)
        except ZoneInfoNotFoundError:
            continue
        return name
    return "UTC"


def _occurred_at(context: ScenarioDispatchContext) -> datetime:
    raw = str(context.occurred_at or "").strip()
    if raw:
        try:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            if parsed.tzinfo is not None:
                return parsed
        except ValueError:
            pass
    return datetime.now(UTC)


def _resolve_time_window(
    context: ScenarioDispatchContext,
    scenario_type: str,
    *,
    raw: str | None = None,
) -> dict[str, str]:
    timezone_name = _timezone_name(context)
    zone = ZoneInfo(timezone_name)
    now = _occurred_at(context).astimezone(zone)
    text = f"{context.text} {raw or ''}"
    today = datetime.combine(now.date(), time.min, tzinfo=zone)
    if re.search(r"过去\s*24\s*(?:小时|h)|昨天.{0,4}(?:到|至)现在", text, re.I):
        start, end, label = now - timedelta(hours=24), now, "过去 24 小时"
    elif re.search(r"昨天|昨日", text):
        start, end, label = today - timedelta(days=1), today, "昨天"
    elif re.search(r"今天|今日", text):
        start, end, label = today, now, "今天截至当前"
    elif re.search(r"上周", text):
        current_week = today - timedelta(days=today.weekday())
        start, end, label = (
            current_week - timedelta(days=7),
            current_week,
            "上一个自然周",
        )
    elif re.search(r"本周", text):
        start, end, label = today - timedelta(days=today.weekday()), now, "本周"
    elif re.search(r"过去\s*(?:一|1)\s*周|最近\s*(?:一|1)\s*周", text):
        start, end, label = now - timedelta(days=7), now, "过去一周"
    elif scenario_type == "report.weekly_project_status":
        current_week = today - timedelta(days=today.weekday())
        start, end, label = (
            current_week - timedelta(days=7),
            current_week,
            "默认上一个自然周",
        )
    elif scenario_type == "report.daily_project_status":
        start, end, label = today - timedelta(days=1), today, "默认昨天"
    else:
        start, end, label = now - timedelta(hours=24), now, "默认过去 24 小时"
    return {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "timezone": timezone_name,
        "raw": raw or label,
    }


def _resolve_recurrence(
    context: ScenarioDispatchContext,
    scenario_type: str,
    *,
    schedule_raw: str | None,
) -> dict[str, Any] | None:
    text = f"{context.text} {schedule_raw or ''}"
    clock = _parse_clock(text)
    if clock is None:
        return None
    timezone_name = _timezone_name(context)
    if scenario_type == "report.weekly_project_status":
        weekday_match = re.search(r"(?:每周|周|星期)([一二三四五六日天1-7])", text)
        if weekday_match is None:
            return None
        return {
            "cadence": "weekly",
            "localTime": clock,
            "timezone": timezone_name,
            "daysOfWeek": [_WEEKDAY[weekday_match.group(1)]],
            "windowPolicy": "previous_calendar_week",
        }
    if re.search(r"每个?工作日|工作日", text):
        return {
            "cadence": "business_daily",
            "localTime": clock,
            "timezone": timezone_name,
            "daysOfWeek": [],
            "windowPolicy": "previous_business_day",
        }
    return {
        "cadence": "daily",
        "localTime": clock,
        "timezone": timezone_name,
        "daysOfWeek": [],
        "windowPolicy": "previous_calendar_day",
    }


def _parse_clock(text: str) -> str | None:
    colon = re.search(r"(?<!\d)([01]?\d|2[0-3]):([0-5]\d)(?!\d)", text)
    if colon:
        return f"{int(colon.group(1)):02d}:{int(colon.group(2)):02d}"
    chinese = re.search(
        r"(?<!\d)([0-9]|1[0-9]|2[0-3])\s*点"
        r"(?:(半)|\s*([0-5]?\d)\s*分?)?",
        text,
    )
    if chinese:
        minute = 30 if chinese.group(2) else int(chinese.group(3) or 0)
        return f"{int(chinese.group(1)):02d}:{minute:02d}"
    return None


def _action_label(action: str) -> str:
    return "创建定时" if action == "create_schedule" else "发起"


def _report_timeout_seconds() -> int:
    """Allow slower shared runtimes to extend SOP execution without code changes."""
    try:
        configured = int(os.getenv("GM_SCENARIO_REPORT_TIMEOUT_SECONDS", "300"))
    except ValueError:
        configured = 300
    return max(30, min(configured, 86_400))


def _error_message(exc: BaseException) -> str:
    if isinstance(exc, ScenarioCommandError) and exc.detail:
        detail = exc.detail
        if isinstance(detail, dict):
            return str(detail.get("message") or detail.get("code") or detail)[:500]
        return str(detail)[:500]
    return str(exc)[:500]


__all__ = [
    "HTTPScenarioCommandClient",
    "ScenarioCommandClient",
    "ScenarioCommandError",
    "StatusCollectionScenarioModule",
]
