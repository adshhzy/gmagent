from __future__ import annotations

"""Opaque transport identities for golden evaluations.

Golden case and message identifiers are useful to humans but some generated
fixtures contain labels such as ``dependency_cancel`` or ``agent_revision``.
Those labels must not become semantic evidence for the model.  This module
keeps runtime identifiers opaque and restores the golden identifiers only
after inference, before scoring and persistence.
"""

from dataclasses import dataclass
from hashlib import sha256
from typing import Any


@dataclass(frozen=True)
class EvaluationIdentityMap:
    group_id: str
    to_runtime: dict[str, str]
    to_golden: dict[str, str]

    @classmethod
    def for_case(
        cls,
        case_id: str,
        messages: list[dict[str, Any]],
        *,
        opaque_ids: list[str] | None = None,
    ) -> "EvaluationIdentityMap":
        group_id = f"eval-g-{_digest(case_id, 'group')}"
        to_runtime: dict[str, str] = {
            str(message.get("id")): (
                f"eval-m-{index:03d}-{_digest(case_id, str(message.get('id')))}"
            )
            for index, message in enumerate(messages, start=1)
            if str(message.get("id") or "").strip()
        }
        for index, value in enumerate(opaque_ids or [], start=1):
            normalized = str(value or "").strip()
            if not normalized or normalized in to_runtime:
                continue
            to_runtime[normalized] = (
                f"eval-x-{index:03d}-{_digest(case_id, normalized)}"
            )
        to_runtime[case_id] = group_id
        return cls(
            group_id=group_id,
            to_runtime=to_runtime,
            to_golden={
                group_id: case_id,
                **{runtime: golden for golden, runtime in to_runtime.items()},
            },
        )

    def runtime_message(self, message: dict[str, Any]) -> dict[str, Any]:
        value = _map_exact(message, self.to_runtime)
        value["groupId"] = self.group_id
        return value

    def runtime_value(self, value: Any) -> Any:
        """Map golden message identities inside an arbitrary fixture value.

        Post-dispatch golden cases seed a production-shaped runtime snapshot
        before the follow-up messages are ingested.  Evidence links in that
        snapshot must use the same opaque IDs as normal golden messages; they
        must not leak human-readable case labels into semantic inference.
        """

        return _map_exact(value, self.to_runtime)

    def restore_snapshot(self, snapshot: dict[str, Any]) -> dict[str, Any]:
        return _map_exact(snapshot, self.to_golden)


def _digest(case_id: str, value: str) -> str:
    return sha256(f"{case_id}\0{value}".encode("utf-8")).hexdigest()[:12]


def _map_exact(value: Any, mapping: dict[str, str]) -> Any:
    if isinstance(value, dict):
        return {key: _map_exact(item, mapping) for key, item in value.items()}
    if isinstance(value, list):
        return [_map_exact(item, mapping) for item in value]
    if isinstance(value, tuple):
        return tuple(_map_exact(item, mapping) for item in value)
    if isinstance(value, str):
        return mapping.get(value, value)
    return value


__all__ = ["EvaluationIdentityMap"]
