"""Pure helpers for translating user language into memory retrieval queries.

The module does not authorize execution or choose an Agent.  It enriches an
already-authorized intent with bounded, explainable retrieval vocabulary.
"""

from __future__ import annotations

from dataclasses import dataclass


_VAGUE_REFERENCES = (
    "\u90a3\u4e2a",  # 那个
    "\u4e4b\u524d\u7684",  # 之前的
    "\u4e0a\u6b21\u7684",  # 上次的
    "\u5b83",  # 它
    "that one",
    "the previous one",
)

_RESPONSIBILITY_QUERY = (
    "\u8d1f\u8d23 \u53c2\u4e0e \u4efb\u52a1 \u9879\u76ee \u5f53\u524d\u72b6\u6001 "
    "\u5df2\u5b8c\u6210 \u672a\u5b8c\u6210 \u963b\u585e \u98ce\u9669 "
    "\u4ea4\u4ed8\u7269 \u4e0b\u4e00\u6b65 \u8d1f\u8d23\u4eba"
)


@dataclass(frozen=True)
class MemoryQueryTranslation:
    search_queries: tuple[str, ...]
    dimensions: tuple[str, ...]
    unresolved_references: tuple[str, ...]


def translate_memory_queries(
    *,
    original_query: str,
    model_queries: list[str],
    query_class: str,
    dimensions: list[str],
    limit: int = 6,
) -> MemoryQueryTranslation:
    """Merge model understanding with safe deterministic expansions.

    The complete user instruction always remains first for provenance.  Model
    rewrites are preserved because they can resolve a vague instruction from
    recent context.  Deterministic expansions add only generic evidence terms;
    they never invent a project, channel, person or file name.
    """

    original = str(original_query or "").strip()
    values = [original, *(str(item).strip() for item in model_queries)]
    if query_class in {"responsibility_overview", "status_overview"}:
        values.append(_RESPONSIBILITY_QUERY)
        if not dimensions:
            dimensions = [
                "status",
                "owner",
                "deliverables",
                "blockers",
                "risks",
                "next_steps",
            ]
    queries = tuple(dict.fromkeys(item for item in values if item))[:limit]
    normalized_dimensions = tuple(
        dict.fromkeys(str(item).strip() for item in dimensions if str(item).strip())
    )[:8]
    unresolved = tuple(
        marker for marker in _VAGUE_REFERENCES if marker.casefold() in original.casefold()
    )
    return MemoryQueryTranslation(
        search_queries=queries,
        dimensions=normalized_dimensions,
        unresolved_references=unresolved,
    )
