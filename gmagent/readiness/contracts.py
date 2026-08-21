from __future__ import annotations

"""Declarative contracts for typed readiness evaluation."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Requirement:
    name: str
    any_of: tuple[str, ...]
    weight: int
    required: bool = True


@dataclass(frozen=True, slots=True)
class ReadinessProfile:
    task_kinds: tuple[str, ...]
    contract: str
    label: str
    requirements: tuple[Requirement, ...]
    minimum_score: int | None = None
    score_required: tuple[str, ...] = ()
    alternative_required_sets: tuple[tuple[str, ...], ...] = ()


__all__ = ["ReadinessProfile", "Requirement"]
