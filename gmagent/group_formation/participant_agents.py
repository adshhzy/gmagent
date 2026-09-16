"""Read-only bridge from participant drafts to the established Agent recommender."""
from __future__ import annotations

import asyncio
import time

import httpx

from .schema import GroupRecommendationRequest
from .recommender import agent_hard_filter_reason
from .llm_interpreter import _total_timeout_seconds
from .preparation_errors import FormationPreparationError
from ..openai_compatible_chat import OpenAICompatibleAPIError


class ParticipantRecommendationError(RuntimeError):
    """Safe, non-semantic failure metadata for the draft owner to persist.

    Provider exception messages, URLs, response bodies and model outputs never
    become fields. This error neither modifies an LLM proposal nor substitutes a
    successful recommendation; an explicit later retry remains a separate call.
    """

    _STAGES = {"request", "interpretation", "ranking", "preparation"}
    _CODES = {"request_invalid", "semantic_timeout", "semantic_transport_error",
              "semantic_provider_error", "invalid_model_proposal", "semantic_contract_rejected",
              "quantity_conflict", "recommendation_unavailable", "recommendation_internal_error"}
    _EXCEPTION_TYPES = {"Exception", "TimeoutError", "ConnectTimeout", "ReadTimeout", "WriteTimeout",
                        "PoolTimeout", "ConnectError", "ReadError", "WriteError", "TransportError",
                        "RemoteProtocolError", "LocalProtocolError", "ProxyError", "ValueError",
                        "ValidationError", "RuntimeError", "TypeError", "AttributeError",
                        "FormationPreparationError", "OpenAICompatibleAPIError", "StructuredOutputError"}

    def __init__(self, stage, code, *, retryable=False, exception_type="Exception", latency_ms=0):
        self.stage = stage if stage in self._STAGES else "ranking"
        self.code = code if code in self._CODES else "recommendation_internal_error"
        self.retryable = bool(retryable)
        self.exception_type = exception_type if exception_type in self._EXCEPTION_TYPES else "Exception"
        self.latency_ms = max(0, int(latency_ms))
        super().__init__(self.code)

    def public_detail(self):
        return {"schemaVersion": "participant-recommendation-failure/1", "stage": self.stage,
                "code": self.code, "retryable": self.retryable,
                "exceptionType": self.exception_type, "latencyMs": self.latency_ms}

    @classmethod
    def from_exception(cls, error, *, stage, latency_ms=0):
        if isinstance(error, cls):
            return error
        code, retryable = "recommendation_internal_error", False
        if stage == "request":
            code = "request_invalid"
        elif stage == "interpretation":
            if isinstance(error, FormationPreparationError):
                reason = error.reason_code
                if reason in {"semantic_timeout", "semantic_provider_error"}:
                    code, retryable = reason, bool(error.retryable)
                elif reason in {"llm_initial_decision_not_start", "llm_constraint_conflicts_with_explicit_source",
                                "llm_lower_bound_not_authorized", "llm_quantity_conflict",
                                "protocol_unknown_business_id", "unknown_model_reference"}:
                    code = "semantic_contract_rejected"
                else:
                    code = "invalid_model_proposal"
            elif isinstance(error, (TimeoutError, httpx.TimeoutException)):
                code, retryable = "semantic_timeout", True
            elif isinstance(error, httpx.TransportError):
                code, retryable = "semantic_transport_error", True
            elif isinstance(error, OpenAICompatibleAPIError):
                code = "semantic_provider_error"
                status = error.status_code
                retryable = status == 429 or (isinstance(status, int) and status >= 500)
            elif isinstance(error, ValueError):
                code = "invalid_model_proposal"
        return cls(stage, code, retryable=retryable, exception_type=type(error).__name__, latency_ms=latency_ms)


class ParticipantAgentResolver:
    def __init__(self, formation_service):
        self.service = formation_service

    async def recommend(self, context, purpose, maximum, *, force_mock=False,
                        target_count=None, max_recommendations=3, recommendation_page=0,
                        prior_recommendation=None, reuse_brief=False):
        started = time.monotonic()
        stage = "request"
        # Preserve the existing semantic interpreter and its policy extraction.
        # No human-directory text is added to the Agent catalog or its IDs.
        try:
            if target_count is not None and not 1 <= target_count <= maximum:
                raise ParticipantRecommendationError("request", "quantity_conflict")
            request = GroupRecommendationRequest(
                tenant_id=context.tenant_id, platform=context.platform,
                requester_id=context.requester_id,
                requester_permissions=list(context.requester_permissions),
                purpose=purpose[:4000], max_recommendations=max_recommendations,
                constraint_overrides={"maxAgents": maximum, **({"minAgents": target_count} if target_count is not None else {})},
            )
            stage = "interpretation"
            response = prior_recommendation if reuse_brief and prior_recommendation else await asyncio.wait_for(
                self.service.recommend_async(request, force_mock=force_mock),
                timeout=_total_timeout_seconds() + 2,
            )
            if response is None:
                raise ParticipantRecommendationError("interpretation", "recommendation_unavailable", retryable=True,
                    latency_ms=int((time.monotonic() - started) * 1000))
            stage = "ranking"
            brief = response.brief.model_copy(deep=True)
            # The validated current draft owns participant counts. Reapplying a
            # model-inferred or historical ceiling silently discarded user changes.
            brief.constraints.max_agents = maximum
            if target_count is not None:
                brief.constraints.min_agents = target_count
                brief.constraints.max_agents = target_count
            else:
                brief.constraints.min_agents = min(brief.constraints.min_agents, maximum)
            brief.max_recommendations = max_recommendations
            brief.recommendation_page = recommendation_page
            return self.service.recommend_brief(
                brief, tenant_id=context.tenant_id, platform=context.platform,
                requester_id=context.requester_id,
                requester_permissions=list(context.requester_permissions), max_recommendations=max_recommendations,
                preserve_alternatives=target_count is not None and max_recommendations > 1,
            )
        except ParticipantRecommendationError:
            raise
        except Exception as error:
            # Never include raw provider text in the exception used by the host.
            raise ParticipantRecommendationError.from_exception(error, stage=stage,
                latency_ms=int((time.monotonic() - started) * 1000)) from None

    def validate_selected(self, context, recommendation, selected_ids):
        snapshot = self.service.directory.snapshot()
        by_id = {a.id: a for a in snapshot.agents}
        if snapshot.version != recommendation.directory_snapshot_version:
            return [], "Agent 目录已更新，请重新推荐和选择后再确认。"
        return self.validate_custom(context, recommendation.brief, selected_ids)

    def validate_custom(self, context, brief, selected_ids):
        """Validate the actual roster against the current directory, not a proposal ID."""
        by_id = {a.id: a for a in self.service.directory.snapshot().agents}
        agents = []
        for identifier in selected_ids:
            agent = by_id.get(identifier)
            if agent is None or agent_hard_filter_reason(
                agent, brief, tenant_id=context.tenant_id,
                platform=context.platform, requester_id=context.requester_id,
                requester_permissions=list(context.requester_permissions),
            ):
                return [], "已选 Agent 当前不可用或不满足权限／安全条件，请重新推荐。"
            agents.append(agent)
        constraints = brief.constraints
        if constraints.max_estimated_cost is not None and sum(a.pricing.estimated_cost_per_run for a in agents) > constraints.max_estimated_cost:
            return [], "已选 Agent 的当前总费用超过预算，请重新推荐。"
        return agents, None

    @staticmethod
    def custom_summary(brief, agents):
        from .recommender import _rank_agent, _build_team_recommendation
        team = _build_team_recommendation([_rank_agent(a, brief) for a in agents], brief)
        return {"estimatedCost": team.estimated_cost, "currency": team.currency,
                "requiredCoverage": team.required_coverage if brief.required_capabilities else None,
                "missingRequiredCapabilities": team.missing_required_capabilities}
