from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from typing import Any

from pydantic import ValidationError

from .compiler import compile_status_collection_plan
from .contracts import (
    DeployScenarioDefinitionRequest,
    InstallScenarioDefinitionRequest,
    RollbackScenarioDefinitionRequest,
    ScenarioActor,
    ScenarioDefinitionRecord,
    ScenarioParticipant,
    ScenarioScopeBinding,
)
from .errors import (
    ScenarioAuthorizationError,
    ScenarioBindingError,
    ScenarioConflictError,
)
from .registry import ScenarioDefinition, ScenarioRegistry
from .store import ScenarioStore


SUPPORTED_SCENARIO_TYPES = {
    "meeting.daily_standup",
    "report.daily_project_status",
    "report.weekly_project_status",
}


class ScenarioDefinitionManager:
    """Durable SOP catalog, scoped deployment selector, and rollback manager."""

    def __init__(
        self,
        *,
        store: ScenarioStore,
        registry: ScenarioRegistry | None = None,
    ) -> None:
        self.store = store
        self.registry = registry or ScenarioRegistry()
        self._builtin_default_versions = {
            definition.id: definition.version
            for definition in self.registry.list()
        }
        self._seed_builtins()
        for record in self.store.list_definitions():
            self.registry.add(ScenarioDefinition.model_validate(record.definition))

    def validate_definition(self, payload: dict[str, Any]) -> dict[str, Any]:
        issues: list[str] = []
        definition: ScenarioDefinition | None = None
        try:
            definition = ScenarioDefinition.model_validate(payload)
        except ValidationError as exc:
            issues.extend(
                ".".join(str(part) for part in error["loc"])
                + f": {error['msg']}"
                for error in exc.errors()
            )
        if definition is not None:
            if definition.id not in SUPPORTED_SCENARIO_TYPES:
                issues.append(
                    f"scenario type {definition.id} has no phase-two compiler",
                )
            issues.extend(_validate_defaults(definition.defaults))
            issues.extend(_validate_policies(definition.policies))
            if not issues:
                try:
                    _compile_smoke(definition)
                except (ValueError, KeyError) as exc:
                    issues.append(f"control plan validation failed: {exc}")
        return {
            "valid": not issues,
            "issues": issues,
            "definition": (
                definition.model_dump(mode="json", by_alias=True)
                if definition is not None
                else None
            ),
            "sha256": definition.sha256 if definition is not None else None,
        }

    def install(
        self,
        request: InstallScenarioDefinitionRequest,
    ) -> ScenarioDefinitionRecord:
        _authorize_admin(request.actor)
        validation = self.validate_definition(request.definition)
        if not validation["valid"]:
            raise ScenarioBindingError(validation["issues"])
        definition = ScenarioDefinition.model_validate(validation["definition"])
        record = ScenarioDefinitionRecord(
            scenarioType=definition.id,
            version=definition.version,
            sha256=definition.sha256,
            deploymentStatus="draft",
            definition=definition.model_dump(mode="json", by_alias=True),
            installedBy=request.actor.id,
            installedAt=request.occurred_at,
        )
        self.store.install_definition(record)
        self.registry.add(definition)
        return self.store.get_definition(definition.id, definition.version) or record

    def deploy(
        self,
        request: DeployScenarioDefinitionRequest,
    ) -> ScenarioScopeBinding:
        _authorize_admin(request.actor)
        definition = self.registry.get(request.scenario_type, request.version)
        existing = self._binding_for_exact_scope(
            request.tenant_id,
            request.group_key,
            request.scenario_type,
        )
        now = request.occurred_at
        if request.mode == "canary":
            active_version = (
                existing.active_version
                if existing is not None
                else self._default_definition(request.scenario_type).version
            )
            if active_version == request.version:
                raise ScenarioConflictError(
                    "canary version must differ from the active version",
                )
            binding = _next_binding(
                existing,
                tenant_id=request.tenant_id,
                group_key=request.group_key,
                scenario_type=request.scenario_type,
                active_version=active_version,
                canary_version=request.version,
                canary_percent=request.canary_percent,
                actor_id=request.actor.id,
                occurred_at=now,
            )
            self._mark_definition(definition, "canary")
        else:
            previous = existing.active_version if existing else None
            binding = _next_binding(
                existing,
                tenant_id=request.tenant_id,
                group_key=request.group_key,
                scenario_type=request.scenario_type,
                active_version=request.version,
                canary_version=None,
                canary_percent=0,
                actor_id=request.actor.id,
                occurred_at=now,
                previous_active_version=previous,
            )
            self._mark_definition(definition, "active")
        self.store.save_binding(binding)
        return binding

    def rollback(
        self,
        request: RollbackScenarioDefinitionRequest,
    ) -> ScenarioScopeBinding:
        _authorize_admin(request.actor)
        target = self.registry.get(request.scenario_type, request.target_version)
        existing = self._binding_for_exact_scope(
            request.tenant_id,
            request.group_key,
            request.scenario_type,
        )
        if existing is None:
            raise ScenarioConflictError("cannot rollback a scope without a deployment binding")
        binding = _next_binding(
            existing,
            tenant_id=request.tenant_id,
            group_key=request.group_key,
            scenario_type=request.scenario_type,
            active_version=request.target_version,
            canary_version=None,
            canary_percent=0,
            actor_id=request.actor.id,
            occurred_at=request.occurred_at,
            previous_active_version=existing.active_version,
        )
        self._mark_definition(target, "active")
        self.store.save_binding(binding)
        return binding

    def match(
        self,
        scenario_type: str,
        *,
        tenant_id: str,
        group_key: str,
        selection_key: str,
    ) -> ScenarioDefinition:
        binding = (
            self.store.get_binding(tenant_id, group_key, scenario_type)
            or self.store.get_binding(tenant_id, None, scenario_type)
        )
        if binding is None:
            return self._default_definition(scenario_type)
        version = binding.active_version
        if (
            binding.canary_version
            and binding.canary_percent > 0
            and _canary_bucket(selection_key) < binding.canary_percent
        ):
            version = binding.canary_version
        return self.registry.get(scenario_type, version)

    def list_records(self) -> list[ScenarioDefinitionRecord]:
        return self.store.list_definitions()

    def list_bindings(self, *, tenant_id: str | None = None) -> list[ScenarioScopeBinding]:
        return self.store.list_bindings(tenant_id=tenant_id)

    def _seed_builtins(self) -> None:
        installed_at = datetime(1970, 1, 1, tzinfo=timezone.utc)
        for definition in self.registry.list(include_disabled=True):
            self.store.install_definition(ScenarioDefinitionRecord(
                scenarioType=definition.id,
                version=definition.version,
                sha256=definition.sha256,
                deploymentStatus=(
                    "active" if definition.status == "active" else "retired"
                ),
                definition=definition.model_dump(mode="json", by_alias=True),
                installedBy="builtin",
                installedAt=installed_at,
            ))

    def _binding_for_exact_scope(
        self,
        tenant_id: str,
        group_key: str | None,
        scenario_type: str,
    ) -> ScenarioScopeBinding | None:
        return self.store.get_binding(tenant_id, group_key, scenario_type)

    def _default_definition(self, scenario_type: str) -> ScenarioDefinition:
        version = self._builtin_default_versions.get(scenario_type)
        if version is None:
            raise ScenarioConflictError(
                f"scenario type {scenario_type} has no built-in default deployment",
            )
        return self.registry.get(scenario_type, version)

    def _mark_definition(
        self,
        definition: ScenarioDefinition,
        status: str,
    ) -> None:
        record = self.store.get_definition(definition.id, definition.version)
        if record is None:
            raise ScenarioConflictError("definition record disappeared during deployment")
        record.deployment_status = status  # type: ignore[assignment]
        self.store.save_definition(record)


def _authorize_admin(actor: ScenarioActor) -> None:
    if actor.actor_type != "human":
        raise ScenarioAuthorizationError("SOP management requires a human actor")
    if actor.decision_authority or "scenario_admin" in actor.roles:
        return
    raise ScenarioAuthorizationError("actor lacks scenario_admin authority")


def _next_binding(
    existing: ScenarioScopeBinding | None,
    *,
    tenant_id: str,
    group_key: str | None,
    scenario_type: str,
    active_version: str,
    canary_version: str | None,
    canary_percent: int,
    actor_id: str,
    occurred_at: datetime,
    previous_active_version: str | None = None,
) -> ScenarioScopeBinding:
    scope = group_key or "*"
    binding_id = "scenario_binding_" + hashlib.sha256(
        f"{tenant_id}:{scope}:{scenario_type}".encode("utf-8"),
    ).hexdigest()[:24]
    return ScenarioScopeBinding(
        id=binding_id,
        tenantId=tenant_id,
        groupKey=group_key,
        scenarioType=scenario_type,
        activeVersion=active_version,
        canaryVersion=canary_version,
        canaryPercent=canary_percent,
        previousActiveVersion=(
            previous_active_version
            if previous_active_version is not None
            else existing.previous_active_version if existing else None
        ),
        updatedBy=actor_id,
        updatedAt=occurred_at,
        revision=(existing.revision + 1 if existing else 1),
    )


def _canary_bucket(selection_key: str) -> int:
    return int(hashlib.sha256(selection_key.encode("utf-8")).hexdigest()[:8], 16) % 100


def _validate_defaults(defaults: dict[str, Any]) -> list[str]:
    issues: list[str] = []
    allowed = {
        "reportTimeoutSeconds",
        "minimumSuccessRatio",
        "presentationMode",
        "reportMinChars",
        "reportMaxChars",
        "approvalMode",
    }
    unknown = sorted(set(defaults) - allowed)
    if unknown:
        issues.append("unsupported default fields: " + ", ".join(unknown))
    timeout = defaults.get("reportTimeoutSeconds", 300)
    if not isinstance(timeout, int) or not 30 <= timeout <= 86_400:
        issues.append("reportTimeoutSeconds must be an integer between 30 and 86400")
    ratio = defaults.get("minimumSuccessRatio", 0.6)
    if not isinstance(ratio, (int, float)) or not 0 <= ratio <= 1:
        issues.append("minimumSuccessRatio must be between 0 and 1")
    if defaults.get("presentationMode", "summary_only") not in {
        "individual_then_summary",
        "summary_only",
    }:
        issues.append("unsupported presentationMode")
    report_min_chars = defaults.get("reportMinChars", 60)
    report_max_chars = defaults.get("reportMaxChars", 300)
    if not isinstance(report_min_chars, int) or not 1 <= report_min_chars <= 2_000:
        issues.append("reportMinChars must be an integer between 1 and 2000")
    if not isinstance(report_max_chars, int) or not 20 <= report_max_chars <= 2_000:
        issues.append("reportMaxChars must be an integer between 20 and 2000")
    if (
        isinstance(report_min_chars, int)
        and isinstance(report_max_chars, int)
        and report_min_chars > report_max_chars
    ):
        issues.append("reportMinChars cannot exceed reportMaxChars")
    if defaults.get("approvalMode", "none") not in {"none", "before_publish"}:
        issues.append("unsupported approvalMode")
    return issues


def _validate_policies(policies: dict[str, Any]) -> list[str]:
    issues: list[str] = []
    if policies.get("joinPolicy", "all_settled") != "all_settled":
        issues.append("phase two requires joinPolicy=all_settled")
    if policies.get("participantSnapshot", "freeze_at_start") != "freeze_at_start":
        issues.append("phase two requires participantSnapshot=freeze_at_start")
    if policies.get("followupTaskCreation", "require_human_confirmation") != (
        "require_human_confirmation"
    ):
        issues.append("follow-up task creation must require human confirmation")
    return issues


def _compile_smoke(definition: ScenarioDefinition) -> None:
    participant = ScenarioParticipant(
        memberId="agent-smoke",
        displayName="SmokeAgent",
        roles=["coordinator"],
        execution={"backend": "smoke"},
    )
    parameters = {
        "project": {"id": "project-smoke", "name": "Smoke Project", "raw": None},
        "timeWindow": {
            "start": "2026-01-01T00:00:00+00:00",
            "end": "2026-01-02T00:00:00+00:00",
            "timezone": "UTC",
            "raw": "smoke",
        },
        "participantScope": "all_active_group_agents",
        "reportDeadline": None,
        "reportTimeoutSeconds": definition.defaults.get("reportTimeoutSeconds", 300),
        "minimumSuccessRatio": definition.defaults.get("minimumSuccessRatio", 0.6),
        "presentationMode": definition.defaults.get("presentationMode", "summary_only"),
        "reportMinChars": definition.defaults.get("reportMinChars", 60),
        "reportMaxChars": definition.defaults.get("reportMaxChars", 300),
        "coordinatorAgentId": None,
        "publishSummary": True,
        "approvalMode": definition.defaults.get("approvalMode", "none"),
    }
    compile_status_collection_plan(
        run_id="scenario_run_smoke",
        group_key="group-smoke",
        definition=definition,
        parameters=parameters,
        participants=[participant],
        coordinator_agent_id=participant.member_id,
        report_deadline="2026-01-02T00:05:00+00:00",
    )
