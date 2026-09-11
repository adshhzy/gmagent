from __future__ import annotations

import hashlib
import json
import os
import platform
from pathlib import Path
from typing import Any

from .evaluation_quality import QUALITY_POLICY_VERSION
from .llm_interpreter import (
    _retry_limit, _timeout_seconds, _total_timeout_seconds,
    group_formation_analysis_output_schema,
)
from .protocol import configured_protocol, protocol_schema
from ..latency_probe import benchmark_max_output_tokens
from ..runtime_policy import global_mock_requested, public_runtime_policy


EVALUATOR_VERSION = "group-formation-replay-stage7-2.2"
# Never serialize all environment variables: they may contain credentials.
_CONFIG_ENV = (
    "GM_GROUP_FORMATION_LLM_PROTOCOL", "GM_GROUP_FORMATION_LLM_CATALOG_LIMIT",
    "GM_GROUP_FORMATION_STRUCTURED_RETRIES", "GM_GROUP_FORMATION_REASONING_EFFORT",
    "GM_GROUP_FORMATION_LLM_MAX_TOKENS", "GM_GROUP_FORMATION_LLM_MAX_OUTPUT_TOKENS",
    "GM_AGENT_REASONING_EFFORT", "GM_AGENT_MODEL_CIRCUIT_FAIL_THRESHOLD",
    "GM_AGENT_MODEL_CIRCUIT_COOLDOWN_SECONDS",
    "VOLCENGINE_ARK_TEMPERATURE", "VOLCENGINE_ARK_THINKING_DISABLED",
    "VOLCENGINE_ARK_SERVICE_TIER", "DEEPSEEK_STRICT_INFERENCE",
    "MODELARTS_MIN_REQUEST_INTERVAL_SECONDS", "MODELARTS_RATE_LIMIT_RETRIES",
    "MODELARTS_RATE_LIMIT_RETRY_SECONDS", "MODELARTS_TRANSIENT_RETRIES",
    "MODELARTS_TRANSIENT_RETRY_SECONDS", "OPENAI_TRANSIENT_RETRIES",
    "OPENAI_RETRY_BACKOFF_SECONDS",
)
_ENDPOINT_ENV = ("OPENAI_BASE_URL", "BAILIAN_BASE_URL", "DEEPSEEK_BASE_URL", "OLLAMA_BASE_URL",
                 "MODELARTS_BASE_URL", "VOLCENGINE_ARK_BASE_URL")


def content_fingerprint(value: Any) -> str:
    rendered = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(rendered.encode("utf-8")).hexdigest()


def build_evaluation_manifest(service: Any, root: Path, *, force_mock: bool,
                              concurrency: int = 1,
                              corpus_paths: list[Path] | None = None) -> dict[str, Any]:
    """Freeze behavior-affecting configuration without keys, URLs or prompts.

    Dataset selection/repeat are intentionally separate so development and
    blind runs can use the same lock. Source hashes include the actual dirty
    group-formation implementation, not unrelated intent-worktree changes.
    """
    interpreter = service.language_interpreter
    failover = getattr(interpreter, "failover", None)
    sources = sorted((root / "gmagent/group_formation").glob("*.py"))
    sources.append(root / "scripts/evaluate_group_formation.py")
    sources.extend(root / "gmagent" / name for name in (
        "structured_llm.py", "openai_compatible_chat.py", "model_catalog.py", "model_failover.py",
        "latency_probe.py", "openai_client.py", "bailian_client.py", "deepseek_client.py",
        "modelarts_client.py", "volcengine_client.py",
        "runtime_policy.py", "prompt_cache.py",
    ))
    protocol = configured_protocol()
    frozen_corpora = (corpus_paths if corpus_paths is not None
                      else sorted((root / "group_formation_eval").glob("*.json")))
    def corpus_key(path: Path) -> str:
        resolved = path.resolve()
        try:
            return resolved.relative_to(root.resolve() / "group_formation_eval").as_posix()
        except ValueError:
            return resolved.as_posix()
    configuration = {
        "evaluatorVersion": EVALUATOR_VERSION,
        "qualityPolicyVersion": QUALITY_POLICY_VERSION,
        "executionMode": "mock" if force_mock else "live",
        "concurrency": concurrency,
        "pythonVersion": platform.python_version(),
        "runtimePolicy": {**public_runtime_policy(), "globalMockRequested": global_mock_requested()},
        "interpreter": {
            "model": getattr(interpreter, "model", None),
            "enabled": getattr(interpreter, "enabled", None),
            "minimumConfidence": getattr(interpreter, "minimum_confidence", None),
            "failover": {
                name: getattr(failover, name, None)
                for name in ("models", "enabled", "attempt_timeout_seconds", "total_timeout_seconds",
                             "circuit_fail_threshold", "circuit_cooldown_seconds")
            },
        },
        "effectiveProtocol": protocol,
        "effectiveBudget": {
            "attemptTimeoutSeconds": _timeout_seconds(),
            "totalTimeoutSeconds": _total_timeout_seconds(),
            "structuredRetries": _retry_limit(),
            "maximumOutputTokens": benchmark_max_output_tokens(),
            "outputTokenLimitSource": "benchmark_context" if benchmark_max_output_tokens() is not None else "provider_default_unspecified",
            "reasoningEffort": os.getenv("GM_GROUP_FORMATION_REASONING_EFFORT", os.getenv("GM_AGENT_REASONING_EFFORT", "low")),
        },
        "schemaFingerprints": {
            mode: content_fingerprint(protocol_schema(mode) if protocol == "v2" else group_formation_analysis_output_schema())
            for mode in ("initial_request", "active_session_feedback")
        },
        "nonsecretEnvironment": {name: os.environ.get(name) for name in _CONFIG_ENV},
        # Endpoint identities affect behavior, but userinfo/query strings must
        # never appear in a report. Hashes are sufficient for drift detection.
        "endpointFingerprints": {
            name: content_fingerprint(os.environ[name]) if os.environ.get(name) else None
            for name in _ENDPOINT_ENV
        },
        "sourceHashes": {
            path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sources if path.is_file()
        },
        "frozenDatasetHashes": {
            corpus_key(path): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(set(frozen_corpora))
        },
        "directoryFingerprint": content_fingerprint(service.directory.snapshot().model_dump(mode="json")),
    }
    return {"configurationFingerprint": content_fingerprint(configuration), "configuration": configuration}


def enforce_configuration_lock(path: Path, manifest: dict[str, Any]) -> str:
    """Called only by the explicit CLI --config-lock option."""
    if path.exists():
        locked = json.loads(path.read_text(encoding="utf-8"))
        if locked.get("configurationFingerprint") != manifest["configurationFingerprint"]:
            raise ValueError("configuration lock mismatch; do not tune against the blind split under the same experiment")
        return "verified"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return "created"
