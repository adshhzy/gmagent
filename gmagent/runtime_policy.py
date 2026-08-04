from __future__ import annotations

import os


_TRUE_VALUES = {"1", "true", "yes", "on"}
_PRODUCTION_ENVIRONMENTS = {"prod", "production"}


class ProductionMockDisabledError(RuntimeError):
    """A mock execution path was requested in a production deployment."""


class ProductionModelCredentialError(RuntimeError):
    """A production provider cannot run because its credential is missing."""


def deployment_environment() -> str:
    return (
        os.getenv("GM_AGENT_ENVIRONMENT", "development").strip().casefold()
        or "development"
    )


def is_production_environment() -> bool:
    return deployment_environment() in _PRODUCTION_ENVIRONMENTS


def global_mock_requested() -> bool:
    return os.getenv("GM_AGENT_MOCK_LLM", "0").strip().casefold() in _TRUE_VALUES


def ensure_mock_allowed(*, force_mock: bool = False) -> None:
    """Reject explicit or process-wide mock execution in production."""
    if not is_production_environment():
        return
    if force_mock:
        raise ProductionMockDisabledError(
            "forceMock is disabled when GM_AGENT_ENVIRONMENT=production"
        )
    if global_mock_requested():
        raise ProductionMockDisabledError(
            "GM_AGENT_MOCK_LLM cannot be enabled when "
            "GM_AGENT_ENVIRONMENT=production"
        )


def resolve_mock_reason(
    *,
    force_mock: bool,
    api_key: str | None,
    credential_name: str,
) -> str | None:
    """Return the development mock reason or reject unsafe production fallback."""
    ensure_mock_allowed(force_mock=force_mock)
    if force_mock:
        return "forced mock"
    if global_mock_requested():
        return "GM_AGENT_MOCK_LLM is enabled"
    if api_key:
        return None
    if is_production_environment():
        raise ProductionModelCredentialError(
            f"{credential_name} is not set and mock fallback is disabled in production"
        )
    return f"{credential_name} is not set"


def fallback_to_mock_enabled() -> bool:
    """Provider failures may use heuristic mock output only outside production."""
    if is_production_environment():
        return False
    return (
        os.getenv("GM_AGENT_FALLBACK_TO_MOCK", "1").strip().casefold()
        in _TRUE_VALUES
    )


def validate_runtime_policy() -> None:
    """Fail process startup for a contradictory production mock configuration."""
    ensure_mock_allowed()


def public_runtime_policy() -> dict[str, object]:
    return {
        "environment": deployment_environment(),
        "production": is_production_environment(),
        "mockExecutionAllowed": not is_production_environment(),
        "providerFailureMockFallbackEnabled": fallback_to_mock_enabled(),
    }


__all__ = [
    "ProductionMockDisabledError",
    "ProductionModelCredentialError",
    "deployment_environment",
    "ensure_mock_allowed",
    "fallback_to_mock_enabled",
    "global_mock_requested",
    "is_production_environment",
    "public_runtime_policy",
    "resolve_mock_reason",
    "validate_runtime_policy",
]
