from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Iterable

from .integration_schema import ActorRef

# Keep this module ASCII-source-safe. Deployments have historically checked out
# Python sources under inconsistent Windows code pages.
_WRAPPERS = (
    "@\uff20 \t\r\n,\uff0c:\uff1a;\uff1b\u3001\u3002.!\uff01?\uff1f"
    "()\uff08\uff09[]\u3010\u3011{}\u2018\u2019\u201c\u201d\"'\u300c\u300d"
)
_BEFORE = re.compile(
    r"(?:\u8bf7|\u8ba9|\u53eb|\u627e|\u9ebb\u70e6|\u4ea4\u7ed9|"
    r"\u5b89\u6392\u7ed9|\u6307\u5b9a|\u54a8\u8be2|\u95ee\u95ee|\u7531)\s*$"
)
_AFTER = re.compile(
    r"^\s*(?:[,\uff0c:\uff1a;\uff1b\u3001\u3002.!\uff01?\uff1f]\s*)?"
    r"(?:\u8bf7|\u6765|\u80fd\u5426|\u53ef\u4ee5|\u5e2e\u5fd9|"
    r"\u5e2e\u6211|\u5904\u7406|\u56de\u7b54|\u56de\u590d|"
    r"\u770b\u770b|\u770b\u4e0b|\u67e5(?:\u770b|\u8be2)?|"
    r"\u5206\u6790|\u6267\u884c|\u8d1f\u8d23|\u603b\u7ed3|"
    r"\u6574\u7406|\u751f\u6210|\u4fee\u6539|\u786e\u8ba4|"
    r"\u8bc4\u5ba1|\u8c03\u67e5|\u8c03\u7814|\u544a\u8bc9|"
    r"\u4f60\u597d|\u60a8\u597d|\u55e8|\u54c8\u55bd|\u4f60\u662f\u8c01|"
    r"hello|hi|hey)"
)
_NEGATED = re.compile(
    r"(?:\u4e0d\u8981|\u522b|\u65e0\u9700|\u4e0d\u7528|"
    r"\u4e0d\u8ba9|\u7981\u6b62|\u4e0d\u662f).{0,3}$"
)
_REFERENCE = re.compile(
    r"^\s*(?:\u7684|\u8fd9\u4e2a|\u90a3\u4e2a|\u4e0a\u6b21|"
    r"\u4e4b\u524d|\u540d\u79f0|\u80fd\u529b|\u72b6\u6001|\u4efb\u52a1)"
)
_COMPARISON = re.compile(
    r"(?:\u548c|\u4e0e|\u8ddf|\u8fd8\u662f|\u4ee5\u53ca|"
    r"\u6216\u8005|\u533a\u522b|\u6bd4\u8f83)"
)


@dataclass(frozen=True)
class AgentAddressingResolution:
    status: str
    relation: str = ""
    member_ids: tuple[str, ...] = ()
    agent_ids: tuple[str, ...] = ()
    resolved_alias: str = ""
    confidence: float = 0.0
    span: tuple[int, int] | None = None
    reason: str = ""

    @property
    def matched(self) -> bool:
        return self.status == "resolved" and len(self.member_ids) == 1


def normalize_agent_text(value: Any) -> str:
    value = unicodedata.normalize("NFKC", str(value or "")).casefold()
    return re.sub(r"\s+", " ", value).strip()


def _agent_id(member: ActorRef) -> str:
    metadata = member.metadata if isinstance(member.metadata, dict) else {}
    execution = metadata.get("execution") if isinstance(metadata.get("execution"), dict) else {}
    return str(execution.get("agent_id") or "").strip()


def _aliases(member: ActorRef) -> Iterable[str]:
    metadata = member.metadata if isinstance(member.metadata, dict) else {}
    execution = metadata.get("execution") if isinstance(metadata.get("execution"), dict) else {}
    values: list[Any] = [member.display_name]
    if isinstance(metadata.get("aliases"), list):
        values.extend(metadata["aliases"])
    values.append(execution.get("agent_name"))
    seen: set[str] = set()
    for value in values:
        alias = normalize_agent_text(value)
        if len(alias) >= 2 and alias not in seen:
            seen.add(alias)
            yield alias


def resolve_agent_addressing(
    text: str,
    members: list[ActorRef],
    *,
    require_execution_id: bool = True,
) -> AgentAddressingResolution:
    """Resolve a direct address or delegation against a controlled Agent catalog."""
    normalized = normalize_agent_text(text)
    if not normalized:
        return AgentAddressingResolution("not_found", reason="empty_text")
    occurrences: list[tuple[int, int, ActorRef, str]] = []
    for member in members:
        metadata = member.metadata if isinstance(member.metadata, dict) else {}
        if member.actor_type != "agent" or metadata.get("enabled") is False:
            continue
        for alias in _aliases(member):
            for match in re.finditer(re.escape(alias), normalized):
                occurrences.append((match.start(), match.end(), member, alias))
    if not occurrences:
        return AgentAddressingResolution("not_found", reason="agent_alias_not_found")

    longest_at: dict[int, int] = {}
    for start, end, _, _ in occurrences:
        longest_at[start] = max(longest_at.get(start, 0), end - start)
    occurrences = [item for item in occurrences if item[1] - item[0] == longest_at[item[0]]]
    if len({str(item[2].id) for item in occurrences}) > 1 and _COMPARISON.search(normalized):
        return AgentAddressingResolution(
            "not_addressing", relation="comparison", reason="agent_comparison"
        )

    candidates: list[tuple[int, int, ActorRef, str, str, float]] = []
    saw_negation = False
    saw_reference = False
    for start, end, member, alias in occurrences:
        before, after = normalized[:start], normalized[end:]
        local_before = before[-12:]
        if _NEGATED.search(local_before):
            saw_negation = True
            continue
        if not before.strip(_WRAPPERS):
            if _REFERENCE.search(after):
                saw_reference = True
                continue
            if after and (_AFTER.search(after) or after[0] in _WRAPPERS):
                candidates.append((start, end, member, alias, "direct_address", 0.99))
                continue
        if _BEFORE.search(local_before):
            candidates.append((start, end, member, alias, "delegation", 0.98))
        elif _AFTER.search(after):
            candidates.append((start, end, member, alias, "delegation", 0.97))
        else:
            saw_reference = True
    if not candidates:
        if saw_negation:
            return AgentAddressingResolution(
                "not_addressing", relation="negated", reason="agent_addressing_negated"
            )
        return AgentAddressingResolution(
            "not_addressing",
            relation="reference" if saw_reference else "",
            reason="ordinary_agent_reference",
        )

    strongest_length = max(item[1] - item[0] for item in candidates)
    strongest = [item for item in candidates if item[1] - item[0] == strongest_length]
    by_member = {str(item[2].id): item for item in strongest}
    if len(by_member) != 1:
        return AgentAddressingResolution(
            "ambiguous", resolved_alias=strongest[0][3], reason="named_agent_ambiguous"
        )
    start, end, member, alias, relation, confidence = next(iter(by_member.values()))
    agent_id = _agent_id(member)
    if require_execution_id and not agent_id:
        return AgentAddressingResolution(
            "invalid",
            relation=relation,
            member_ids=(str(member.id),),
            resolved_alias=alias,
            span=(start, end),
            reason="named_agent_missing_execution_id",
        )
    return AgentAddressingResolution(
        "resolved",
        relation,
        (str(member.id),),
        (agent_id,) if agent_id else (),
        alias,
        confidence,
        (start, end),
        "matched",
    )
