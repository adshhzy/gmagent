from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Literal

MemorySourceScope = Literal["auto", "channel", "direct", "channel_and_direct"]


@dataclass(frozen=True)
class MemorySourceResolution:
    """Memory source hints kept independent from the execution decision."""

    source_scope: MemorySourceScope = "auto"
    channel_names: tuple[str, ...] = ()
    explicit_channel_source: bool = False
    explicit_direct_source: bool = False
    mixed_sources: bool = False
    reason_codes: tuple[str, ...] = ()


_CLAUSE_BOUNDARY = "\uff0c,\u3002.!\uff01?\uff1f;\uff1b:\uff1a\n\r"
_GENERIC_CHANNEL_REFERENCES = {
    "all",
    "any",
    "current",
    "other",
    "related",
    "same",
    "that",
    "the",
    "this",
    "\u5168\u90e8",
    "\u5176\u5b83",
    "\u5176\u5b83\u76f8\u5173",
    "\u5176\u4ed6",
    "\u5176\u4ed6\u76f8\u5173",
    "\u5404\u4e2a",
    "\u7684\u6240\u6709",
    "\u6240\u6709",
    "\u5f53\u524d",
    "\u672c",
    "\u672c\u7fa4",
    "\u76f8\u5173",
    "\u8be5",
    "\u8fd9\u4e2a",
    "\u90a3\u4e2a",
}
_LEADING_REQUEST_WORDS = (
    "\u67e5\u4e00\u4e0b",
    "\u770b\u770b",
    "\u67e5\u8be2",
    "\u641c\u7d22",
    "\u8bf7\u5e2e\u5fd9",
    "\u8bf7\u5e2e\u6211",
    "\u5e2e\u5fd9",
    "\u5e2e\u6211",
    "\u8bf7",
    "\u7ed9\u6211",
    "\u6211\u8981",
    "\u6211\u60f3",
)


def _clean_channel_name(value: str) -> str:
    name = unicodedata.normalize("NFKC", value or "").strip()
    quoted = re.search(r"[\"'\u201c\u2018]([^\"'\u201d\u2019]{1,80})[\"'\u201d\u2019]", name)
    if quoted:
        name = quoted.group(1)
    name = name.strip(" \t\r\n\"'\u201c\u201d\u2018\u2019\u300a\u300b\u3010\u3011[]()\uff08\uff09")
    for prefix in _LEADING_REQUEST_WORDS:
        if name.startswith(prefix):
            name = name[len(prefix) :].strip()
            break
    name = re.sub(r"^(?:\u540d\u4e3a|\u53eb\u505a|\u53eb)\s*", "", name, flags=re.IGNORECASE)
    # Natural source references commonly put a demonstrative immediately
    # before the group marker (for example ``电子屏那个群里``).  The regex
    # deliberately captures the full candidate first so channel names that
    # themselves contain ``群`` are not truncated; remove only a terminal
    # demonstrative here, after extraction has established the boundary.
    name = re.sub(
        r"(?:\u8fd9\u4e2a|\u90a3\u4e2a|\u8be5|\u8fd9\u8fb9|\u90a3\u8fb9)$",
        "",
        name,
        flags=re.IGNORECASE,
    ).strip()
    name = re.sub(r"\s+", " ", name).strip()
    if not name or len(name) > 80:
        return ""
    if name.casefold() in _GENERIC_CHANNEL_REFERENCES:
        return ""
    if any(token in name for token in ("\u79c1\u804a", "\u5355\u804a")):
        return ""
    return name


def extract_explicit_channel_names(text: str) -> list[str]:
    """Extract explicit names and avoid truncating names containing group words."""

    normalized = unicodedata.normalize("NFKC", text or "")
    patterns = (
        (
            rf"[\"'\u201c\u2018]([^\"'\u201d\u2019{_CLAUSE_BOUNDARY}]{{1,80}})"
            rf"[\"'\u201d\u2019]\s*(?:\u8fd9\u4e2a|\u8be5|this\s+)?"
            rf"(?:\u7fa4\u804a|\u9891\u9053|channel|\u7fa4)"
        ),
        (
            rf"(?:(?<!\u6240)\u5728|\u4ece|\bfrom\b|\bin\b)\s*"
            rf"(?:\u540d\u4e3a|\u53eb\u505a|\u53eb)?\s*"
            rf"([^{_CLAUSE_BOUNDARY}]{{1,80}}?)\s*(?:\u8fd9\u4e2a|\u8be5|this\s+)?"
            rf"(?:\u7fa4\u804a|\u9891\u9053|channel)(?:\u91cc|\u4e2d|\u5185)?"
        ),
        (
            rf"(?:(?<!\u6240)\u5728|\u4ece)\s*(?:\u540d\u4e3a|\u53eb\u505a|\u53eb)?\s*"
            rf"([^{_CLAUSE_BOUNDARY}]{{1,80}})\u7fa4(?:\u91cc|\u4e2d|\u5185)"
        ),
        (
            rf"(?:^|[{_CLAUSE_BOUNDARY}])([^{_CLAUSE_BOUNDARY}\u5728\u4ece]{{1,80}}?)\s*"
            rf"(?:\u8fd9\u4e2a|\u90a3\u4e2a|\u8be5|\u8fd9\u8fb9|\u90a3\u8fb9)\s*"
            rf"(?:\u7fa4\u804a|\u9891\u9053|channel|\u7fa4)(?:\u91cc|\u4e2d|\u5185)?"
        ),
        (
            rf"(?:^|[\s{_CLAUSE_BOUNDARY}])([a-z0-9][a-z0-9_.-]{{0,79}})\s*"
            rf"(?:\u7fa4\u804a|\u9891\u9053|channel)"
        ),
    )
    names: list[str] = []
    for pattern in patterns:
        for match in re.finditer(pattern, normalized, flags=re.IGNORECASE):
            name = _clean_channel_name(match.group(1))
            if name and name not in names:
                names.append(name)
            if len(names) >= 4:
                return names
    return names


def _has_direct_source(text: str) -> bool:
    patterns = (
        r"(?:\u79c1\u804a|\u5355\u804a)(?:\u91cc|\u4e2d|\u5185|\u8bb0\u5f55|\u6d88\u606f|\u5bf9\u8bdd)",
        r"(?:\u79c1\u804a|\u5355\u804a)(?:\u544a\u8bc9|\u63d0\u5230|\u8bf4\u8fc7|\u8bf4\u7684|\u53d1\u7ed9|\u53d1\u9001)",
        (
            r"(?:\u6211|\u54b1(?:\u4eec)?)(?:\u548c|\u8ddf|\u4e0e)\u4f60"
            r"(?:\u4e4b\u95f4)?(?:\u7684)?"
            r"(?:\u79c1\u804a|\u5355\u804a|\u5bf9\u8bdd|\u804a\u5929)"
        ),
        r"\b(?:direct\s+message|private\s+chat|dm)\b",
    )
    return any(re.search(pattern, text, flags=re.IGNORECASE) for pattern in patterns)


def _excludes_direct_source(text: str) -> bool:
    return bool(
        re.search(
            r"(?:\u4e0d\u8981|\u4e0d\u67e5|\u4e0d\u770b|\u4e0d\u641c\u7d22|\u4e0d\u68c0\u7d22|"
            r"\u4e0d\u5305\u542b|\u6392\u9664|exclude)"
            r"[^\uff0c,\u3002.!\uff01?\uff1f;\uff1b:\uff1a\n\r]{0,12}"
            r"(?:\u79c1\u804a|\u5355\u804a|direct\s+message|private\s+chat|\bdm\b)",
            text,
            flags=re.IGNORECASE,
        )
    )


def _has_explicit_group_source(text: str) -> bool:
    unambiguous_markers = (
        "\u5176\u5b83\u7fa4",
        "\u5176\u4ed6\u7fa4",
        "\u6240\u6709\u7fa4",
        "\u5168\u90e8\u7fa4",
        "\u5404\u4e2a\u7fa4",
        "\u76f8\u5173\u7fa4\u804a",
        "\u4f60\u6240\u5728\u7684\u7fa4",
        "\u4f60\u8d1f\u8d23\u7684\u7fa4",
        "agent\u6240\u5728\u7684\u7fa4",
        "all channels",
        "other channels",
    )
    folded = text.casefold()
    if any(marker.casefold() in folded for marker in unambiguous_markers):
        return True
    cross_marker = "\u8de8\u7fa4" in text or "across channels" in folded
    if not cross_marker:
        return False
    product_markers = (
        "\u5f00\u53d1",
        "\u5b9e\u73b0",
        "\u4fee\u6539",
        "\u8bbe\u8ba1",
        "\u529f\u80fd",
        "\u80fd\u529b",
        "\u4ee3\u7801",
        "\u63a5\u53e3",
        "\u6d4b\u8bd5",
        "implement",
        "develop",
        "design",
        "feature",
        "code",
        "api",
        "test",
    )
    if any(marker.casefold() in folded for marker in product_markers):
        return False
    retrieval_markers = (
        "\u67e5\u8be2",
        "\u67e5\u627e",
        "\u641c\u7d22",
        "\u68c0\u7d22",
        "\u56de\u987e",
        "\u6c47\u603b",
        "\u603b\u7ed3",
        "\u8fdb\u5c55",
        "\u4e0a\u6b21",
        "\u4e4b\u524d",
        "\u8bb0\u5f55",
        "\u6d88\u606f",
        "search",
        "find",
        "summarize",
        "history",
        "progress",
    )
    return any(marker.casefold() in folded for marker in retrieval_markers)


def _excludes_group_source(text: str) -> bool:
    return bool(
        re.search(
            r"(?:\u4e0d\u8981|\u4e0d\u67e5|\u4e0d\u770b|\u4e0d\u641c\u7d22|\u4e0d\u68c0\u7d22|"
            r"\u4e0d\u5305\u542b|\u6392\u9664|exclude)"
            r"[^\uff0c,\u3002.!\uff01?\uff1f;\uff1b:\uff1a\n\r]{0,12}"
            r"(?:\u7fa4\u804a|\u7fa4|\u9891\u9053|channels?)",
            text,
            flags=re.IGNORECASE,
        )
    )


def resolve_memory_sources(text: str) -> MemorySourceResolution:
    normalized = unicodedata.normalize("NFKC", text or "")
    channel_names = extract_explicit_channel_names(normalized)
    direct = _has_direct_source(normalized) and not _excludes_direct_source(normalized)
    group = (
        bool(channel_names) or _has_explicit_group_source(normalized)
    ) and not _excludes_group_source(normalized)

    if group and direct:
        scope: MemorySourceScope = "channel_and_direct" if channel_names else "auto"
    elif group:
        scope = "channel"
    elif direct:
        scope = "direct"
    else:
        scope = "auto"

    reasons: list[str] = []
    if channel_names:
        reasons.append("explicit_source_channel")
    elif group:
        reasons.append("explicit_agent_channel_source")
    if direct:
        reasons.append("explicit_requester_agent_direct_source")
    if group and direct:
        reasons.append("mixed_group_and_requester_direct_sources")
    if _excludes_direct_source(normalized):
        reasons.append("requester_direct_source_excluded")
    if _excludes_group_source(normalized):
        reasons.append("agent_channel_source_excluded")

    return MemorySourceResolution(
        source_scope=scope,
        channel_names=tuple(channel_names),
        explicit_channel_source=group,
        explicit_direct_source=direct,
        mixed_sources=group and direct,
        reason_codes=tuple(reasons),
    )
