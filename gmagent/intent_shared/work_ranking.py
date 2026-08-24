from __future__ import annotations

"""Lexical recall ranking; this module never establishes a semantic link."""

import re
from dataclasses import dataclass
from typing import Any

from ..schema import ChatMessage
from .work_projection import evidence_ids, work_text, work_title, work_view


_WORD_RE = re.compile(r"[A-Za-z0-9_\-]+|[\u4e00-\u9fff]{2,}")
_TERMINAL = {"completed", "cancelled", "closed", "rejected", "ignored"}
_TYPE_PRIORITY = {"task": 3, "candidate": 2, "goal": 1}


@dataclass(frozen=True, slots=True)
class WorkCandidate:
    identity: str
    ordinal: int
    kind: str
    active: bool
    durable: bool
    title: str
    text: str
    evidence_message_ids: frozenset[str]
    thread_id: str
    view: dict[str, Any]

    @property
    def ref(self) -> str:
        return f"{self.kind}:{self.view['id']}"


def build_work_catalog(
    *,
    tasks: dict[str, dict[str, Any]],
    candidates: list[dict[str, Any]],
    goals: list[dict[str, Any]],
    max_fact_items: int,
) -> list[WorkCandidate]:
    by_identity: dict[str, WorkCandidate] = {}
    ordinal = 0
    for kind, records in (
        ("task", tasks.values()), ("candidate", candidates), ("goal", goals),
    ):
        for record in records:
            if not isinstance(record, dict) or not record.get("id"):
                continue
            status = str(record.get("status") or "open")
            item = WorkCandidate(
                identity=_work_identity(kind, record), ordinal=ordinal,
                kind=kind, active=status not in _TERMINAL,
                durable=kind in {"task", "candidate"},
                title=work_title(record), text=work_text(record),
                evidence_message_ids=frozenset(evidence_ids(record)),
                thread_id=str(record.get("thread_id") or ""),
                view=work_view(kind, record, max_fact_items=max_fact_items),
            )
            current = by_identity.get(item.identity)
            if current is None or (
                item.active, _TYPE_PRIORITY[item.kind], item.ordinal,
            ) > (
                current.active, _TYPE_PRIORITY[current.kind], current.ordinal,
            ):
                by_identity[item.identity] = item
            ordinal += 1
    return list(by_identity.values())


def rank_work_for_message(
    message: ChatMessage,
    catalog: list[WorkCandidate],
    *,
    limit: int,
) -> tuple[list[WorkCandidate], dict[str, tuple[str, ...]]]:
    lowered = str(message.text or "").casefold()
    tokens = _tokens(message.text)
    scored: list[tuple[float, int, WorkCandidate, tuple[str, ...]]] = []
    active_fallbacks: list[WorkCandidate] = []
    for item in catalog:
        reasons: list[str] = []
        lexical_score = _overlap(tokens, _tokens(item.text))
        score = lexical_score
        if lexical_score > 0:
            reasons.append("lexical_overlap")
        if str(item.view["id"]).casefold() in lowered:
            score += 100.0
            reasons.append("exact_id")
        if len(item.title) >= 2 and item.title.casefold() in lowered:
            score += 80.0
            reasons.append("exact_title")
        if message.reply_to_message_id in item.evidence_message_ids:
            score += 60.0
            reasons.append("reply_lineage")
        if message.thread_id and item.thread_id == message.thread_id:
            score += 40.0
            reasons.append("thread_lineage")
        if item.active:
            score += 1.0
        if score > 1.0:
            scored.append((score, item.ordinal, item, tuple(dict.fromkeys(reasons))))
        if item.active and item.durable:
            active_fallbacks.append(item)
    ranked = [
        value[2] for value in sorted(
            scored, key=lambda value: (value[0], value[1]), reverse=True,
        )
    ]
    matched = {
        value[2].identity: value[3]
        for value in scored
        if value[3]
    }
    identities = set(matched)
    fallbacks = sorted(active_fallbacks, key=lambda item: item.ordinal, reverse=True)
    for item in fallbacks:
        if item.identity not in identities:
            ranked.append(item)
            identities.add(item.identity)
        if len(ranked) >= limit:
            break
    result = ranked[:limit]
    if fallbacks and not any(item.durable for item in result):
        if result and len(result) >= limit:
            result[-1] = fallbacks[0]
        else:
            result.append(fallbacks[0])
    return result, matched


def _work_identity(kind: str, record: dict[str, Any]) -> str:
    stable = str(
        record.get("work_intent_id") or record.get("canonical_work_id") or ""
    ).strip()
    return stable or f"{kind}:{record.get('id')}"


def _tokens(value: Any) -> set[str]:
    tokens: set[str] = set()
    for item in _WORD_RE.findall(str(value or "")):
        lowered = item.lower()
        tokens.add(lowered)
        if re.fullmatch(r"[\u4e00-\u9fff]+", item) and len(item) > 2:
            for width in (2, 3):
                tokens.update(
                    item[index:index + width]
                    for index in range(0, len(item) - width + 1)
                )
    return tokens


def _overlap(left: set[str], right: set[str]) -> float:
    if not left or not right:
        return 0.0
    return len(left & right) / max(1, len(left | right)) * 10.0


__all__ = ["WorkCandidate", "build_work_catalog", "rank_work_for_message"]
