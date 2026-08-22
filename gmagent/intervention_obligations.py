from __future__ import annotations

"""Deterministic lifecycle for GM collaboration obligations.

This module deliberately knows nothing about chat wording, LLM providers, or
final GM actions.  Callers translate typed observations into
``InterventionObligationSpec`` values and a policy compiler later consumes the
resulting ledger.  Keeping the lifecycle pure makes duplicate delivery,
replay, withdrawal, and future outbox projection independently testable.
"""

from copy import deepcopy
from dataclasses import dataclass
import hashlib
import re
from typing import Any, Iterable, Literal


ObligationTransitionKind = Literal["opened", "updated", "resolved", "emitted", "none"]


@dataclass(frozen=True, slots=True)
class InterventionObligationSpec:
    kind: str
    work_intent_id: str
    topic: str
    acceptable_actions: tuple[str, ...]
    close_conditions: tuple[str, ...] = (
        "resolved_fact_observed",
        "work_cancelled",
        "source_message_withdrawn",
    )
    allowed_channels: tuple[str, ...] = ("group_message",)
    due_at: str | None = None

    def __post_init__(self) -> None:
        if not self.kind.strip():
            raise ValueError("obligation kind is required")
        if not self.work_intent_id.strip():
            raise ValueError("work_intent_id is required")
        if not self.topic.strip():
            raise ValueError("obligation topic is required")


@dataclass(frozen=True, slots=True)
class ObligationLedgerTransition:
    obligations: list[dict[str, Any]]
    action: ObligationTransitionKind
    obligation: dict[str, Any] | None = None
    affected_ids: tuple[str, ...] = ()


def obligation_dedup_key(spec: InterventionObligationSpec) -> str:
    material = "|".join((
        _canonical_token(spec.kind),
        _canonical_token(spec.work_intent_id),
        _canonical_token(spec.topic),
    ))
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:20]


def open_or_update_obligation(
    obligations: Iterable[dict[str, Any]],
    spec: InterventionObligationSpec,
    *,
    evidence_message_id: str,
    observed_at: str,
    max_records: int = 160,
) -> ObligationLedgerTransition:
    """Return a new ledger with one open obligation for the semantic key."""

    if not str(evidence_message_id or "").strip():
        raise ValueError("evidence_message_id is required")
    if not str(observed_at or "").strip():
        raise ValueError("observed_at is required")
    if max_records < 1:
        raise ValueError("max_records must be positive")

    items = deepcopy([item for item in obligations if isinstance(item, dict)])
    dedup_key = obligation_dedup_key(spec)
    obligation = next((
        item
        for item in items
        if item.get("status") == "open"
        and str(item.get("dedup_key") or "") == dedup_key
    ), None)
    created = obligation is None
    if obligation is None:
        stable_id = hashlib.sha256(
            f"{dedup_key}|{evidence_message_id}".encode("utf-8")
        ).hexdigest()[:24]
        obligation = {
            "id": f"obligation_{stable_id}",
            "kind": spec.kind,
            "work_intent_id": spec.work_intent_id,
            "topic": spec.topic,
            "status": "open",
            "created_at": observed_at,
            "earliest_message_id": evidence_message_id,
            "latest_message_id": None,
            "acceptable_actions": list(dict.fromkeys(spec.acceptable_actions)),
            "close_conditions": list(dict.fromkeys(spec.close_conditions)),
            "allowed_channels": list(dict.fromkeys(spec.allowed_channels)),
            "due_at": spec.due_at,
            "dedup_key": dedup_key,
            "evidence_message_ids": [],
            "last_emitted_message_id": None,
        }
        items.append(obligation)
        if len(items) > max_records:
            items = items[-max_records:]
            obligation = next(
                item for item in items if item.get("id") == obligation.get("id")
            )

    obligation["last_observed_at"] = observed_at
    obligation["last_observed_message_id"] = evidence_message_id
    obligation["evidence_message_ids"] = list(dict.fromkeys([
        *list(obligation.get("evidence_message_ids") or []),
        evidence_message_id,
    ]))
    # Contract revisions may add close conditions/channels without changing
    # semantic identity.  Merge these closed vocabularies deterministically.
    obligation["acceptable_actions"] = list(dict.fromkeys([
        *list(obligation.get("acceptable_actions") or []),
        *spec.acceptable_actions,
    ]))
    obligation["close_conditions"] = list(dict.fromkeys([
        *list(obligation.get("close_conditions") or []),
        *spec.close_conditions,
    ]))
    obligation["allowed_channels"] = list(dict.fromkeys([
        *list(obligation.get("allowed_channels") or []),
        *spec.allowed_channels,
    ]))
    if spec.due_at is not None:
        obligation["due_at"] = spec.due_at

    return ObligationLedgerTransition(
        obligations=items,
        action="opened" if created else "updated",
        obligation=deepcopy(obligation),
        affected_ids=(str(obligation["id"]),),
    )


def resolve_obligations(
    obligations: Iterable[dict[str, Any]],
    *,
    evidence_message_id: str,
    observed_at: str,
    work_intent_ids: Iterable[str] = (),
    topic: str | None = None,
    kinds: Iterable[str] = (),
    satisfied_actions: Iterable[str] = (),
) -> ObligationLedgerTransition:
    """Resolve exact obligations, failing closed when a selector is absent.

    A selector matches by exact canonical work identity or exact canonical
    topic.  With neither selector, only one globally open obligation may be
    closed.  This prevents a vague resolution from silently closing unrelated
    work in an interleaved group conversation.
    """

    items = deepcopy([item for item in obligations if isinstance(item, dict)])
    open_items = [item for item in items if item.get("status") == "open"]
    targets = {
        _canonical_token(value)
        for value in work_intent_ids
        if str(value or "").strip()
    }
    canonical_topic = _canonical_token(topic) if str(topic or "").strip() else ""
    canonical_kinds = {
        _canonical_token(value)
        for value in kinds
        if str(value or "").strip()
    }
    completed = {
        _canonical_token(value)
        for value in satisfied_actions
        if str(value or "").strip()
    }

    if not targets and not canonical_topic:
        eligible = [
            item
            for item in open_items
            if not canonical_kinds
            or _canonical_token(item.get("kind")) in canonical_kinds
            if not completed or _actions_satisfied(item, completed)
        ]
        matching = eligible if len(eligible) == 1 else []
    else:
        matching = [
            item
            for item in open_items
            if (
                not canonical_kinds
                or _canonical_token(item.get("kind")) in canonical_kinds
            )
            and (
                not completed or _actions_satisfied(item, completed)
            )
            and (
                (
                    bool(targets)
                    and _canonical_token(item.get("work_intent_id")) in targets
                )
                or (
                    bool(canonical_topic)
                    and _canonical_token(item.get("topic")) == canonical_topic
                )
            )
        ]

    affected: list[str] = []
    for obligation in matching:
        obligation["status"] = "resolved"
        obligation["resolved_at"] = observed_at
        obligation["resolved_message_id"] = evidence_message_id
        obligation["evidence_message_ids"] = list(dict.fromkeys([
            *list(obligation.get("evidence_message_ids") or []),
            evidence_message_id,
        ]))
        affected.append(str(obligation.get("id") or ""))

    return ObligationLedgerTransition(
        obligations=items,
        action="resolved" if affected else "none",
        affected_ids=tuple(item for item in affected if item),
    )


def mark_obligation_emitted(
    obligations: Iterable[dict[str, Any]],
    *,
    obligation_id: str,
    evidence_message_id: str,
    emitted_at: str,
) -> ObligationLedgerTransition:
    items = deepcopy([item for item in obligations if isinstance(item, dict)])
    obligation = next((
        item for item in items
        if str(item.get("id") or "") == str(obligation_id or "")
    ), None)
    if obligation is None or obligation.get("status") != "open":
        return ObligationLedgerTransition(obligations=items, action="none")
    obligation["last_emitted_at"] = emitted_at
    obligation["last_emitted_message_id"] = evidence_message_id
    obligation["latest_message_id"] = evidence_message_id
    return ObligationLedgerTransition(
        obligations=items,
        action="emitted",
        obligation=deepcopy(obligation),
        affected_ids=(str(obligation["id"]),),
    )


def _canonical_token(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip()).casefold()


def _actions_satisfied(item: dict[str, Any], completed: set[str]) -> bool:
    acceptable = {
        _canonical_token(value)
        for value in item.get("acceptable_actions") or []
    }
    if acceptable.intersection(completed):
        return True
    # Executing an authorized durable action fulfills an earlier suggestion
    # opportunity, but a suggestion never fulfills a pending execution request.
    durable = {
        "dispatch_agent", "decompose_task", "dispatch_execution_graph",
    }
    return bool("suggest_agent_task" in acceptable and durable.intersection(completed))


__all__ = [
    "InterventionObligationSpec",
    "ObligationLedgerTransition",
    "mark_obligation_emitted",
    "obligation_dedup_key",
    "open_or_update_obligation",
    "resolve_obligations",
]
