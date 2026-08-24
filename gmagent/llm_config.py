from __future__ import annotations

import hashlib
import os
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Literal
from urllib.parse import urlparse


class LLMConfigurationError(RuntimeError):
    """The vendor-neutral primary/fallback LLM configuration is incomplete."""


@dataclass(frozen=True)
class LLMTarget:
    role: Literal["primary", "fallback"]
    base_url: str
    api_key: str = field(repr=False)
    model: str
    tls_verify: bool = True

    @property
    def endpoint(self) -> str:
        return f"{self.base_url.rstrip('/')}/chat/completions"

    @property
    def endpoint_host(self) -> str:
        return urlparse(self.base_url).netloc

    @property
    def circuit_key(self) -> str:
        # Keep the two configured slots independent even when every value is
        # identical. That intentionally permits the fallback slot to act as a
        # second attempt against the same model.
        secret_fingerprint = hashlib.sha256(self.api_key.encode("utf-8")).hexdigest()[:12]
        return "|".join(
            (
                self.role,
                self.base_url,
                secret_fingerprint,
                self.model,
                str(self.tls_verify),
            )
        )

    def same_endpoint_as(self, other: LLMTarget) -> bool:
        return (
            self.base_url == other.base_url
            and self.api_key == other.api_key
            and self.model == other.model
            and self.tls_verify == other.tls_verify
        )

    def safe_metadata(self) -> dict[str, str]:
        return {
            "model_role": self.role,
            "model": self.model,
            "endpoint_host": self.endpoint_host,
            "tls_verify": str(self.tls_verify).lower(),
        }


@dataclass(frozen=True)
class LLMConfig:
    primary: LLMTarget
    fallback: LLMTarget | None = None

    @property
    def targets(self) -> list[LLMTarget]:
        return [self.primary, *([self.fallback] if self.fallback is not None else [])]


_CURRENT_TARGET: ContextVar[LLMTarget | None] = ContextVar(
    "gmagent_current_llm_target",
    default=None,
)


def load_llm_config() -> LLMConfig | None:
    """Load the generic two-slot configuration when any new variable is set.

    Legacy provider configuration remains available when all eight variables are
    absent. Once any generic variable is present, validation is fail-fast so a
    partially configured fallback cannot silently disappear in production.
    """

    names = (
        "GM_AGENT_PRIMARY_LLM_BASE_URL",
        "GM_AGENT_PRIMARY_LLM_API_KEY",
        "GM_AGENT_PRIMARY_LLM_MODEL",
        "GM_AGENT_PRIMARY_LLM_TLS_VERIFY",
        "GM_AGENT_FALLBACK_LLM_BASE_URL",
        "GM_AGENT_FALLBACK_LLM_API_KEY",
        "GM_AGENT_FALLBACK_LLM_MODEL",
        "GM_AGENT_FALLBACK_LLM_TLS_VERIFY",
    )
    values = {name: os.getenv(name, "").strip() for name in names}
    if not any(values.values()):
        return None

    primary = _target_from_values(values, "PRIMARY", "primary", required=True)
    fallback_present = any(values[name] for name in names if "FALLBACK" in name)
    fallback = (
        _target_from_values(values, "FALLBACK", "fallback", required=True)
        if fallback_present
        else None
    )
    return LLMConfig(primary=primary, fallback=fallback)


def configured_primary_model() -> str | None:
    config = load_llm_config()
    return config.primary.model if config is not None else None


def resolve_configured_target(model: str) -> LLMTarget | None:
    config = load_llm_config()
    if config is None:
        return None
    normalized = str(model or "").strip()
    for target in config.targets:
        if target.model == normalized:
            return target
    return None


def current_llm_target() -> LLMTarget | None:
    return _CURRENT_TARGET.get()


@contextmanager
def bind_llm_target(target: LLMTarget) -> Iterator[None]:
    token = _CURRENT_TARGET.set(target)
    try:
        yield
    finally:
        _CURRENT_TARGET.reset(token)


def _target_from_values(
    values: dict[str, str],
    slot: str,
    role: Literal["primary", "fallback"],
    *,
    required: bool,
) -> LLMTarget:
    prefix = f"GM_AGENT_{slot}_LLM_"
    base_url = values[f"{prefix}BASE_URL"].rstrip("/")
    api_key = values[f"{prefix}API_KEY"]
    model = values[f"{prefix}MODEL"]
    tls_verify = _parse_boolean_env(
        f"{prefix}TLS_VERIFY",
        values[f"{prefix}TLS_VERIFY"],
        default=True,
    )
    missing = [
        name
        for name, value in (
            (f"{prefix}BASE_URL", base_url),
            (f"{prefix}API_KEY", api_key),
            (f"{prefix}MODEL", model),
        )
        if not value
    ]
    if missing and required:
        raise LLMConfigurationError(
            f"incomplete {role} LLM configuration; missing {', '.join(missing)}"
        )
    parsed = urlparse(base_url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise LLMConfigurationError(f"{prefix}BASE_URL must be an absolute http(s) URL")
    return LLMTarget(
        role=role,
        base_url=base_url,
        api_key=api_key,
        model=model,
        tls_verify=tls_verify,
    )


def _parse_boolean_env(name: str, value: str, *, default: bool) -> bool:
    if not value:
        return default
    normalized = value.casefold()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise LLMConfigurationError(
        f"{name} must be one of true/false, 1/0, yes/no, or on/off"
    )
