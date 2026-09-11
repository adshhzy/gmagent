from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field


class ScenarioModuleDescriptor(BaseModel):
    """Discoverable metadata for one independently executed scenario module."""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    schema_version: Literal["1.0"] = Field(default="1.0", alias="schemaVersion")
    scenario_type: str = Field(min_length=1, alias="scenarioType")
    version: str = Field(min_length=1)
    title: str = Field(min_length=1)
    module_kind: Literal["sop", "interactive"] = Field(alias="moduleKind")
    trigger_mode: Literal["explicit_contract", "pre_intent"] = Field(alias="triggerMode")
    state_model: Literal["scenario_run", "dedicated"] = Field(alias="stateModel")
    capabilities: list[str] = Field(default_factory=list)
    ui_renderer: str | None = Field(default=None, alias="uiRenderer")


class ScenarioInstanceProjection(BaseModel):
    """Small common projection; the child module remains owner of domain state."""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    schema_version: Literal["1.0"] = Field(default="1.0", alias="schemaVersion")
    scenario_type: str = Field(alias="scenarioType")
    module_kind: Literal["sop", "interactive"] = Field(alias="moduleKind")
    module_version: str = Field(alias="moduleVersion")
    instance_id: str | None = Field(default=None, alias="instanceId")
    root_instance_id: str | None = Field(default=None, alias="rootInstanceId")
    phase: str
    status: str
    revision: int | None = None
    origin_group_key: str | None = Field(default=None, alias="originGroupKey")
    ui_renderer: str | None = Field(default=None, alias="uiRenderer")
    attributes: dict[str, Any] = Field(default_factory=dict)


@dataclass(frozen=True)
class ScenarioDispatchContext:
    tenant_id: str
    platform: str
    origin_group_key: str
    requester_id: str
    requester_name: str
    requester_type: str
    requester_permissions: tuple[str, ...]
    message_id: str
    text: str
    reply_to_message_id: str | None = None
    has_attachments: bool = False
    event_id: str | None = None
    occurred_at: str | None = None
    requester_roles: tuple[str, ...] = ()
    decision_authority: bool = False
    group_members: tuple[dict[str, Any], ...] = ()
    group_metadata: dict[str, Any] = field(default_factory=dict)
    external_context: dict[str, Any] = field(default_factory=dict)


ScenarioClaimStatus = Literal["candidate", "ready", "needs_input", "blocked"]
ScenarioClaimStrength = Literal[
    "semantic_candidate",
    "deterministic_feedback",
    "explicit_action",
    "correlated_session",
    "signed_action",
]


@dataclass(frozen=True)
class ScenarioClaim:
    """Read-only ownership proposal produced before any module side effect."""

    scenario_type: str
    status: ScenarioClaimStatus
    action: str
    rule_score: float
    confidence: float
    strength: ScenarioClaimStrength
    reason_codes: tuple[str, ...]
    evidence_spans: tuple[str, ...] = ()
    missing_fields: tuple[str, ...] = ()
    parameters: dict[str, Any] = field(default_factory=dict)
    requires_llm: bool = False
    priority: int = 0


@dataclass(frozen=True)
class ScenarioDecisionProjection:
    action: str
    external_action: str
    internal_policy: str
    state_effect: str
    reason: str
    source: str
    target_scope: str = "group"


@dataclass(frozen=True)
class ScenarioDispatchResult:
    descriptor: ScenarioModuleDescriptor
    projection: ScenarioInstanceProjection
    route: str
    content: str
    reason_codes: tuple[str, ...]
    confidence: float
    decision: ScenarioDecisionProjection
    matched_signal: str
    prefilter_reason: str
    routing_context: dict[str, Any] = field(default_factory=dict)
    message_metadata: dict[str, Any] = field(default_factory=dict)
    compatibility_payload: dict[str, Any] = field(default_factory=dict)
    outcome: Literal["handled", "needs_clarification", "blocked"] = "handled"


class SpecialScenarioModule(Protocol):
    @property
    def descriptor(self) -> ScenarioModuleDescriptor: ...

    def precheck(self, context: ScenarioDispatchContext) -> ScenarioClaim | None: ...

    def handle(
        self,
        context: ScenarioDispatchContext,
        claim: ScenarioClaim,
    ) -> ScenarioDispatchResult | None: ...

    def project_instance(self, instance_id: str) -> ScenarioInstanceProjection | None: ...


class ScenarioModuleRegistry:
    """Registry for heterogeneous scenario modules, separate from SOP definitions."""

    def __init__(self) -> None:
        self._modules: dict[str, SpecialScenarioModule] = {}

    def register(self, module: SpecialScenarioModule) -> None:
        scenario_type = module.descriptor.scenario_type
        if scenario_type in self._modules:
            raise ValueError(f"scenario module already registered: {scenario_type}")
        self._modules[scenario_type] = module

    def get(self, scenario_type: str) -> SpecialScenarioModule:
        try:
            return self._modules[scenario_type]
        except KeyError:
            raise KeyError(f"scenario module not found: {scenario_type}") from None

    def list(self) -> list[ScenarioModuleDescriptor]:
        return [
            self._modules[key].descriptor.model_copy(deep=True)
            for key in sorted(self._modules)
        ]

    def modules(self) -> list[SpecialScenarioModule]:
        return [self._modules[key] for key in sorted(self._modules)]


class SpecialScenarioGateway:
    """Fast pre-intent router with read-only matching and winner-only execution.

    Rules are evaluated for every module. At most a very small number of weak
    candidates may invoke their compact semantic refiner. Returning None is
    the only signal that permits the host to continue into generic intent
    recognition.
    """

    _ambiguity_descriptor = ScenarioModuleDescriptor(
        scenarioType="system.special_scenario_ambiguity",
        version="1.0.0",
        title="特殊场景路由澄清",
        moduleKind="interactive",
        triggerMode="pre_intent",
        stateModel="dedicated",
        capabilities=["cross_module_arbitration"],
        uiRenderer="special_scenario_clarification",
    )

    def __init__(
        self,
        registry: ScenarioModuleRegistry | None = None,
        *,
        ambiguity_gap: float = 0.05,
        max_llm_refinements: int | None = None,
    ) -> None:
        self.registry = registry or ScenarioModuleRegistry()
        self.ambiguity_gap = max(0.0, min(float(ambiguity_gap), 0.25))
        configured = max_llm_refinements
        if configured is None:
            try:
                configured = int(
                    os.getenv("GM_SPECIAL_SCENARIO_MAX_LLM_REFINEMENTS", "1")
                )
            except ValueError:
                configured = 1
        self.max_llm_refinements = max(0, min(int(configured), 2))
        self.metrics = {
            "messages": 0,
            "ruleClaims": 0,
            "llmRefinements": 0,
            "handled": 0,
            "ambiguous": 0,
            "fallbackToIntent": 0,
        }

    def dispatch(
        self,
        context: ScenarioDispatchContext,
    ) -> ScenarioDispatchResult | None:
        self.metrics["messages"] += 1
        candidates = self._precheck(context)
        selected = self._select(
            [item for item in candidates if not item[1].requires_llm]
        )
        if selected is None:
            self.metrics["fallbackToIntent"] += 1
            return None
        if isinstance(selected, list):
            self.metrics["ambiguous"] += 1
            return self._ambiguity_result(context, selected)
        module, claim = selected
        result = module.handle(context, claim)
        if result is not None:
            self.metrics["handled"] += 1
        return result

    async def dispatch_async(
        self,
        context: ScenarioDispatchContext,
        *,
        force_mock: bool = False,
        excluded_scenario_types: frozenset[str] = frozenset(),
    ) -> ScenarioDispatchResult | None:
        self.metrics["messages"] += 1
        candidates = self._precheck(
            context,
            excluded_scenario_types=excluded_scenario_types,
        )
        ready = [item for item in candidates if not item[1].requires_llm]
        if not ready and self.max_llm_refinements:
            weak = sorted(candidates, key=self._candidate_key, reverse=True)
            refined: list[tuple[SpecialScenarioModule, ScenarioClaim]] = []
            for module, claim in weak[: self.max_llm_refinements]:
                refiner = getattr(module, "refine", None)
                if refiner is None:
                    continue
                self.metrics["llmRefinements"] += 1
                updated = await refiner(
                    context,
                    claim,
                    force_mock=force_mock,
                )
                if updated is not None:
                    refined.append((module, updated))
            ready = [item for item in refined if not item[1].requires_llm]
        selected = self._select(ready)
        if selected is None:
            self.metrics["fallbackToIntent"] += 1
            return None
        if isinstance(selected, list):
            self.metrics["ambiguous"] += 1
            return self._ambiguity_result(context, selected)
        module, claim = selected
        async_handler = getattr(module, "handle_async", None)
        if async_handler is not None:
            result = await async_handler(
                context,
                claim,
                force_mock=force_mock,
            )
        else:
            result = module.handle(context, claim)
        if result is not None:
            self.metrics["handled"] += 1
        return result

    async def dispatch_module_async(
        self,
        scenario_type: str,
        context: ScenarioDispatchContext,
        *,
        force_mock: bool = False,
    ) -> ScenarioDispatchResult | None:
        """Dispatch exactly one module without falling through to intent.

        This is the standalone integration boundary used by a host IM system
        that owns its own generic intent pipeline. A miss is returned as None
        and never invokes another scenario or the host intent engine.
        """
        self.metrics["messages"] += 1
        module = self.registry.get(scenario_type)
        claim = module.precheck(context)
        if claim is None:
            self.metrics["fallbackToIntent"] += 1
            return None
        self.metrics["ruleClaims"] += 1
        if claim.requires_llm:
            refiner = getattr(module, "refine", None)
            if refiner is None or not self.max_llm_refinements:
                self.metrics["fallbackToIntent"] += 1
                return None
            self.metrics["llmRefinements"] += 1
            claim = await refiner(
                context,
                claim,
                force_mock=force_mock,
            )
            if claim is None or claim.requires_llm:
                self.metrics["fallbackToIntent"] += 1
                return None
        async_handler = getattr(module, "handle_async", None)
        if async_handler is not None:
            result = await async_handler(
                context,
                claim,
                force_mock=force_mock,
            )
        else:
            result = module.handle(context, claim)
        if result is not None:
            self.metrics["handled"] += 1
        return result

    def _precheck(
        self,
        context: ScenarioDispatchContext,
        *,
        excluded_scenario_types: frozenset[str] = frozenset(),
    ) -> list[tuple[SpecialScenarioModule, ScenarioClaim]]:
        result: list[tuple[SpecialScenarioModule, ScenarioClaim]] = []
        for module in self.registry.modules():
            if module.descriptor.scenario_type in excluded_scenario_types:
                continue
            claim = module.precheck(context)
            if claim is not None:
                result.append((module, claim))
        self.metrics["ruleClaims"] += len(result)
        return result

    def _select(
        self,
        candidates: list[tuple[SpecialScenarioModule, ScenarioClaim]],
    ) -> (
        tuple[SpecialScenarioModule, ScenarioClaim]
        | list[tuple[SpecialScenarioModule, ScenarioClaim]]
        | None
    ):
        if not candidates:
            return None
        ordered = sorted(candidates, key=self._candidate_key, reverse=True)
        if len(ordered) == 1:
            return ordered[0]
        first = ordered[0][1]
        second = ordered[1][1]
        if self._strength_rank(first.strength) != self._strength_rank(second.strength):
            return ordered[0]
        first_score = max(first.confidence, first.rule_score)
        second_score = max(second.confidence, second.rule_score)
        if (
            first.priority != second.priority
            or first_score - second_score > self.ambiguity_gap
        ):
            return ordered[0]
        return ordered[:2]

    @classmethod
    def _candidate_key(
        cls,
        item: tuple[SpecialScenarioModule, ScenarioClaim],
    ) -> tuple[int, int, float, float, str]:
        module, claim = item
        return (
            cls._strength_rank(claim.strength),
            claim.priority,
            claim.confidence,
            claim.rule_score,
            module.descriptor.scenario_type,
        )

    @staticmethod
    def _strength_rank(value: ScenarioClaimStrength) -> int:
        return {
            "semantic_candidate": 1,
            "deterministic_feedback": 2,
            "explicit_action": 3,
            "correlated_session": 4,
            "signed_action": 5,
        }[value]

    def _ambiguity_result(
        self,
        context: ScenarioDispatchContext,
        candidates: list[tuple[SpecialScenarioModule, ScenarioClaim]],
    ) -> ScenarioDispatchResult:
        labels = [module.descriptor.title for module, _ in candidates]
        options = "；".join(
            f"{index}. {label}" for index, label in enumerate(labels, start=1)
        )
        return ScenarioDispatchResult(
            descriptor=self._ambiguity_descriptor,
            projection=ScenarioInstanceProjection(
                scenarioType=self._ambiguity_descriptor.scenario_type,
                moduleKind="interactive",
                moduleVersion=self._ambiguity_descriptor.version,
                phase="routing_clarification",
                status="needs_input",
                originGroupKey=context.origin_group_key,
                uiRenderer=self._ambiguity_descriptor.ui_renderer,
                attributes={
                    "candidateScenarioTypes": [
                        claim.scenario_type for _, claim in candidates
                    ],
                },
            ),
            route="special_scenario_clarification",
            content=f"我识别到两个可能的特殊场景：{options}。请明确选择一个。",
            reason_codes=("special_scenario_ambiguous",),
            confidence=max(claim.confidence for _, claim in candidates),
            decision=ScenarioDecisionProjection(
                action="ask_clarification",
                external_action="group_message",
                internal_policy="clarify",
                state_effect="none",
                reason="multiple special-scenario modules made equivalent claims",
                source="special_scenario_gateway",
            ),
            matched_signal="special_scenario_ambiguous",
            prefilter_reason="special_scenario_gateway_ambiguity",
            routing_context={
                "candidateScenarioTypes": [
                    claim.scenario_type for _, claim in candidates
                ],
            },
            outcome="needs_clarification",
        )

    def list_modules(self) -> list[ScenarioModuleDescriptor]:
        return self.registry.list()

    def stats(self) -> dict[str, Any]:
        """Return a side-effect-free snapshot for cost and routing monitoring."""

        messages = int(self.metrics["messages"])
        llm_refinements = int(self.metrics["llmRefinements"])
        return {
            "schemaVersion": "1.0",
            "maxLLMRefinementsPerMessage": self.max_llm_refinements,
            "ambiguityGap": self.ambiguity_gap,
            "counters": dict(self.metrics),
            "rates": {
                "llmRefinementsPerMessage": (
                    round(llm_refinements / messages, 6) if messages else 0.0
                ),
                "fallbackToIntentRate": (
                    round(int(self.metrics["fallbackToIntent"]) / messages, 6)
                    if messages
                    else 0.0
                ),
            },
        }

    def project_instance(
        self,
        scenario_type: str,
        instance_id: str,
    ) -> ScenarioInstanceProjection | None:
        return self.registry.get(scenario_type).project_instance(instance_id)


__all__ = [
    "ScenarioClaim",
    "ScenarioDecisionProjection",
    "ScenarioDispatchContext",
    "ScenarioDispatchResult",
    "ScenarioInstanceProjection",
    "ScenarioModuleDescriptor",
    "ScenarioModuleRegistry",
    "SpecialScenarioGateway",
    "SpecialScenarioModule",
]
