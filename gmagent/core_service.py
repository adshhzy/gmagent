from __future__ import annotations

import asyncio
import copy
import hashlib
import os
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from threading import RLock
from typing import Any, Callable

import httpx

from .engine import GMAgentEngine
from .group_formation.provisioning import (
    GroupProvisioningService,
    create_default_group_provisioning_service,
)
from .group_formation.schema import DirectoryAgent, GroupProvisioningPlan
from .group_formation.service import (
    GroupFormationService,
    create_default_group_formation_service,
)
from .integration_schema import ContextBundle, GroupProfile, IMMessageEvent, TaskExecutionEvent
from .integration_store import IntegrationStore
from .scenarios.group_formation_module import GroupFormationScenarioModule
from .scenarios.module_runtime import (
    ScenarioDispatchContext,
    ScenarioDispatchResult,
    ScenarioModuleRegistry,
    SpecialScenarioGateway,
)
from .scenarios.status_collection_module import (
    HTTPScenarioCommandClient,
    ScenarioCommandClient,
    StatusCollectionScenarioModule,
)
from .scenarios.status_collection_trigger import CompactStatusTriggerInterpreter
from .schema import ChatMessage, ChatMessageIn


def _now() -> str:
    return datetime.now(UTC).isoformat()


def group_key_for(tenant_id: str, platform: str, group_id: str) -> str:
    identity = "\x1f".join((tenant_id.strip(), platform.strip(), group_id.strip()))
    return f"grp_{hashlib.sha256(identity.encode('utf-8')).hexdigest()[:20]}"


def _member_to_engine(member: dict[str, Any]) -> dict[str, Any]:
    metadata = member.get("metadata") if isinstance(member.get("metadata"), dict) else {}
    roles = member.get("roles") if isinstance(member.get("roles"), list) else []
    role = str(metadata.get("role") or member.get("role") or (roles[0] if roles else "member"))
    return {
        "id": str(member.get("id") or member.get("user_id") or member.get("name") or ""),
        "name": str(member.get("displayName") or member.get("display_name") or member.get("name") or member.get("id") or ""),
        "actor_type": str(member.get("actorType") or member.get("actor_type") or "human"),
        "role": role,
        "roles": roles,
        "decision_authority": bool(
            metadata.get("decision_authority")
            or member.get("decision_authority")
            or member.get("decisionAuthority")
            or role in {"decision_maker", "incident_commander"}
        ),
        "metadata": metadata,
    }


@dataclass
class GroupRuntime:
    group_key: str
    tenant_id: str
    platform: str
    group_id: str
    display_name: str | None
    engine: GMAgentEngine
    group_members: list[dict[str, Any]] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    context: dict[str, Any] = field(default_factory=dict)
    created_at: str = field(default_factory=_now)
    updated_at: str = field(default_factory=_now)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class ContextProvider:
    def __init__(self, base_url: str | None = None, timeout_seconds: float = 2.5) -> None:
        self.base_url = (base_url or "").rstrip("/")
        self.timeout_seconds = timeout_seconds

    async def resolve(self, runtime: GroupRuntime, event: IMMessageEvent) -> tuple[dict[str, Any], dict[str, Any]]:
        cached = copy.deepcopy(runtime.context)
        if not self.base_url:
            return cached, {"source": "cached", "remoteConfigured": False}
        payload = {
            "schemaVersion": "1.0",
            "tenantId": runtime.tenant_id,
            "platform": runtime.platform,
            "groupId": runtime.group_id,
            "groupKey": runtime.group_key,
            "currentMessage": {
                "id": event.message_id,
                "author": event.sender.display_name,
                "text": event.content.text,
                "timestamp": event.timestamp,
            },
            "limits": {"recentMessages": 50, "longTermMemories": 20},
        }
        try:
            async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
                response = await client.post(f"{self.base_url}/v1/context/query", json=payload)
                response.raise_for_status()
            bundle = ContextBundle.model_validate(response.json()).model_dump(by_alias=True)
            runtime.context = bundle
            return bundle, {"source": "remote", "remoteConfigured": True}
        except (httpx.HTTPError, ValueError) as exc:
            return cached, {
                "source": "cached-fallback",
                "remoteConfigured": True,
                "error": str(exc)[:500],
            }


class OutOfOrderEventError(ValueError):
    def __init__(self, expected: int, actual: int) -> None:
        super().__init__(f"out_of_order_event: expected sequence {expected}, got {actual}")
        self.expected = expected
        self.actual = actual


class GMAgentCoreService:
    DEFAULT_TENANT = "web"
    DEFAULT_PLATFORM = "gm-webui"
    DEFAULT_GROUP_ID = "default"

    def __init__(
        self,
        *,
        db_path: str | Path,
        default_group_members: list[dict[str, Any]] | None = None,
        engine_factory: Callable[..., GMAgentEngine] = GMAgentEngine,
        context_provider: ContextProvider | None = None,
        group_formation_service: GroupFormationService | None = None,
        group_provisioning_service: GroupProvisioningService | None = None,
        special_scenario_gateway: SpecialScenarioGateway | None = None,
        scenario_command_client: ScenarioCommandClient | None = None,
        scenario_trigger_interpreter: CompactStatusTriggerInterpreter | None = None,
    ) -> None:
        self.store = IntegrationStore(db_path)
        self.engine_factory = engine_factory
        self.context_provider = context_provider or ContextProvider(os.getenv("GM_CONTEXT_ENGINE_URL"))
        self.group_formation_service = (
            group_formation_service
            if group_formation_service is not None
            else create_default_group_formation_service(store=self.store)
        )
        if group_formation_service is not None:
            self.group_formation_service.bind_store(self.store)
        self._registry_lock = RLock()
        self._runtimes: dict[str, GroupRuntime] = {}
        self.group_provisioning_service = (
            group_provisioning_service
            if group_provisioning_service is not None
            else create_default_group_provisioning_service(
                self.group_formation_service,
                self.store,
                group_registrar=self._register_provisioned_group,
            )
        )
        if special_scenario_gateway is None:
            scenario_modules = ScenarioModuleRegistry()
            scenario_modules.register(GroupFormationScenarioModule(
                self.group_formation_service,
                self.group_provisioning_service,
            ))
            command_client = scenario_command_client or HTTPScenarioCommandClient()
            trigger_interpreter = (
                scenario_trigger_interpreter or CompactStatusTriggerInterpreter()
            )
            for scenario_type in (
                "meeting.daily_standup",
                "report.daily_project_status",
                "report.weekly_project_status",
            ):
                scenario_modules.register(StatusCollectionScenarioModule(
                    scenario_type,
                    command_client,
                    trigger_interpreter=trigger_interpreter,
                ))
            special_scenario_gateway = SpecialScenarioGateway(scenario_modules)
        self.special_scenario_gateway = special_scenario_gateway
        self.default_group_key = group_key_for(
            self.DEFAULT_TENANT,
            self.DEFAULT_PLATFORM,
            self.DEFAULT_GROUP_ID,
        )
        self.ensure_group(
            tenant_id=self.DEFAULT_TENANT,
            platform=self.DEFAULT_PLATFORM,
            group_id=self.DEFAULT_GROUP_ID,
            display_name="WebUI 调试群",
            group_members=default_group_members or [],
        )

    @property
    def default_engine(self) -> GMAgentEngine:
        return self._runtimes[self.default_group_key].engine

    def _register_provisioned_group(
        self,
        plan: GroupProvisioningPlan,
        agents: list[DirectoryAgent],
        external_group_id: str,
    ) -> dict[str, Any]:
        members = [{
            "id": plan.requester_id,
            "displayName": plan.requester_id,
            "actorType": "human",
            "roles": ["owner", "decision_maker"],
            "metadata": {
                "role": "decision_maker",
                "decision_authority": True,
                "formationSessionId": plan.session_id,
                "provisioningPlanId": plan.id,
            },
        }]
        members.extend({
            "id": agent.id,
            "displayName": agent.display_name,
            "actorType": "agent",
            "roles": list(agent.roles),
            "metadata": {
                "role": agent.roles[0] if agent.roles else "agent",
                "directoryVersion": agent.version,
                "execution": copy.deepcopy(agent.execution),
                "formationSessionId": plan.session_id,
                "provisioningPlanId": plan.id,
            },
        } for agent in agents)
        runtime = self.ensure_group(
            tenant_id=plan.tenant_id,
            platform=plan.platform,
            group_id=external_group_id,
            display_name=plan.display_name,
            group_members=members,
            metadata={
                "managedBy": "gm-agent",
                "formationSessionId": plan.session_id,
                "provisioningPlanId": plan.id,
                "externalGroupId": external_group_id,
                "provisioningAdapter": plan.adapter_name,
                "provisioningMode": plan.adapter_mode,
            },
        )
        return self._public_runtime(runtime)

    def ensure_group(
        self,
        *,
        tenant_id: str,
        platform: str,
        group_id: str,
        display_name: str | None = None,
        group_members: list[dict[str, Any]] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> GroupRuntime:
        key = group_key_for(tenant_id, platform, group_id)
        with self._registry_lock:
            existing_runtime = self._runtimes.get(key)
            if existing_runtime:
                return existing_runtime
            record = self.store.load_group(key)
            members = (
                record.get("group_members", [])
                if record
                else [_member_to_engine(item) for item in (group_members or [])]
            )
            engine = self.engine_factory(group_members=members)
            restored_before = copy.deepcopy(record.get("snapshot") or {}) if record else {}
            if record:
                engine.store.restore(record.get("snapshot"))
                engine.set_group_members(members)
                if record.get("model"):
                    try:
                        engine.set_model(str(record["model"]))
                    except ValueError:
                        pass
            runtime = GroupRuntime(
                group_key=key,
                tenant_id=tenant_id,
                platform=platform,
                group_id=group_id,
                display_name=(record.get("display_name") if record else display_name),
                engine=engine,
                group_members=members,
                metadata=(record.get("metadata", {}) if record else (metadata or {})),
                context=(record.get("context", {}) if record else {}),
                created_at=(record.get("created_at") if record else _now()),
                updated_at=(record.get("updated_at") if record else _now()),
            )
            self._runtimes[key] = runtime
            if not record:
                self._persist(runtime)
            elif restored_before.get("agentTasks", restored_before.get("agent_tasks", [])) != engine.store.agent_tasks:
                restored_after = engine.snapshot()
                for item in self._task_change_outbox(runtime, None, restored_before, restored_after):
                    self.store.enqueue(
                        runtime.group_key,
                        item["channel"],
                        item["event_type"],
                        item["payload"],
                    )
                self._persist(runtime)
            return runtime

    def get_runtime(self, group_key: str | None = None) -> GroupRuntime:
        key = group_key or self.default_group_key
        with self._registry_lock:
            runtime = self._runtimes.get(key)
            if runtime:
                return runtime
            record = self.store.load_group(key)
        if not record:
            raise KeyError(key)
        return self.ensure_group(
            tenant_id=record["tenant_id"],
            platform=record["platform"],
            group_id=record["group_id"],
            display_name=record.get("display_name"),
            group_members=record.get("group_members", []),
            metadata=record.get("metadata", {}),
        )

    def list_groups(self) -> list[dict[str, Any]]:
        return [self._public_group(record) for record in self.store.list_groups()]

    def state(self, group_key: str | None = None) -> dict[str, Any]:
        runtime = self.get_runtime(group_key)
        snapshot = runtime.engine.snapshot()
        snapshot["group"] = self._public_runtime(runtime)
        snapshot["integration"] = self.integration_overview(runtime.group_key)
        return snapshot

    async def ingest_im_event(self, event: IMMessageEvent) -> dict[str, Any]:
        runtime = self.ensure_group(
            tenant_id=event.tenant_id,
            platform=event.platform,
            group_id=event.conversation.id,
            display_name=event.conversation.name,
            group_members=[item.model_dump(by_alias=True) for item in event.members],
            metadata=event.conversation.metadata,
        )
        idempotency_key = f"im:{runtime.group_key}:{event.event_id}"
        async with runtime.lock:
            replay = self.store.get_idempotent_response(idempotency_key)
            if replay is not None:
                replay = copy.deepcopy(replay)
                replay["duplicate"] = True
                return replay

            last_sequence = runtime.metadata.get("lastSequence")
            if event.sequence is not None and isinstance(last_sequence, int):
                expected_sequence = last_sequence + 1
                if event.sequence != expected_sequence:
                    raise OutOfOrderEventError(expected_sequence, event.sequence)

            if event.members:
                runtime.group_members = [
                    _member_to_engine(item.model_dump(by_alias=True)) for item in event.members
                ]
                runtime.engine.set_group_members(runtime.group_members)
            if event.conversation.name:
                runtime.display_name = event.conversation.name
            if event.conversation.metadata:
                runtime.metadata["conversation"] = copy.deepcopy(event.conversation.metadata)
            before = runtime.engine.snapshot()
            previous_context = copy.deepcopy(runtime.context)
            previous_metadata = copy.deepcopy(runtime.metadata)
            try:
                context, context_meta = await self.context_provider.resolve(runtime, event)
                analysis = await self._special_scenario_analysis_async(runtime, event)
                if analysis is None:
                    analysis = await runtime.engine.ingest_message(
                        ChatMessageIn(
                            id=event.message_id,
                            groupId=runtime.group_id,
                            author=event.sender.display_name,
                            authorId=event.sender.id,
                            authorType=event.sender.actor_type,
                            text=event.content.text,
                            timestamp=event.timestamp,
                            mentions=event.content.mentions,
                            replyToMessageId=event.content.reply_to_message_id,
                            threadId=event.conversation.thread_id,
                            metadata={
                                **event.content.metadata,
                                "attachments": event.content.attachments,
                                "traceId": event.trace_id,
                            },
                        ),
                        force_mock=event.force_mock,
                        external_context=context,
                    )
                runtime.updated_at = _now()
                runtime.metadata.update({
                    "lastTraceId": event.trace_id,
                    "lastEventId": event.event_id,
                    "contextResolution": context_meta,
                })
                if event.sequence is not None:
                    runtime.metadata["lastSequence"] = event.sequence
                after = runtime.engine.snapshot()
                outbox_items = self._derive_outbox(runtime, event, analysis, before, after)

                def build_response(outbox_ids: list[str]) -> dict[str, Any]:
                    return {
                        "schemaVersion": "1.0",
                        "eventId": event.event_id,
                        "group": self._public_runtime(runtime),
                        "duplicate": False,
                        "analysis": analysis,
                        "context": context_meta,
                        "emittedOutboxIds": outbox_ids,
                        "processedAt": _now(),
                    }

                return self.store.commit_processing_result(
                    group_record=self._group_record(runtime),
                    idempotency_key=idempotency_key,
                    message_id=event.message_id,
                    response_factory=build_response,
                    outbox_items=outbox_items,
                )
            except Exception:
                runtime.engine.store.restore(before)
                runtime.engine.set_group_members(runtime.group_members)
                runtime.context = previous_context
                runtime.metadata = previous_metadata
                raise

    def _group_formation_analysis(
        self,
        runtime: GroupRuntime,
        event: IMMessageEvent,
    ) -> dict[str, Any] | None:
        return self._special_scenario_analysis(runtime, event)

    def _special_scenario_analysis(
        self,
        runtime: GroupRuntime,
        event: IMMessageEvent,
    ) -> dict[str, Any] | None:
        result = self.special_scenario_gateway.dispatch(
            self._scenario_dispatch_context(runtime, event)
        )
        if result is None:
            return None
        return self._render_special_scenario_result(runtime, event, result)

    async def _group_formation_analysis_async(
        self,
        runtime: GroupRuntime,
        event: IMMessageEvent,
    ) -> dict[str, Any] | None:
        return await self._special_scenario_analysis_async(runtime, event)

    async def _special_scenario_analysis_async(
        self,
        runtime: GroupRuntime,
        event: IMMessageEvent,
    ) -> dict[str, Any] | None:
        result = await self.special_scenario_gateway.dispatch_async(
            self._scenario_dispatch_context(runtime, event),
            force_mock=event.force_mock,
        )
        if result is None:
            return None
        return self._render_special_scenario_result(runtime, event, result)

    @staticmethod
    def _scenario_dispatch_context(
        runtime: GroupRuntime,
        event: IMMessageEvent,
    ) -> ScenarioDispatchContext:
        permissions = event.sender.metadata.get("permissions")
        requester_permissions = (
            tuple(str(item) for item in permissions if str(item or "").strip())
            if isinstance(permissions, list)
            else ()
        )
        members = (
            tuple(item.model_dump(by_alias=True) for item in event.members)
            if event.members
            else tuple(copy.deepcopy(runtime.group_members))
        )
        conversation_metadata = (
            copy.deepcopy(event.conversation.metadata)
            if event.conversation.metadata
            else copy.deepcopy(
                runtime.metadata.get("conversation")
                if isinstance(runtime.metadata.get("conversation"), dict)
                else {}
            )
        )
        return ScenarioDispatchContext(
            tenant_id=runtime.tenant_id,
            platform=runtime.platform,
            origin_group_key=runtime.group_key,
            requester_id=event.sender.id,
            requester_name=event.sender.display_name,
            requester_type=event.sender.actor_type,
            requester_permissions=requester_permissions,
            requester_roles=tuple(event.sender.roles),
            decision_authority=bool(
                event.sender.metadata.get("decisionAuthority")
                or event.sender.metadata.get("decision_authority")
            ),
            event_id=event.event_id,
            message_id=event.message_id,
            occurred_at=event.timestamp,
            text=event.content.text,
            reply_to_message_id=event.content.reply_to_message_id,
            has_attachments=bool(event.content.attachments),
            group_members=members,
            group_metadata=conversation_metadata,
            external_context=copy.deepcopy(runtime.context),
        )

    @staticmethod
    def _render_special_scenario_result(
        runtime: GroupRuntime,
        event: IMMessageEvent,
        result: ScenarioDispatchResult,
    ) -> dict[str, Any]:
        message = ChatMessage.model_validate({
            "id": event.message_id,
            "groupId": runtime.group_id,
            "author": event.sender.display_name,
            "authorId": event.sender.id,
            "authorType": event.sender.actor_type,
            "text": event.content.text,
            "timestamp": event.timestamp,
            "mentions": event.content.mentions,
            "replyToMessageId": event.content.reply_to_message_id,
            "threadId": event.conversation.thread_id,
            "metadata": {
                **event.content.metadata,
                "attachments": event.content.attachments,
                "traceId": event.trace_id,
                **result.message_metadata,
            },
        })
        runtime.engine.store.add_message(message)
        runtime.engine.store.metrics["analyzedMessages"] += 1
        decision = {
            "id": f"decision_{result.decision.source}_{event.message_id}",
            "at": _now(),
            "message_id": event.message_id,
            "action": result.decision.action,
            "external_action": result.decision.external_action,
            "internal_policy": result.decision.internal_policy,
            "state_effect": result.decision.state_effect,
            "should_speak": True,
            "target_scope": result.decision.target_scope,
            "message_draft": result.content,
            "reason": result.decision.reason,
            "reason_codes": list(result.reason_codes),
            "confidence": result.confidence,
            "source": result.decision.source,
        }
        runtime.engine.store._push_decision(decision)
        return {
            "message": message.model_dump(by_alias=True),
            "prefilter": {
                "shouldAnalyze": True,
                "matchedSignals": [result.matched_signal],
                "hardSkip": False,
                "reason": result.prefilter_reason,
            },
            "routing": {
                "route": result.route,
                "reasonCodes": list(result.reason_codes),
                "confidence": result.confidence,
                "contextBudget": "small",
                "shouldAnalyze": True,
            },
            "routing_context": copy.deepcopy(result.routing_context),
            "analyzed": True,
            "decision": decision,
            "specialScenarioOutcome": result.outcome,
            "specialScenario": result.projection.model_dump(by_alias=True),
            **copy.deepcopy(result.compatibility_payload),
            "snapshot": runtime.engine.snapshot(),
        }

    def list_special_scenario_modules(self) -> list[dict[str, Any]]:
        return [
            item.model_dump(by_alias=True)
            for item in self.special_scenario_gateway.list_modules()
        ]

    def special_scenario_gateway_info(self) -> dict[str, Any]:
        return self.special_scenario_gateway.stats()

    def special_scenario_instance(
        self,
        scenario_type: str,
        instance_id: str,
    ) -> dict[str, Any] | None:
        projection = self.special_scenario_gateway.project_instance(
            scenario_type,
            instance_id,
        )
        return projection.model_dump(by_alias=True) if projection is not None else None

    async def ingest_legacy(
        self,
        message: ChatMessageIn,
        *,
        group_key: str | None = None,
        force_mock: bool = False,
    ) -> dict[str, Any]:
        runtime = self.get_runtime(group_key)
        member = next(
            (
                item for item in runtime.group_members
                if (message.author_id and item.get("id") == message.author_id)
                or item.get("name") == message.author
            ),
            None,
        )
        roles = list(member.get("roles") or []) if member else []
        if member and member.get("role") and member["role"] not in roles:
            roles.insert(0, str(member["role"]))
        safe_author_id = re.sub(r"[^a-zA-Z0-9_.-]+", "-", message.author).strip("-") or "user"
        event = IMMessageEvent.model_validate({
            "eventId": f"web:{message.id or _now()}",
            "tenantId": runtime.tenant_id,
            "platform": runtime.platform,
            "conversation": {
                "id": runtime.group_id,
                "name": runtime.display_name,
                "conversationType": "group",
            },
            "messageId": message.id or f"web_{hashlib.sha1(_now().encode()).hexdigest()[:12]}",
            "sender": {
                "id": str(member.get("id") if member else (message.author_id or safe_author_id)),
                "displayName": message.author,
                "actorType": str(member.get("actor_type") if member else message.author_type),
                "roles": roles,
                "metadata": copy.deepcopy(member.get("metadata") or {}) if member else {},
            },
            "content": {
                "text": message.text,
                "mentions": message.mentions,
                "replyToMessageId": message.reply_to_message_id,
                "metadata": message.metadata,
            },
            "timestamp": message.timestamp or _now(),
            "forceMock": force_mock,
        })
        response = await self.ingest_im_event(event)
        return response["analysis"]

    async def reset_group(self, group_key: str | None = None) -> dict[str, Any]:
        runtime = self.get_runtime(group_key)
        async with runtime.lock:
            runtime.engine.reset()
            runtime.context = {}
            for key in ("lastSequence", "lastTraceId", "lastEventId", "contextResolution"):
                runtime.metadata.pop(key, None)
            runtime.updated_at = _now()
            self.store.delete_group(runtime.group_key)
            self._persist(runtime)
        return self.state(runtime.group_key)

    async def update_members(self, group_key: str, members: list[dict[str, Any]]) -> dict[str, Any]:
        runtime = self.get_runtime(group_key)
        async with runtime.lock:
            runtime.group_members = [_member_to_engine(item) for item in members]
            runtime.engine.set_group_members(runtime.group_members)
            runtime.updated_at = _now()
            self._persist(runtime)
        return self.state(group_key)

    async def activate_group_profile(
        self,
        profile: GroupProfile,
        *,
        reset: bool = True,
    ) -> dict[str, Any]:
        runtime = self.ensure_group(
            tenant_id=profile.tenant_id,
            platform=profile.platform,
            group_id=profile.group_id,
            display_name=profile.display_name,
            group_members=[member.model_dump(by_alias=True) for member in profile.members],
            metadata=profile.metadata,
        )
        async with runtime.lock:
            if reset:
                runtime.engine.reset()
                runtime.context = {}
                for key in ("lastSequence", "lastTraceId", "lastEventId", "contextResolution"):
                    runtime.metadata.pop(key, None)
            runtime.display_name = profile.display_name
            runtime.group_members = [
                _member_to_engine(member.model_dump(by_alias=True)) for member in profile.members
            ]
            runtime.engine.set_group_members(runtime.group_members)
            runtime.metadata.update(copy.deepcopy(profile.metadata))
            runtime.metadata["simulatorProfileId"] = profile.id
            runtime.metadata["simulatorDescription"] = profile.description
            runtime.updated_at = _now()
            self._persist(runtime)
        return self.state(runtime.group_key)

    async def update_context(self, group_key: str, context: ContextBundle) -> dict[str, Any]:
        runtime = self.get_runtime(group_key)
        async with runtime.lock:
            runtime.context = context.model_dump(by_alias=True)
            runtime.updated_at = _now()
            self._persist(runtime)
        return {
            "group": self._public_runtime(runtime),
            "context": runtime.context,
        }

    async def review_candidate(
        self,
        group_key: str,
        candidate_id: str,
        *,
        confirm: bool,
        actor: str,
        reason: str | None,
    ) -> dict[str, Any]:
        runtime = self.get_runtime(group_key)
        async with runtime.lock:
            before = runtime.engine.snapshot()
            result = (
                runtime.engine.confirm_candidate(candidate_id, actor=actor, reason=reason)
                if confirm
                else runtime.engine.reject_candidate(candidate_id, actor=actor, reason=reason)
            )
            after = runtime.engine.snapshot()
            runtime.updated_at = _now()
            for item in self._task_change_outbox(runtime, None, before, after):
                self.store.enqueue(runtime.group_key, item["channel"], item["event_type"], item["payload"])
            self._persist(runtime)
            return result

    async def confirm_agent_task(
        self,
        group_key: str,
        agent_task_id: str,
        *,
        actor: str,
        reason: str | None,
    ) -> dict[str, Any]:
        runtime = self.get_runtime(group_key)
        async with runtime.lock:
            result = runtime.engine.confirm_agent_task(
                agent_task_id,
                actor=actor,
                reason=reason,
            )
            runtime.updated_at = _now()
            self._persist(runtime)
            return result

    def set_model(self, model: str) -> dict[str, Any]:
        config = self.default_engine.set_model(model)
        with self._registry_lock:
            runtimes = list(self._runtimes.values())
        for runtime in runtimes:
            if runtime.engine is self.default_engine:
                continue
            try:
                runtime.engine.set_model(model)
            except ValueError:
                continue
            self._persist(runtime)
        self._persist(self.get_runtime())
        return config

    async def apply_task_execution_event(self, event: TaskExecutionEvent) -> dict[str, Any]:
        runtime = (
            self.get_runtime(event.group_key)
            if event.group_key
            else self.ensure_group(
                tenant_id=event.tenant_id,
                platform=event.platform,
                group_id=str(event.group_id),
            )
        )
        idempotency_key = f"task:{event.event_id}"
        async with runtime.lock:
            replay = self.store.get_idempotent_response(idempotency_key)
            if replay is not None:
                replay = copy.deepcopy(replay)
                replay["duplicate"] = True
                return replay
            changed = self._apply_execution_state(runtime, event)
            if not changed:
                raise KeyError(event.task_id or event.agent_task_id or "task")
            runtime.updated_at = _now()
            outbox_items = [{
                "channel": "memory",
                "event_type": "gm.task-execution.observed",
                "payload": {
                    "schemaVersion": "1.0",
                    "group": self._public_runtime(runtime),
                    "executionEvent": event.model_dump(by_alias=True),
                    "changed": changed,
                },
            }]
            if event.status in {"blocked", "failed"}:
                title = changed.get("task", {}).get("title") or changed.get("agentTask", {}).get("title") or "任务"
                detail = event.error or str((event.result or {}).get("summary") or "未提供原因")
                outbox_items.append({
                    "channel": "im",
                    "event_type": "gm.collaboration.requested",
                    "payload": {
                        "schemaVersion": "1.0",
                        "group": self._public_runtime(runtime),
                        "mode": "group_message",
                        "content": f"{title}执行{('阻塞' if event.status == 'blocked' else '失败')}：{detail}。请相关负责人确认处置。",
                        "reasonCodes": ["risk_or_blocker", "collaboration_value"],
                        "sourceExecutionId": event.execution_id,
                    },
                })

            def build_response(outbox_ids: list[str]) -> dict[str, Any]:
                return {
                    "schemaVersion": "1.0",
                    "eventId": event.event_id,
                    "group": self._public_runtime(runtime),
                    "duplicate": False,
                    "changed": changed,
                    "emittedOutboxIds": outbox_ids,
                    "processedAt": _now(),
                }

            return self.store.commit_processing_result(
                group_record=self._group_record(runtime),
                idempotency_key=idempotency_key,
                message_id=None,
                response_factory=build_response,
                outbox_items=outbox_items,
            )

    def integration_overview(self, group_key: str | None = None) -> dict[str, Any]:
        overview = self.store.overview(group_key)
        if group_key:
            runtime = self.get_runtime(group_key)
            overview["group"] = self._public_runtime(runtime)
            overview["contextVersion"] = (
                runtime.context.get("contextVersion")
                or runtime.context.get("context_version")
                or "0"
            )
        return overview

    def _derive_outbox(
        self,
        runtime: GroupRuntime,
        event: IMMessageEvent,
        analysis: dict[str, Any],
        before: dict[str, Any],
        after: dict[str, Any],
    ) -> list[dict[str, Any]]:
        decision = analysis.get("merge_result", {}).get("decision") or analysis.get("decision") or {}
        skill_result = analysis.get("skill_result") or analysis.get("merge_result", {}).get("intent") or {}
        task_events = skill_result.get("task_events") or []
        items = [{
            "channel": "memory",
            "event_type": "gm.conversation.observed",
            "payload": {
                "schemaVersion": "1.0",
                "group": self._public_runtime(runtime),
                "traceId": event.trace_id,
                "message": {
                    "id": event.message_id,
                    "sender": event.sender.model_dump(by_alias=True),
                    "content": event.content.model_dump(by_alias=True),
                    "timestamp": event.timestamp,
                },
                "analysis": {
                    "analyzed": analysis.get("analyzed", False),
                    "prefilter": analysis.get("prefilter", {}),
                    "taskEvents": task_events,
                    "contextLinks": skill_result.get("context_links") or [],
                    "decision": decision,
                },
            },
        }]
        external_action = str(decision.get("external_action") or decision.get("externalAction") or "none")
        message_draft = decision.get("message_draft") or decision.get("messageDraft")
        provisioning_context = analysis.get("groupProvisioning")
        formation = analysis.get("groupFormation")
        formation_context = (
            {
                "sessionId": formation.get("id"),
                "status": formation.get("status"),
                "revision": formation.get("revision"),
                "recommendationRevision": formation.get("recommendationRevision"),
            }
            if isinstance(formation, dict)
            else None
        )
        if external_action in {"group_message", "private_message", "suggest_agent", "escalate"} and message_draft:
            collaboration = next(iter(skill_result.get("collaboration_intents") or []), {})
            items.append({
                "channel": "im",
                "event_type": "gm.collaboration.requested",
                "payload": {
                    "schemaVersion": "1.0",
                    "group": self._public_runtime(runtime),
                    "traceId": event.trace_id,
                    "sourceMessageId": event.message_id,
                    "mode": external_action,
                    "targetScope": decision.get("target_scope") or decision.get("targetScope"),
                    "targetUser": collaboration.get("target_user") or collaboration.get("targetUser"),
                    "content": message_draft,
                    "reason": decision.get("reason"),
                    "reasonCodes": decision.get("reason_codes") or decision.get("reasonCodes") or [],
                    "confidence": decision.get("confidence"),
                    **(
                        {"specialScenario": copy.deepcopy(analysis["specialScenario"])}
                        if isinstance(analysis.get("specialScenario"), dict)
                        else {}
                    ),
                    **(
                        {"groupProvisioningPlan": copy.deepcopy(provisioning_context)}
                        if isinstance(provisioning_context, dict)
                        else {}
                    ),
                    **(
                        {"groupFormationSession": formation_context}
                        if formation_context is not None
                        else {}
                    ),
                },
            })
        items.extend(self._task_change_outbox(runtime, event, before, after))
        return items

    def _task_change_outbox(
        self,
        runtime: GroupRuntime,
        event: IMMessageEvent | None,
        before: dict[str, Any],
        after: dict[str, Any],
    ) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        old_tasks = {item.get("id"): item for item in before.get("tasks", [])}
        for task in after.get("tasks", []):
            old = old_tasks.get(task.get("id"))
            if old != task:
                items.append({
                    "channel": "task",
                    "event_type": "gm.task.upserted",
                    "payload": {
                        "schemaVersion": "1.0",
                        "group": self._public_runtime(runtime),
                        "sourceMessageId": event.message_id if event else None,
                        "task": task,
                    },
                })
        old_agent_tasks = {item.get("id"): item for item in before.get("agentTasks", [])}
        for agent_task in after.get("agentTasks", []):
            old = old_agent_tasks.get(agent_task.get("id"))
            if old == agent_task:
                continue
            status = str(agent_task.get("status") or "")
            event_type = (
                "gm.agent-task.dispatch-requested"
                if status in {"dispatched", "dispatch_ready", "ready", "ready_to_dispatch"}
                else "gm.agent-task.proposed"
            )
            items.append({
                "channel": "task",
                "event_type": event_type,
                "payload": {
                    "schemaVersion": "1.0",
                    "group": self._public_runtime(runtime),
                    "sourceMessageId": event.message_id if event else None,
                    "requiresHumanConfirmation": event_type.endswith("proposed"),
                    "agentTask": agent_task,
                },
            })
        return items

    @staticmethod
    def _apply_execution_state(runtime: GroupRuntime, event: TaskExecutionEvent) -> dict[str, Any]:
        now = _now()
        execution = {
            "execution_id": event.execution_id,
            "status": event.status,
            "progress": event.progress,
            "result": event.result,
            "error": event.error,
            "occurred_at": event.occurred_at,
            "actor": event.actor,
            "metadata": event.metadata,
            "updated_at": now,
        }
        changed: dict[str, Any] = {}
        task = runtime.engine.store.tasks.get(str(event.task_id)) if event.task_id else None
        if task:
            task["execution"] = execution
            task["execution_status"] = event.status
            if event.status in {"blocked", "completed", "failed", "cancelled"}:
                task["status"] = event.status
            task.setdefault("history", []).append({
                "event_type": "execution_status",
                "at": now,
                "source": event.actor,
                "execution_id": event.execution_id,
                "status": event.status,
            })
            changed["task"] = copy.deepcopy(task)
        agent_task = next(
            (
                item for item in runtime.engine.store.agent_tasks
                if str(item.get("id")) == str(event.agent_task_id)
            ),
            None,
        ) if event.agent_task_id else None
        if agent_task:
            agent_task["execution"] = execution
            agent_task["execution_status"] = event.status
            agent_task["execution_id"] = event.execution_id
            agent_task["status"] = event.status
            agent_task["updated_at"] = now
            changed["agentTask"] = copy.deepcopy(agent_task)
            source_task_id = agent_task.get("source_task_id")
            linked_task = runtime.engine.store.tasks.get(str(source_task_id)) if source_task_id else None
            if linked_task and "task" not in changed:
                linked_task["execution"] = execution
                linked_task["execution_status"] = event.status
                if event.status in {"blocked", "completed", "failed", "cancelled"}:
                    linked_task["status"] = event.status
                changed["task"] = copy.deepcopy(linked_task)
        return changed

    def _persist(self, runtime: GroupRuntime) -> None:
        self.store.save_group(self._group_record(runtime))

    @staticmethod
    def _group_record(runtime: GroupRuntime) -> dict[str, Any]:
        return {
            "group_key": runtime.group_key,
            "tenant_id": runtime.tenant_id,
            "platform": runtime.platform,
            "group_id": runtime.group_id,
            "display_name": runtime.display_name,
            "group_members": runtime.group_members,
            "metadata": runtime.metadata,
            "context": runtime.context,
            "snapshot": runtime.engine.snapshot(),
            "model": runtime.engine.selected_model,
            "created_at": runtime.created_at,
            "updated_at": runtime.updated_at,
        }

    @staticmethod
    def _public_runtime(runtime: GroupRuntime) -> dict[str, Any]:
        return {
            "groupKey": runtime.group_key,
            "tenantId": runtime.tenant_id,
            "platform": runtime.platform,
            "groupId": runtime.group_id,
            "displayName": runtime.display_name or runtime.group_id,
            "memberCount": len(runtime.group_members),
            "members": copy.deepcopy(runtime.group_members),
            "profileId": runtime.metadata.get("simulatorProfileId"),
            "profileDescription": runtime.metadata.get("simulatorDescription"),
            "model": runtime.engine.selected_model,
            "createdAt": runtime.created_at,
            "updatedAt": runtime.updated_at,
        }

    @staticmethod
    def _public_group(record: dict[str, Any]) -> dict[str, Any]:
        return {
            "groupKey": record["group_key"],
            "tenantId": record["tenant_id"],
            "platform": record["platform"],
            "groupId": record["group_id"],
            "displayName": record.get("display_name") or record["group_id"],
            "memberCount": len(record.get("group_members") or []),
            "profileId": (record.get("metadata") or {}).get("simulatorProfileId"),
            "model": record.get("model"),
            "metrics": record.get("metrics", {}),
            "createdAt": record.get("created_at"),
            "updatedAt": record.get("updated_at"),
        }
