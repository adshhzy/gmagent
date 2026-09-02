from __future__ import annotations

"""Compatibility export for version-neutral LLM metadata aggregation."""

from ..llm_call_meta import combine_llm_call_meta


combine_call_meta = combine_llm_call_meta


__all__ = ["combine_call_meta"]
