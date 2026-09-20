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

from .agent_task_revision import agent_task_revision
from .engine import GMAgentEngine
from .group_formation.provisioning import (
    GroupProvisioningService,
    create_default_group_provisioning_service,
)
from .group_formation.schema import (
    DirectoryAgent,
    GroupProvisioningPlan,
)
from .group_formation.service import (
    GroupFormationService,
    create_default_group_formation_service,
)
from .integration_schema import (
    AgentTaskPlanEvent,
    ContextBundle,
    GoalExecutionEvent,
    GroupProfile,
    IMMessageEvent,
    TaskExecutionEvent,
)
from .integration_store import IntegrationStore, StaleProcessingJobError
from .runtime_policy import ensure_mock_allowed
from .scenarios.group_formation_module import (
    GROUP_FORMATION_SCENARIO_TYPE,
    GroupFormationScenarioModule,
)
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
from .storage import IntegrationStorage


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _agent_task_status(snapshot: dict[str, Any], agent_task_id: str) -> str:
    tasks = snapshot.get("agentTasks") or snapshot.get("agent_tasks") or []
    return next(
        (
            str(item.get("status") or "unknown")
            for item in tasks
            if str(item.get("id") or "") == agent_task_id
        ),
        "unknown",
    )


def group_key_for(tenant_id: str, platform: str, group_id: str) -> str:
    identity = "\x1f".join((tenant_id.strip(), platform.strip(), group_id.strip()))
    return f"grp_{hashlib.sha256(identity.encode('utf-8')).hexdigest()[:20]}"


def _member_to_engine(member: dict[str, Any]) -> dict[str, Any]:
    metadata = member.get("metadata") if isinstance(member.get("metadata"), dict) else {}
    roles = member.get("roles") if isinstance(member.get("roles"), list) else []
    aliases = member.get("aliases") if isinstance(member.get("aliases"), list) else []
    role = str(metadata.get("role") or member.get("role") or (roles[0] if roles else "member"))
    return {
        "id": str(member.get("id") or member.get("user_id") or member.get("name") or ""),
        "name": str(member.get("displayName") or member.get("display_name") or member.get("name") or member.get("id") or ""),
        "actor_type": str(member.get("actorType") or member.get("actor_type") or "human"),
        "role": role,
        "roles": roles,
        "aliases": aliases,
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
        db_path: str | Path | None = None,
        store: IntegrationStorage | None = None,
        default_group_members: list[dict[str, Any]] | None = None,
        engine_factory: Callable[..., GMAgentEngine] = GMAgentEngine,
        context_provider: ContextProvider | None = None,
        group_formation_service: GroupFormationService | None = None,
        group_provisioning_service: GroupProvisioningService | None = None,
        background_group_provisioning: bool = False,
        special_scenario_gateway: SpecialScenarioGateway | None = None,
        scenario_command_client: ScenarioCommandClient | None = None,
        scenario_trigger_interpreter: CompactStatusTriggerInterpreter | None = None,
    ) -> None:
        if store is None and db_path is None:
            raise ValueError("db_path or store is required")
        self.store: IntegrationStorage = store or IntegrationStore(db_path or "data/gmagent.db")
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
        self.participant_formation_service = None
        if os.getenv("GM_PARTICIPANT_FORMATION_ENABLED", "false").lower() in {"true", "1", "yes"}:
            from .group_formation.participants import ParticipantFormationService
            from .group_formation.participant_agents import ParticipantAgentResolver
            self.participant_formation_service = ParticipantFormationService(
                self.store, registrar=self._register_participant_group,
                agent_resolver=ParticipantAgentResolver(self.group_formation_service),
                source_text_lookup=self._participant_source_text,
            )
        if special_scenario_gateway is None:
            scenario_modules = ScenarioModuleRegistry()
            scenario_modules.register(
                GroupFormationScenarioModule(
                    self.group_formation_service,
                    self.group_provisioning_service,
                    background_provisioning=background_group_provisioning,
                    participant_service=self.participant_formation_service,
                )
            )
            command_client = scenario_command_client or HTTPScenarioCommandClient()
            trigger_interpreter = (
                scenario_trigger_interpreter
                or CompactStatusTriggerInterpreter()
            )
            for scenario_type in (
                "meeting.daily_standup",
                "report.daily_project_status",
                "report.weekly_project_status",
            ):
                scenario_modules.register(
                    StatusCollectionScenarioModule(
                        scenario_type,
                        command_client,
                        trigger_interpreter=trigger_interpreter,
                    )
                )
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

    def _participant_source_text(self, context, message_id):
        runtime = self.get_runtime(context.origin_group_key)
        if (runtime.tenant_id, runtime.platform) != (context.tenant_id, context.platform):
            return None
        return next((str(item.get("text") or "") for item in runtime.engine.store.get_recent_messages(limit=100)
            if item.get("id") == message_id and item.get("authorId") == context.requester_id), None)

    def _register_participant_group(self, draft) -> str:
        # Mock registration only; source history, attachments and roles are not
        # copied into the new group. Named members are not granted owner rights.
        existing = self.store.find_group(draft.tenant_id, draft.platform, draft.external_group_id)
        if existing is not None:
            return existing["group_key"]
        catalog = ({a.id: a for a in self.group_formation_service.directory.snapshot().agents}
                   if any(p.kind == "agent" for p in draft.participants) else {})
        def member_record(member):
            record = {"id": member.directory_id, "displayName": member.display_name,
                "actorType": member.kind, "roles": ["owner"] if member.source == "requester" else []}
            if member.kind == "agent":
                agent = catalog[member.directory_id]
                record["roles"] = list(agent.roles)
                record["metadata"] = {"execution": copy.deepcopy(agent.execution),
                    "directoryVersion": agent.version, "participantDraftId": draft.id}
            return record
        runtime = self.ensure_group(
            tenant_id=draft.tenant_id, platform=draft.platform,
            group_id=draft.external_group_id, display_name=draft.display_name,
            group_members=[member_record(member) for member in draft.participants],
            metadata={"participantDraftId": draft.id, "provisioningMode": "mock",
                      "formationPurpose": draft.purpose},
        )
        return runtime.group_key

    def _register_provisioned_group(
        self,
        plan: GroupProvisioningPlan,
        agents: list[DirectoryAgent],
        external_group_id: str,
    ) -> dict[str, Any]:
        approved_session = self.group_provisioning_service.get_plan_session_snapshot(plan)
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
                "formationInput": {
                    "sessionRevision": approved_session.revision,
                    "goal": approved_session.brief.goal,
                    "deliverables": list(approved_session.brief.deliverables),
                    "constraints": approved_session.brief.constraints.model_dump(by_alias=True),
                },
            },
        )
        return {
            "groupKey": runtime.group_key,
            "groupId": runtime.group_id,
            "platform": runtime.platform,
            "memberCount": len(runtime.group_members),
        }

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
        snapshot["processingBatches"] = self.store.list_processing_batches(
            runtime.group_key
        )
        return snapshot

    async def state_consistent(
        self,
        group_key: str | None = None,
    ) -> dict[str, Any]:
        """Return a committed group projection, never an in-flight batch view."""
        runtime = self.get_runtime(group_key)
        async with runtime.lock:
            return self.state(runtime.group_key)

    async def refresh_runtime(self, group_key: str) -> GroupRuntime:
        """Reload a group snapshot before a database-leased worker mutates it.

        A process may have cached this group during an earlier job while another
        worker replica committed a newer revision. The durable job lease keeps
        mutations serial; reloading here keeps the in-process projection current.
        """
        runtime = self.get_runtime(group_key)
        async with runtime.lock:
            record = self.store.load_group(group_key)
            if not record:
                raise KeyError(group_key)
            runtime.tenant_id = record["tenant_id"]
            runtime.platform = record["platform"]
            runtime.group_id = record["group_id"]
            runtime.display_name = record.get("display_name")
            runtime.group_members = copy.deepcopy(record.get("group_members") or [])
            runtime.metadata = copy.deepcopy(record.get("metadata") or {})
            runtime.context = copy.deepcopy(record.get("context") or {})
            runtime.created_at = record.get("created_at") or runtime.created_at
            runtime.updated_at = record.get("updated_at") or runtime.updated_at
            runtime.engine.store.restore(record.get("snapshot"))
            runtime.engine.set_group_members(runtime.group_members)
            if record.get("model"):
                try:
                    runtime.engine.set_model(str(record["model"]))
                except ValueError:
                    pass
        return runtime

    async def refresh_runtime_if_shared(self, group_key: str) -> GroupRuntime:
        """Refresh replica-local caches only when the backend is shared."""
        if self.store.shared_across_replicas:
            return await self.refresh_runtime(group_key)
        return self.get_runtime(group_key)

    async def ingest_im_event(
        self,
        event: IMMessageEvent,
        *,
        processing_job_id: str | None = None,
        processing_worker_id: str | None = None,
        excluded_special_scenario_types: frozenset[str] = frozenset(),
        _participant_reset_generation: int | None = None,
    ) -> dict[str, Any]:
        ensure_mock_allowed(force_mock=event.force_mock)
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
            if (_participant_reset_generation is not None and self.participant_formation_service is not None
                    and self.participant_formation_service.repository.group_generation(runtime.group_key)
                    != _participant_reset_generation):
                return {"schemaVersion": "1.0", "eventId": event.event_id,
                        "group": self._public_runtime(runtime), "duplicate": False,
                        "handled": True, "discarded": True, "reason": "participant_group_reset",
                        "scenarioType": GROUP_FORMATION_SCENARIO_TYPE,
                        "emittedOutboxIds": [], "processedAt": _now()}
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
            before = copy.deepcopy(runtime.engine.snapshot())
            previous_context = copy.deepcopy(runtime.context)
            previous_metadata = copy.deepcopy(runtime.metadata)
            try:
                context, context_meta = await self.context_provider.resolve(runtime, event)
                analysis = await self._special_scenario_analysis_async(
                    runtime,
                    event,
                    excluded_scenario_types=excluded_special_scenario_types,
                )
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
                                "messageVersion": event.message_version,
                                "lifecycleStatus": "active",
                                "sourceEventType": event.event_type,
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
                    processing_job_id=processing_job_id,
                    processing_worker_id=processing_worker_id,
                )
            except Exception:
                runtime.engine.store.restore(before)
                runtime.engine.set_group_members(runtime.group_members)
                runtime.context = previous_context
                runtime.metadata = previous_metadata
                raise

    async def ingest_group_formation_event(
        self,
        event: IMMessageEvent,
        *,
        fallback_to_core: bool = False,
        processing_job_id: str | None = None,
        processing_worker_id: str | None = None,
        _card_confirmation=None,
    ) -> dict[str, Any]:
        """Run only the group-formation module, with its LLM outside group lock.

        A standalone host leaves ``fallback_to_core`` disabled and receives a
        cheap ``handled=false`` miss. The bundled simulator enables fallback,
        allowing the existing Core to process ordinary chat without invoking
        group formation a second time.
        """
        ensure_mock_allowed(force_mock=event.force_mock)
        runtime = self.ensure_group(
            tenant_id=event.tenant_id,
            platform=event.platform,
            group_id=event.conversation.id,
            display_name=event.conversation.name,
            group_members=[
                item.model_dump(by_alias=True) for item in event.members
            ],
            metadata=event.conversation.metadata,
        )
        idempotency_key = f"im:{runtime.group_key}:{event.event_id}"
        async with runtime.lock:
            dispatch_context = None
            if _card_confirmation is not None:
                from .group_formation.card_confirmation import _TrustedCardConfirmation
                if type(_card_confirmation) is not _TrustedCardConfirmation:
                    raise ValueError("trusted_card_confirmation_required")
                dispatch_context = self._scenario_dispatch_context(runtime, event)
                _card_confirmation.fingerprint(dispatch_context)
                _card_confirmation.claim(self.store, dispatch_context)
            replay = self.store.get_idempotent_response(idempotency_key)
            if replay is not None:
                if _card_confirmation is not None:
                    _card_confirmation.validate_replay(replay, dispatch_context)
                replay = copy.deepcopy(replay)
                replay["duplicate"] = True
                return replay
            if processing_job_id and not self.store.processing_job_is_current(
                    processing_job_id, worker_id=processing_worker_id):
                # Reset may have deleted a claimed job before it entered the
                # module. Check before capturing the new reset generation.
                raise StaleProcessingJobError(processing_job_id)
            if dispatch_context is None:
                dispatch_context = self._scenario_dispatch_context(runtime, event)

        # The catalog-heavy LLM call and formation-domain writes deliberately
        # happen outside runtime.lock. Durable per-group inbox serialization and
        # formation revision checks protect ordering without blocking unrelated
        # state reads or other runtime-lock users.
        def discarded_after_reset():
            # A reset invalidates in-flight semantic work. Do not emit an old
            # card or send the discarded request into the ordinary task engine.
            return {"schemaVersion": "1.0", "eventId": event.event_id,
                    "group": self._public_runtime(runtime), "duplicate": False,
                    "handled": True, "discarded": True, "reason": "participant_group_reset",
                    "scenarioType": GROUP_FORMATION_SCENARIO_TYPE,
                    "emittedOutboxIds": [], "processedAt": _now()}

        def formation_context_current():
            service = self.participant_formation_service
            return service is None or service.repository.is_context_current(dispatch_context)

        try:
            if _card_confirmation is not None:
                from .group_formation.card_confirmation import dispatch_card_confirmation
                module = self.special_scenario_gateway.registry.get(GROUP_FORMATION_SCENARIO_TYPE)
                result = await asyncio.to_thread(dispatch_card_confirmation, module, dispatch_context, _card_confirmation)
            else:
                result = await self.special_scenario_gateway.dispatch_module_async(
                    GROUP_FORMATION_SCENARIO_TYPE,
                    dispatch_context,
                    force_mock=event.force_mock,
                )
        except ValueError as exc:
            if str(exc) != "participant_group_reset":
                raise
            return discarded_after_reset()
        if not formation_context_current():
            return discarded_after_reset()
        if result is None:
            if fallback_to_core:
                return await self.ingest_im_event(
                    event,
                    processing_job_id=processing_job_id,
                    processing_worker_id=processing_worker_id,
                    excluded_special_scenario_types=frozenset({
                        GROUP_FORMATION_SCENARIO_TYPE,
                    }),
                    _participant_reset_generation=(dispatch_context.external_context.get("participantResetGeneration")
                        if self.participant_formation_service is not None else None),
                )
            return {
                "schemaVersion": "1.0",
                "eventId": event.event_id,
                "group": self._public_runtime(runtime),
                "duplicate": False,
                "handled": False,
                "scenarioType": GROUP_FORMATION_SCENARIO_TYPE,
                "processedAt": _now(),
            }

        async with runtime.lock:
            if not formation_context_current():
                return discarded_after_reset()
            replay = self.store.get_idempotent_response(idempotency_key)
            if replay is not None:
                if _card_confirmation is not None:
                    _card_confirmation.validate_replay(replay, dispatch_context)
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
                    _member_to_engine(item.model_dump(by_alias=True))
                    for item in event.members
                ]
                runtime.engine.set_group_members(runtime.group_members)
            if event.conversation.name:
                runtime.display_name = event.conversation.name
            if event.conversation.metadata:
                runtime.metadata["conversation"] = copy.deepcopy(
                    event.conversation.metadata
                )
            before = copy.deepcopy(runtime.engine.snapshot())
            previous_metadata = copy.deepcopy(runtime.metadata)
            try:
                analysis = self._render_special_scenario_result(
                    runtime,
                    event,
                    result,
                )
                context_meta = {
                    "mode": "special_scenario_standalone",
                    "contextVersion": (
                        runtime.context.get("contextVersion")
                        or runtime.context.get("context_version")
                        or "0"
                    ),
                }
                runtime.updated_at = _now()
                runtime.metadata.update({
                    "lastTraceId": event.trace_id,
                    "lastEventId": event.event_id,
                    "contextResolution": context_meta,
                })
                if event.sequence is not None:
                    runtime.metadata["lastSequence"] = event.sequence
                after = runtime.engine.snapshot()
                outbox_items = self._derive_outbox(
                    runtime,
                    event,
                    analysis,
                    before,
                    after,
                )

                def build_response(outbox_ids: list[str]) -> dict[str, Any]:
                    return {
                        "schemaVersion": "1.0",
                        "eventId": event.event_id,
                        "group": self._public_runtime(runtime),
                        "duplicate": False,
                        "handled": True,
                        "scenarioType": GROUP_FORMATION_SCENARIO_TYPE,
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
                    processing_job_id=processing_job_id,
                    processing_worker_id=processing_worker_id,
                )
            except Exception:
                runtime.engine.store.restore(before)
                runtime.engine.set_group_members(runtime.group_members)
                runtime.metadata = previous_metadata
                raise

    def _group_formation_analysis(
        self,
        runtime: GroupRuntime,
        event: IMMessageEvent,
    ) -> dict[str, Any] | None:
        """Backward-compatible alias for callers predating the unified gateway."""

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
        """Backward-compatible alias for callers predating the unified gateway."""

        return await self._special_scenario_analysis_async(runtime, event)

    async def _special_scenario_analysis_async(
        self,
        runtime: GroupRuntime,
        event: IMMessageEvent,
        *,
        excluded_scenario_types: frozenset[str] = frozenset(),
    ) -> dict[str, Any] | None:
        result = await self.special_scenario_gateway.dispatch_async(
            self._scenario_dispatch_context(runtime, event),
            force_mock=event.force_mock,
            excluded_scenario_types=excluded_scenario_types,
        )
        if result is None:
            return None
        return self._render_special_scenario_result(runtime, event, result)

    def _scenario_dispatch_context(
        self,
        runtime: GroupRuntime,
        event: IMMessageEvent,
    ) -> ScenarioDispatchContext:
        permissions = event.sender.metadata.get("permissions")
        requester_permissions = (
            tuple(
                str(item)
                for item in permissions
                if str(item or "").strip()
            )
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
        trusted_attachment_summaries = event.content.metadata.get(
            "trustedAttachmentSummaries"
        )
        attachment_summaries = (
            [
                " ".join(str(item).split())[:2_000]
                for item in trusted_attachment_summaries[:5]
                if str(item or "").strip()
            ]
            if isinstance(trusted_attachment_summaries, list)
            else []
        )
        scenario_text = event.content.text
        if attachment_summaries:
            scenario_text = "\n".join((
                scenario_text,
                "可信附件摘要：",
                *attachment_summaries,
            )).strip()
        external_context = copy.deepcopy(runtime.context)
        # Structured card commands are scoped by the current event, never by
        # a remembered draft or the generic intent parser.
        external_context.pop("participantMemberEditor", None)
        member_editor = event.content.metadata.get("participantMemberEditor")
        if isinstance(member_editor, dict):
            external_context["participantMemberEditor"] = copy.deepcopy(member_editor)
            members = tuple(copy.deepcopy(runtime.group_members))
        # Read-only scenario adapter: the generic intent model and pipeline are unchanged.
        if self.participant_formation_service is not None:
            from .group_formation.continuation import reply_binding
            external_context["participantResetGeneration"] = (
                self.participant_formation_service.repository.group_generation(runtime.group_key))
            external_context["participantRecentConversation"] = [
                {"messageId": item.get("id"), "authorId": item.get("authorId"),
                 "author": item.get("author"),
                 "timestamp": item.get("timestamp"),
                 "text": str(item.get("text") or "")[:300]}
                for item in runtime.engine.store.get_recent_messages(limit=6)
                if item.get("id") != event.message_id
            ]
            # Replace any untrusted same-named context field with a server lookup.
            external_context["participantReply"] = reply_binding(
                self.store, runtime.group_key, event.content.reply_to_message_id)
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
            text=scenario_text,
            reply_to_message_id=event.content.reply_to_message_id,
            has_attachments=(
                bool(event.content.attachments)
                and not attachment_summaries
            ),
            group_members=members,
            group_metadata=conversation_metadata,
            external_context=external_context,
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
                "messageVersion": event.message_version,
                "lifecycleStatus": "active",
                "sourceEventType": event.event_type,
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
        result = self.special_scenario_gateway.stats()
        if self.participant_formation_service is not None:
            result["participantContinuation"] = dict(self.participant_formation_service.continuation_metrics)
        return result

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

    def _group_provisioning_analysis(
        self,
        runtime: GroupRuntime,
        event: IMMessageEvent,
        *,
        plan: GroupProvisioningPlan | None,
        content: str,
        reason_codes: list[str],
    ) -> dict[str, Any]:
        metadata = {
            **event.content.metadata,
            "attachments": event.content.attachments,
            "traceId": event.trace_id,
            "messageVersion": event.message_version,
            "lifecycleStatus": "active",
            "sourceEventType": event.event_type,
        }
        if plan is not None:
            metadata.update({
                "groupFormationSessionId": plan.session_id,
                "groupProvisioningPlanId": plan.id,
            })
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
            "metadata": metadata,
        })
        runtime.engine.store.add_message(message)
        runtime.engine.store.metrics["analyzedMessages"] += 1
        decision = {
            "id": f"decision_group_provisioning_{event.message_id}",
            "at": _now(),
            "message_id": event.message_id,
            "action": "provision_agent_group",
            "external_action": "group_message",
            "internal_policy": "execute" if plan is not None else "clarify",
            "state_effect": "group_provisioning",
            "should_speak": True,
            "target_scope": "group",
            "message_draft": content,
            "reason": "phase-three controlled Agent group provisioning",
            "reason_codes": reason_codes,
            "confidence": 1,
            "source": "group_provisioning",
        }
        runtime.engine.store._push_decision(decision)
        result = {
            "message": message.model_dump(by_alias=True),
            "prefilter": {
                "shouldAnalyze": True,
                "matchedSignals": ["group_provisioning"],
                "hardSkip": False,
                "reason": "group_provisioning_confirmation",
            },
            "routing": {
                "route": "group_provisioning",
                "reasonCodes": reason_codes,
                "confidence": 1,
                "contextBudget": "small",
                "shouldAnalyze": True,
            },
            "routing_context": {},
            "analyzed": True,
            "decision": decision,
            "snapshot": runtime.engine.snapshot(),
        }
        if plan is not None:
            result["routing_context"] = {
                "groupFormationSessionId": plan.session_id,
                "groupProvisioningPlanId": plan.id,
                "planRevision": plan.revision,
            }
            result["groupProvisioning"] = plan.model_dump(by_alias=True)
        return result

    def _group_formation_clarification_analysis(
        self,
        runtime: GroupRuntime,
        event: IMMessageEvent,
        *,
        session_id: str,
        content: str,
    ) -> dict[str, Any]:
        message = ChatMessage.model_validate({
            "id": event.message_id,
            "groupId": runtime.group_id,
            "author": event.sender.display_name,
            "authorId": event.sender.id,
            "authorType": event.sender.actor_type,
            "text": event.content.text,
            "timestamp": event.timestamp,
            "replyToMessageId": event.content.reply_to_message_id,
            "metadata": {
                **event.content.metadata,
                "groupFormationSessionId": session_id,
            },
        })
        runtime.engine.store.add_message(message)
        runtime.engine.store.metrics["analyzedMessages"] += 1
        decision = {
            "id": f"decision_group_formation_{event.message_id}",
            "at": _now(),
            "message_id": event.message_id,
            "action": "ask_clarification",
            "external_action": "group_message",
            "internal_policy": "clarify",
            "state_effect": "none",
            "should_speak": True,
            "target_scope": "group",
            "message_draft": content,
            "reason": "group formation feedback is ambiguous",
            "reason_codes": ["group_formation_feedback_ambiguous"],
            "confidence": 1,
            "source": "group_formation",
        }
        runtime.engine.store._push_decision(decision)
        return {
            "message": message.model_dump(by_alias=True),
            "routing": {"route": "group_formation", "shouldAnalyze": True},
            "routing_context": {"groupFormationSessionId": session_id},
            "prefilter": {"shouldAnalyze": True, "hardSkip": False},
            "analyzed": True,
            "decision": decision,
            "snapshot": runtime.engine.snapshot(),
        }

    async def ingest_im_event_batch(
        self,
        events: list[IMMessageEvent],
        *,
        processing_job_ids: list[str],
        processing_worker_id: str,
        batch_id: str,
        analysis_mode: str = "micro_batch",
        fallback_reason: str | None = None,
        failure_meta: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """Analyze and atomically commit one ordered message-created cohort.

        ``strict_serial_fallback`` keeps provider calls serial while staging all
        external effects until the cohort's final state is known.
        """
        for event in events:
            ensure_mock_allowed(force_mock=event.force_mock)
        if len(events) < 2 or len(events) != len(processing_job_ids):
            raise ValueError("invalid_processing_batch")
        if any(event.event_type != "message.created" for event in events):
            raise ValueError("batch_only_supports_message_created")
        first = events[0]
        runtime = self.ensure_group(
            tenant_id=first.tenant_id,
            platform=first.platform,
            group_id=first.conversation.id,
            display_name=first.conversation.name,
            group_members=[
                item.model_dump(by_alias=True)
                for item in first.members
            ],
            metadata=first.conversation.metadata,
        )
        if any(
            (
                event.tenant_id,
                event.platform,
                event.conversation.id,
            )
            != (first.tenant_id, first.platform, first.conversation.id)
            for event in events
        ):
            raise ValueError("batch_group_mismatch")

        async with runtime.lock:
            last_sequence = runtime.metadata.get("lastSequence")
            expected = last_sequence + 1 if isinstance(last_sequence, int) else None
            for event in events:
                if event.sequence is not None and expected is not None:
                    if event.sequence != expected:
                        raise OutOfOrderEventError(expected, event.sequence)
                    expected += 1

            previous_group_members = copy.deepcopy(runtime.group_members)
            previous_display_name = runtime.display_name
            previous_context = copy.deepcopy(runtime.context)
            previous_metadata = copy.deepcopy(runtime.metadata)
            before_batch = copy.deepcopy(runtime.engine.snapshot())
            try:
                if first.members:
                    runtime.group_members = [
                        _member_to_engine(item.model_dump(by_alias=True))
                        for item in first.members
                    ]
                    runtime.engine.set_group_members(runtime.group_members)
                if first.conversation.name:
                    runtime.display_name = first.conversation.name
                if first.conversation.metadata:
                    runtime.metadata["conversation"] = copy.deepcopy(
                        first.conversation.metadata
                    )

                context, context_meta = await self.context_provider.resolve(
                    runtime,
                    events[-1],
                )
                raw_messages = [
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
                            "messageVersion": event.message_version,
                            "sequence": event.sequence,
                            "lifecycleStatus": "active",
                            "sourceEventType": event.event_type,
                            "batchId": batch_id,
                        },
                    )
                    for event in events
                ]
                if analysis_mode == "micro_batch":
                    batch_analysis = await runtime.engine.ingest_message_batch(
                        raw_messages,
                        force_mock=all(event.force_mock for event in events),
                        external_context=context,
                        batch_id=batch_id,
                    )
                elif analysis_mode == "strict_serial_fallback":
                    projected_items: list[dict[str, Any]] = []
                    for index, raw_message in enumerate(raw_messages):
                        before_message = copy.deepcopy(runtime.engine.snapshot())
                        analysis = await runtime.engine.ingest_message(
                            raw_message,
                            force_mock=events[index].force_mock,
                            external_context=context,
                        )
                        projected_items.append({
                            "messageId": events[index].message_id,
                            "sequence": events[index].sequence,
                            "before": before_message,
                            "analysis": analysis,
                            "after": copy.deepcopy(runtime.engine.snapshot()),
                        })
                    runtime.engine.finalize_projected_batch(projected_items)
                    batch_analysis = {
                        "schemaVersion": "1.0",
                        "batchId": batch_id,
                        "analysisMode": analysis_mode,
                        "batchSize": len(events),
                        "items": projected_items,
                        "snapshot": runtime.engine.snapshot(),
                        "model": {
                            "fallback_reason": fallback_reason,
                            "failure_meta": copy.deepcopy(failure_meta),
                        },
                    }
                else:
                    raise ValueError(f"unsupported_batch_analysis_mode:{analysis_mode}")
                runtime.updated_at = _now()
                last_event = events[-1]
                runtime.metadata.update({
                    "lastTraceId": last_event.trace_id,
                    "lastEventId": last_event.event_id,
                    "contextResolution": context_meta,
                        "lastProcessingBatch": {
                            "batchId": batch_id,
                            "batchSize": len(events),
                            "analysisMode": analysis_mode,
                            **(
                                {"fallbackReason": fallback_reason}
                                if fallback_reason
                                else {}
                            ),
                        },
                })
                if last_event.sequence is not None:
                    runtime.metadata["lastSequence"] = last_event.sequence

                commit_items: list[dict[str, Any]] = []
                for event, projected in zip(
                    events,
                    batch_analysis["items"],
                    strict=True,
                ):
                    analysis = projected["analysis"]
                    outbox_items = self._derive_outbox(
                        runtime,
                        event,
                        analysis,
                        projected["before"],
                        projected["after"],
                    )
                    response = {
                        "schemaVersion": "1.0",
                        "eventId": event.event_id,
                        "group": self._public_runtime(runtime),
                        "duplicate": False,
                        "analysis": analysis,
                        "context": context_meta,
                        "processingBatch": {
                            "batchId": batch_id,
                            "batchSize": len(events),
                            "batchIndex": len(commit_items),
                            "analysisMode": analysis_mode,
                            **(
                                {"fallbackReason": fallback_reason}
                                if fallback_reason
                                else {}
                            ),
                            **(
                                {"failureMeta": copy.deepcopy(failure_meta)}
                                if failure_meta
                                else {}
                            ),
                        },
                        "emittedOutboxIds": [],
                        "processedAt": _now(),
                    }
                    commit_items.append({
                        "processing_job_id": processing_job_ids[len(commit_items)],
                        "idempotency_key": (
                            f"im:{runtime.group_key}:{event.event_id}"
                        ),
                        "message_id": event.message_id,
                        "response": response,
                        "outbox_items": outbox_items,
                    })
                self._finalize_batch_external_outbox(
                    commit_items,
                    batch_analysis["snapshot"],
                )
                return self.store.commit_processing_batch_result(
                    group_record=self._group_record(runtime),
                    items=commit_items,
                    processing_worker_id=processing_worker_id,
                )
            except Exception:
                runtime.engine.store.restore(before_batch)
                runtime.group_members = previous_group_members
                runtime.engine.set_group_members(previous_group_members)
                runtime.display_name = previous_display_name
                runtime.context = previous_context
                runtime.metadata = previous_metadata
                raise

    async def apply_message_recall(
        self,
        event: IMMessageEvent,
        *,
        processing_job_id: str | None = None,
        processing_worker_id: str | None = None,
    ) -> dict[str, Any]:
        """Apply a recall as a compensating event instead of deleting history."""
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

            before = copy.deepcopy(runtime.engine.snapshot())
            previous_metadata = copy.deepcopy(runtime.metadata)
            try:
                affected = self._invalidate_recalled_message(
                    runtime,
                    event.message_id,
                    message_version=event.message_version,
                    recall_event_id=event.event_id,
                    recalled_at=event.timestamp,
                )
                runtime.updated_at = _now()
                runtime.metadata.update({
                    "lastTraceId": event.trace_id,
                    "lastEventId": event.event_id,
                })
                if event.sequence is not None:
                    runtime.metadata["lastSequence"] = event.sequence
                after = runtime.engine.snapshot()
                outbox_items = [{
                    "channel": "memory",
                    "event_type": "gm.conversation.message-recalled",
                    "payload": {
                        "schemaVersion": "1.0",
                        "group": self._public_runtime(runtime),
                        "traceId": event.trace_id,
                        "sourceMessageId": event.message_id,
                        "messageVersion": event.message_version,
                        "affected": affected,
                    },
                }]
                outbox_items.extend(self._task_change_outbox(runtime, event, before, after))
                if affected["taskIds"] or affected["agentTaskIds"]:
                    outbox_items.append({
                        "channel": "task",
                        "event_type": "gm.task.revalidation-requested",
                        "payload": {
                            "schemaVersion": "1.0",
                            "group": self._public_runtime(runtime),
                            "sourceMessageId": event.message_id,
                            "messageVersion": event.message_version,
                            "taskIds": affected["taskIds"],
                            "agentTaskIds": affected["agentTaskIds"],
                            "reason": "source_message_recalled",
                        },
                    })

                def build_response(outbox_ids: list[str]) -> dict[str, Any]:
                    return {
                        "schemaVersion": "1.0",
                        "eventId": event.event_id,
                        "eventType": event.event_type,
                        "group": self._public_runtime(runtime),
                        "messageId": event.message_id,
                        "messageVersion": event.message_version,
                        "duplicate": False,
                        "affected": affected,
                        "emittedOutboxIds": outbox_ids,
                        "processedAt": _now(),
                    }

                return self.store.commit_processing_result(
                    group_record=self._group_record(runtime),
                    idempotency_key=idempotency_key,
                    message_id=event.message_id,
                    response_factory=build_response,
                    outbox_items=outbox_items,
                    processing_job_id=processing_job_id,
                    processing_worker_id=processing_worker_id,
                )
            except Exception:
                runtime.engine.store.restore(before)
                runtime.engine.set_group_members(runtime.group_members)
                runtime.metadata = previous_metadata
                raise

    @staticmethod
    def _invalidate_recalled_message(
        runtime: GroupRuntime,
        message_id: str,
        *,
        message_version: int,
        recall_event_id: str,
        recalled_at: str,
    ) -> dict[str, list[str]]:
        store = runtime.engine.store
        for message in store.messages:
            if str(message.get("id") or "") != message_id:
                continue
            metadata = message.setdefault("metadata", {})
            persisted_version = int(metadata.get("messageVersion") or 1)
            if persisted_version <= message_version:
                metadata.update({
                    "lifecycleStatus": "recalled",
                    "recallEventId": recall_event_id,
                    "recalledAt": recalled_at,
                })

        affected_candidate_ids: list[str] = []
        for candidate in store.candidates:
            event = candidate.get("event") if isinstance(candidate.get("event"), dict) else {}
            evidence = {
                str(value)
                for value in event.get("evidence_message_ids") or []
                if value
            }
            field_items = candidate.get("field_items") or candidate.get("fieldItems") or []
            sourced = any(
                isinstance(item, dict)
                and (
                    str(item.get("source_message_id") or "") == message_id
                    or message_id in {
                        str(value)
                        for value in item.get("evidence_message_ids") or []
                    }
                )
                for item in field_items
            )
            if message_id not in evidence and not sourced:
                continue
            candidate_id = str(candidate.get("id") or "")
            if candidate_id:
                affected_candidate_ids.append(candidate_id)
            candidate["evidence_revalidation_required"] = True
            candidate["invalidated_by_message_id"] = message_id
            candidate["invalidated_at"] = recalled_at
            if candidate.get("status") == "pending":
                candidate["status"] = "ignored"
                candidate["track_state"] = "ignored"
                candidate["promotion_status"] = "rejected"
                candidate["promotion_blockers"] = [
                    "source_message_recalled",
                ]

        affected_task_ids: list[str] = []
        for task_id, task in store.tasks.items():
            evidence = {
                str(value)
                for value in task.get("evidence_message_ids") or []
                if value
            }
            if message_id not in evidence:
                continue
            affected_task_ids.append(str(task_id))
            task["evidence_revalidation_required"] = True
            task["invalidated_by_message_id"] = message_id
            task.setdefault("history", []).append({
                "event_type": "source_message_recalled",
                "message_id": message_id,
                "message_version": message_version,
                "at": recalled_at,
            })
            if (
                len(evidence) <= 1
                and str(task.get("status") or "") not in {
                    "running",
                    "completed",
                    "failed",
                    "cancelled",
                }
            ):
                task["status"] = "cancelled"
                task["cancellation_reason"] = "source_message_recalled"

        affected_agent_task_ids: list[str] = []
        affected_candidates = set(affected_candidate_ids)
        affected_tasks = set(affected_task_ids)
        for agent_task in store.agent_tasks:
            task_evidence = {
                str(value)
                for value in agent_task.get("evidence_message_ids") or []
                if value
            }
            if (
                str(agent_task.get("source_track_id") or "") not in affected_candidates
                and str(agent_task.get("source_task_id") or "") not in affected_tasks
                and message_id not in task_evidence
            ):
                continue
            agent_task_id = str(agent_task.get("id") or "")
            if agent_task_id:
                affected_agent_task_ids.append(agent_task_id)
            if str(agent_task.get("status") or "") not in {
                "running",
                "completed",
                "failed",
                "cancelled",
            }:
                agent_task["status"] = "cancelled"
                agent_task["planning_ready"] = False
                agent_task["cancellation_reason"] = "source_message_recalled"
                agent_task["updated_at"] = recalled_at

        return {
            "candidateIds": affected_candidate_ids,
            "taskIds": affected_task_ids,
            "agentTaskIds": affected_agent_task_ids,
        }

    async def ingest_legacy(
        self,
        message: ChatMessageIn,
        *,
        group_key: str | None = None,
        force_mock: bool = False,
    ) -> dict[str, Any]:
        ensure_mock_allowed(force_mock=force_mock)
        runtime = await self.refresh_runtime_if_shared(group_key or self.default_group_key)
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
        runtime = await self.refresh_runtime_if_shared(group_key or self.default_group_key)
        async with runtime.lock:
            if self.participant_formation_service is not None:
                self.participant_formation_service.repository.reset_group(runtime.group_key)
            runtime.engine.reset()
            runtime.context = {}
            for key in ("lastSequence", "lastTraceId", "lastEventId", "contextResolution"):
                runtime.metadata.pop(key, None)
            runtime.updated_at = _now()
            self.store.delete_group(runtime.group_key)
            self._persist(runtime)
        return self.state(runtime.group_key)

    async def delete_group(self, group_key: str) -> dict[str, Any]:
        if group_key == self.default_group_key:
            raise ValueError("default_group_cannot_be_deleted")
        runtime = await self.refresh_runtime_if_shared(group_key)
        async with runtime.lock:
            if self.participant_formation_service is not None:
                self.participant_formation_service.repository.reset_group(group_key)
            self.store.delete_group(group_key)
        with self._registry_lock:
            self._runtimes.pop(group_key, None)
        return {
            "schemaVersion": "1.0",
            "groupKey": group_key,
            "deleted": True,
            "deletedAt": _now(),
        }

    async def update_members(self, group_key: str, members: list[dict[str, Any]]) -> dict[str, Any]:
        runtime = await self.refresh_runtime_if_shared(group_key)
        async with runtime.lock:
            runtime.group_members = [_member_to_engine(item) for item in members]
            runtime.engine.set_group_members(runtime.group_members)
            runtime.updated_at = _now()
            self._persist(runtime)
        return self.state(group_key)

    async def update_simulator_scenario(
        self,
        group_key: str,
        *,
        preset_id: str | None,
        preset_source: str | None,
        title: str | None,
        description: str | None,
        tags: list[str] | None = None,
    ) -> dict[str, Any]:
        """Persist the scenario identity independently from browser state."""
        runtime = await self.refresh_runtime_if_shared(group_key)
        async with runtime.lock:
            if preset_id:
                runtime.metadata["simulatorProfileId"] = preset_id
            else:
                runtime.metadata.pop("simulatorProfileId", None)
            if preset_source:
                runtime.metadata["simulatorPresetSource"] = preset_source
            else:
                runtime.metadata.pop("simulatorPresetSource", None)
            if title:
                runtime.metadata["simulatorTitle"] = title
                runtime.display_name = title
            else:
                runtime.metadata.pop("simulatorTitle", None)
            if description:
                runtime.metadata["simulatorDescription"] = description
            else:
                runtime.metadata.pop("simulatorDescription", None)
            runtime.metadata["simulatorTags"] = list(tags or [])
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
        runtime = await self.refresh_runtime_if_shared(group_key)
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
        runtime = await self.refresh_runtime_if_shared(group_key)
        async with runtime.lock:
            before = copy.deepcopy(runtime.engine.snapshot())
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
        runtime = await self.refresh_runtime_if_shared(group_key)
        async with runtime.lock:
            before = copy.deepcopy(runtime.engine.snapshot())
            result = runtime.engine.confirm_agent_task(
                agent_task_id,
                actor=actor,
                reason=reason,
            )
            after = runtime.engine.snapshot()
            runtime.updated_at = _now()
            outbox_items = self._task_change_outbox(
                runtime,
                None,
                before,
                after,
            )
            idempotency_key = (
                f"agent-task-confirm:{runtime.group_key}:{agent_task_id}:"
                f"{_agent_task_status(before, agent_task_id)}"
            )

            def build_response(outbox_ids: list[str]) -> dict[str, Any]:
                return {
                    **result,
                    "emittedOutboxIds": outbox_ids,
                }

            return self.store.commit_processing_result(
                group_record=self._group_record(runtime),
                idempotency_key=idempotency_key,
                message_id=None,
                response_factory=build_response,
                outbox_items=outbox_items,
            )

    async def apply_agent_task_plan_event(
        self,
        event: AgentTaskPlanEvent,
    ) -> dict[str, Any]:
        runtime = self.get_runtime(str(event.group_key))
        runtime = await self.refresh_runtime_if_shared(runtime.group_key)
        idempotency_key = f"agent-task-plan:{event.event_id}"
        async with runtime.lock:
            replay = self.store.get_idempotent_response(idempotency_key)
            if replay is not None:
                replay = copy.deepcopy(replay)
                replay["duplicate"] = True
                return replay
            agent_task = next(
                (
                    item
                    for item in runtime.engine.store.agent_tasks
                    if str(item.get("id") or "") == event.agent_task_id
                ),
                None,
            )
            if agent_task is None:
                raise KeyError(event.agent_task_id)
            expected_revision = str(
                event.metadata.get("sourceRevision") or ""
            )
            if (
                expected_revision
                and expected_revision != agent_task_revision(agent_task)
            ):
                raise ValueError("stale_agent_task_revision")

            now = _now()
            plan = {
                "event_id": event.event_id,
                "status": event.status,
                "plan_id": event.plan_id,
                "plan_version": event.plan_version,
                "graph_id": event.graph_id,
                "graph_sha256": event.graph_sha256,
                "graph_uri": event.graph_uri,
                "planning_mode": event.planning_mode,
                "planning_strategy": event.planning_strategy,
                "validation": copy.deepcopy(event.validation),
                "error": event.error,
                "actor": event.actor,
                "occurred_at": event.occurred_at,
                "metadata": copy.deepcopy(event.metadata),
            }
            agent_task["planning"] = plan
            agent_task["planning_ready"] = False
            agent_task["dispatch_ready"] = (
                event.status == "planned" and event.dispatch_ready
            )
            agent_task["updated_at"] = now
            agent_task.setdefault("provenance_history", []).append({
                "at": now,
                "event_id": event.event_id,
                "record_action": (
                    "planning_completed"
                    if event.status == "planned"
                    else "planning_blocked"
                ),
                "actor": event.actor,
                "graph_sha256": event.graph_sha256,
            })
            if event.status == "planned":
                agent_task.pop("planning_error", None)
                agent_task.update({
                    "status": (
                        "ready_to_dispatch"
                        if event.dispatch_ready
                        else "awaiting_dispatch_authorization"
                    ),
                    "plan_id": event.plan_id,
                    "plan_version": event.plan_version,
                    "graph_id": event.graph_id,
                    "graph_sha256": event.graph_sha256,
                    "graph_uri": event.graph_uri,
                })
            else:
                agent_task["status"] = "planning_blocked"
                agent_task["planning_error"] = event.error

            runtime.updated_at = now
            outbox_items = [{
                "channel": "memory",
                "event_type": "gm.agent-task.plan-observed",
                "payload": {
                    "schemaVersion": "1.0",
                    "group": self._public_runtime(runtime),
                    "planEvent": event.model_dump(by_alias=True),
                    "agentTask": copy.deepcopy(agent_task),
                },
            }]
            if event.status == "planned" and event.dispatch_ready:
                outbox_items.append({
                    "channel": "task",
                    "event_type": "gm.agent-task.dispatch-requested",
                    "payload": {
                        "schemaVersion": "1.0",
                        "group": self._public_runtime(runtime),
                        "sourceMessageId": agent_task.get("message_id"),
                        "requiresHumanConfirmation": False,
                        "agentTask": copy.deepcopy(agent_task),
                    },
                })
            elif event.status == "blocked":
                outbox_items.append({
                    "channel": "task",
                    "event_type": "gm.agent-task.planning-blocked",
                    "payload": {
                        "schemaVersion": "1.0",
                        "group": self._public_runtime(runtime),
                        "requiresHumanConfirmation": True,
                        "agentTask": copy.deepcopy(agent_task),
                    },
                })

            def build_response(outbox_ids: list[str]) -> dict[str, Any]:
                return {
                    "schemaVersion": "1.0",
                    "eventId": event.event_id,
                    "group": self._public_runtime(runtime),
                    "agentTask": copy.deepcopy(agent_task),
                    "duplicate": False,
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
        runtime = await self.refresh_runtime_if_shared(runtime.group_key)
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

    async def apply_goal_execution_event(self, event: GoalExecutionEvent) -> dict[str, Any]:
        runtime = (
            self.get_runtime(event.group_key)
            if event.group_key
            else self.ensure_group(
                tenant_id=event.tenant_id,
                platform=event.platform,
                group_id=str(event.group_id),
            )
        )
        runtime = await self.refresh_runtime_if_shared(runtime.group_key)
        idempotency_key = f"goal:{runtime.group_key}:{event.event_id}"
        async with runtime.lock:
            replay = self.store.get_idempotent_response(idempotency_key)
            if replay is not None:
                replay = copy.deepcopy(replay)
                replay["duplicate"] = True
                return replay
            changed = self._apply_goal_execution_state(runtime, event)
            if not changed:
                raise KeyError(event.goal_id)
            runtime.updated_at = _now()
            goal = changed["goal"]
            outbox_items = [{
                "channel": "memory",
                "event_type": "gm.goal-execution.observed",
                "payload": {
                    "schemaVersion": "1.0",
                    "group": self._public_runtime(runtime),
                    "executionEvent": event.model_dump(by_alias=True),
                    "changed": changed,
                },
            }]
            if (
                not changed.get("stale")
                and event.status in {"completed", "blocked", "failed"}
            ):
                if event.status == "completed":
                    result = event.result or {}
                    detail = str(
                        result.get("answer")
                        or result.get("message")
                        or result.get("summary")
                        or "处理完成。"
                    )
                    content = detail
                    interaction_type = "completed"
                    reason_codes: list[str] = []
                else:
                    detail = event.error or str(
                        (event.result or {}).get("summary")
                        or "未提供原因"
                    )
                    label = "阻塞" if event.status == "blocked" else "失败"
                    content = f"“{goal.get('goal') or '当前请求'}”处理{label}：{detail}。"
                    interaction_type = event.status
                    reason_codes = ["risk_or_blocker", "collaboration_value"]
                outbox_items.append({
                    "channel": "im",
                    "event_type": "gm.collaboration.requested",
                    "payload": {
                        "schemaVersion": "1.0",
                        "group": self._public_runtime(runtime),
                        "goalId": event.goal_id,
                        "mode": "group_message",
                        "targetScope": "group",
                        "replyToMessageId": goal.get("reply_to_message_id"),
                        "interactionType": interaction_type,
                        "content": content,
                        "reasonCodes": reason_codes,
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
        merge_result = analysis.get("merge_result") or {}
        action_plan = merge_result.get("actionPlan") or merge_result.get("action_plan") or {}
        formation = analysis.get("groupFormation") or {}
        formation_context = (
            {
                "sessionId": formation.get("id"),
                "status": formation.get("status"),
                "revision": formation.get("revision"),
                "recommendationRevision": formation.get("recommendationRevision"),
            }
            if isinstance(formation, dict) and formation.get("id")
            else None
        )
        provisioning = analysis.get("groupProvisioning") or {}
        provisioning_context = (
            {
                "planId": provisioning.get("id"),
                "sessionId": provisioning.get("sessionId"),
                "status": provisioning.get("status"),
                "revision": provisioning.get("revision"),
                "externalGroupId": provisioning.get("externalGroupId"),
                "groupKey": provisioning.get("groupKey"),
            }
            if isinstance(provisioning, dict) and provisioning.get("id")
            else None
        )
        special_scenario = analysis.get("specialScenario")
        participant_draft = analysis.get("groupDraft")
        special_scenario_context = (
            copy.deepcopy(special_scenario)
            if isinstance(special_scenario, dict)
            and special_scenario.get("scenarioType")
            else None
        )
        goal_outbox = self._goal_action_outbox(
            runtime,
            event,
            action_plan,
        )
        has_goal_interaction = any(
            item.get("event_type") == "gm.collaboration.requested"
            for item in goal_outbox
        )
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
                    **(
                        {"groupFormationSession": formation_context}
                        if formation_context is not None
                        else {}
                    ),
                    **(
                        {"groupProvisioningPlan": provisioning_context}
                        if provisioning_context is not None
                        else {}
                    ),
                    **(
                        {"specialScenario": special_scenario_context}
                        if special_scenario_context is not None
                        else {}
                    ),
                },
            },
        }]
        external_action = str(decision.get("external_action") or decision.get("externalAction") or "none")
        message_draft = decision.get("message_draft") or decision.get("messageDraft")
        if (
            not has_goal_interaction
            and bool(decision.get("should_speak") or decision.get("shouldSpeak"))
            and external_action in {
                "group_message",
                "private_message",
                "suggest_agent",
                "escalate",
                "dispatch_agent",
            }
            and message_draft
        ):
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
                    **({"groupDraft": copy.deepcopy(participant_draft)} if participant_draft else {}),
                    "reason": decision.get("reason"),
                    "reasonCodes": decision.get("reason_codes") or decision.get("reasonCodes") or [],
                    "confidence": decision.get("confidence"),
                    **(
                        {"groupFormationSession": formation_context}
                        if formation_context is not None
                        else {}
                    ),
                    **(
                        {"groupProvisioningPlan": provisioning_context}
                        if provisioning_context is not None
                        else {}
                    ),
                    **(
                        {"specialScenario": special_scenario_context}
                        if special_scenario_context is not None
                        else {}
                    ),
                },
            })
        items.extend(goal_outbox)
        items.extend(self._task_change_outbox(runtime, event, before, after))
        return items

    def _goal_action_outbox(
        self,
        runtime: GroupRuntime,
        event: IMMessageEvent,
        action_plan: dict[str, Any],
    ) -> list[dict[str, Any]]:
        if not isinstance(action_plan, dict):
            return []
        goals = {
            str(goal.get("id")): goal
            for goal in runtime.engine.store.goal_tracks
            if isinstance(goal, dict) and goal.get("id")
        }
        items: list[dict[str, Any]] = []
        for command in action_plan.get("effective_execution_commands") or []:
            if not isinstance(command, dict):
                continue
            if (
                str(command.get("effect_authority") or "") == "agent_task"
                and command.get("projected_agent_task_id")
            ):
                # The durable Task/AgentTask lane owns this exact effect.  The
                # Goal command is retained for provenance and lifecycle
                # correlation only; emitting it here as well would dispatch
                # the same user commitment twice.
                continue
            command_type = str(command.get("command_type") or "")
            event_type = {
                "cancel_execution": "gm.goal-execution.cancel-requested",
                "suspend_execution": "gm.goal-execution.suspend-requested",
                "revise_execution": "gm.goal-execution.revision-requested",
                "amend_execution": "gm.goal-execution.revision-requested",
            }.get(command_type, "gm.goal-execution.requested")
            goal_id = str(command.get("goal_id") or "")
            items.append({
                "channel": "task",
                "event_type": event_type,
                "payload": {
                    "schemaVersion": "1.0",
                    "group": self._public_runtime(runtime),
                    "traceId": event.trace_id,
                    "sourceMessageId": event.message_id,
                    "goalId": goal_id,
                    "goal": copy.deepcopy(goals.get(goal_id)),
                    "command": copy.deepcopy(command),
                },
            })
        for interaction in action_plan.get("effective_interaction_commands") or []:
            if not isinstance(interaction, dict) or not interaction.get("content"):
                continue
            items.append({
                "channel": "im",
                "event_type": "gm.collaboration.requested",
                "payload": {
                    "schemaVersion": "1.0",
                    "group": self._public_runtime(runtime),
                    "traceId": event.trace_id,
                    "sourceMessageId": event.message_id,
                    "actionPlanId": action_plan.get("id"),
                    "interactionId": interaction.get("id"),
                    "goalId": interaction.get("goal_id"),
                    "mode": "group_message",
                    "targetScope": interaction.get("target_scope") or "group",
                    "replyToMessageId": interaction.get("reply_to_message_id"),
                    "interactionType": interaction.get("interaction_type"),
                    "content": interaction.get("content"),
                    "reason": "goal_interaction_policy",
                    "reasonCodes": [],
                    "confidence": 1,
                },
            })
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
                else "gm.agent-task.planning-requested"
                if status == "ready_to_plan" and agent_task.get("planning_ready")
                else "gm.agent-task.planning-blocked"
                if status == "planning_blocked"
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
    def _finalize_batch_external_outbox(
        commit_items: list[dict[str, Any]],
        final_snapshot: dict[str, Any],
    ) -> None:
        """Suppress intermediate task dispatches that are stale by batch end."""
        final_agent_tasks = {
            str(item.get("id")): item
            for item in (
                final_snapshot.get("agentTasks")
                or final_snapshot.get("agent_tasks")
                or []
            )
            if isinstance(item, dict) and item.get("id")
        }
        actionable_statuses = {
            "dispatched",
            "dispatch_ready",
            "ready",
            "ready_to_dispatch",
            "ready_to_plan",
            "planning_blocked",
            "pending_human_confirmation",
        }
        last_task_location: dict[str, tuple[int, int]] = {}
        for item_index, commit_item in enumerate(commit_items):
            outbox_items = commit_item.get("outbox_items") or []
            for outbox_index, outbox_item in enumerate(outbox_items):
                if outbox_item.get("event_type") not in {
                    "gm.agent-task.dispatch-requested",
                    "gm.agent-task.planning-requested",
                    "gm.agent-task.planning-blocked",
                    "gm.agent-task.proposed",
                }:
                    continue
                payload = outbox_item.get("payload") or {}
                agent_task = payload.get("agentTask") or {}
                task_id = str(agent_task.get("id") or "")
                if task_id:
                    last_task_location[task_id] = (item_index, outbox_index)

        for item_index, commit_item in enumerate(commit_items):
            retained: list[dict[str, Any]] = []
            for outbox_index, outbox_item in enumerate(
                commit_item.get("outbox_items") or []
            ):
                if outbox_item.get("event_type") not in {
                    "gm.agent-task.dispatch-requested",
                    "gm.agent-task.planning-requested",
                    "gm.agent-task.planning-blocked",
                    "gm.agent-task.proposed",
                }:
                    retained.append(outbox_item)
                    continue
                payload = outbox_item.get("payload") or {}
                task_id = str((payload.get("agentTask") or {}).get("id") or "")
                final_task = final_agent_tasks.get(task_id)
                if (
                    last_task_location.get(task_id) != (item_index, outbox_index)
                    or final_task is None
                    or str(final_task.get("status") or "") not in actionable_statuses
                ):
                    continue
                payload["agentTask"] = copy.deepcopy(final_task)
                retained.append(outbox_item)
            commit_item["outbox_items"] = retained

    @staticmethod
    def _apply_goal_execution_state(
        runtime: GroupRuntime,
        event: GoalExecutionEvent,
    ) -> dict[str, Any]:
        goal = next(
            (
                item
                for item in runtime.engine.store.goal_tracks
                if str(item.get("id")) == event.goal_id
            ),
            None,
        )
        if goal is None:
            return {}
        matched_commands: list[dict[str, Any]] = []
        for plan in runtime.engine.store.action_plans:
            for key in (
                "execution_commands",
                "effective_execution_commands",
            ):
                for command in plan.get(key) or []:
                    if (
                        str(command.get("id")) == event.command_id
                        and str(command.get("goal_id")) == event.goal_id
                    ):
                        matched_commands.append(command)
        if not matched_commands:
            return {}
        binding = (
            goal.get("execution_binding")
            if isinstance(goal.get("execution_binding"), dict)
            else {}
        )
        active_command_id = str(
            binding.get("command_id")
            or goal.get("last_execution_command_id")
            or ""
        )
        if active_command_id and event.command_id != active_command_id:
            for command in matched_commands:
                command["last_stale_event_status"] = event.status
                command["last_stale_event_at"] = event.occurred_at
            goal.setdefault("history", []).append({
                "at": event.occurred_at,
                "event_type": "stale_execution_status",
                "command_id": event.command_id,
                "active_command_id": active_command_id,
                "execution_id": event.execution_id,
                "ignored_status": event.status,
                "revision": int(goal.get("revision") or 0),
            })
            return {
                "goal": copy.deepcopy(goal),
                "stale": True,
                "staleReason": "superseded_command_receipt",
                "activeCommandId": active_command_id,
                "eventCommandId": event.command_id,
            }
        for command in matched_commands:
            command["status"] = event.status
            command["execution_id"] = event.execution_id
            command["updated_at"] = event.occurred_at
        status_map = {
            "accepted": "queued",
            "queued": "queued",
            "running": "executing",
            "blocked": "waiting",
            "completed": "completed",
            "failed": "failed",
            "cancelled": "cancelled",
        }
        prior_status = str(goal.get("status") or "")
        command_type = str(matched_commands[0].get("command_type") or "")
        if command_type == "suspend_execution":
            goal["status"] = "waiting"
        elif command_type == "cancel_execution":
            goal["status"] = "cancelled"
        else:
            goal["status"] = status_map[event.status]
        goal["updated_at"] = event.occurred_at
        goal["execution"] = {
            "command_id": event.command_id,
            "execution_id": event.execution_id,
            "status": event.status,
            "progress": event.progress,
            "result": copy.deepcopy(event.result),
            "error": event.error,
            "actor": event.actor,
            "occurred_at": event.occurred_at,
        }
        goal["execution_binding"] = {
            **binding,
            "goal_revision": int(goal.get("revision") or 0),
            "command_id": event.command_id,
            "execution_id": event.execution_id,
            "status": event.status,
            "updated_at": event.occurred_at,
        }
        goal.setdefault("history", []).append({
            "at": event.occurred_at,
            "event_type": "execution_status",
            "command_id": event.command_id,
            "execution_id": event.execution_id,
            "from_status": prior_status,
            "to_status": goal["status"],
            "revision": goal["revision"],
        })
        return {"goal": copy.deepcopy(goal), "stale": False}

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
            expected_revision = str(
                event.metadata.get("sourceRevision") or ""
            )
            if (
                expected_revision
                and expected_revision != agent_task_revision(agent_task)
            ):
                changed["agentTask"] = copy.deepcopy(agent_task)
                changed["stale"] = True
                changed["staleReason"] = "stale_agent_task_revision"
                return changed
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
            "profileSource": runtime.metadata.get("simulatorPresetSource"),
            "profileTitle": runtime.metadata.get("simulatorTitle"),
            "profileDescription": runtime.metadata.get("simulatorDescription"),
            "profileTags": copy.deepcopy(runtime.metadata.get("simulatorTags") or []),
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
            "profileSource": (record.get("metadata") or {}).get("simulatorPresetSource"),
            "profileTitle": (record.get("metadata") or {}).get("simulatorTitle"),
            "model": record.get("model"),
            "metrics": record.get("metrics", {}),
            "createdAt": record.get("created_at"),
            "updatedAt": record.get("updated_at"),
        }
