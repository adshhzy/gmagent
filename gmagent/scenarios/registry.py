from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from .errors import ScenarioNotFoundError


class ParticipantSelectorDefinition(BaseModel):
    actor_type: Literal["agent"] = Field(default="agent", alias="actorType")
    active_only: bool = Field(default=True, alias="activeOnly")
    execution_backend_required: bool = Field(
        default=True,
        alias="executionBackendRequired",
    )
    respect_project_access: bool = Field(default=True, alias="respectProjectAccess")

    model_config = {"populate_by_name": True, "extra": "forbid"}


class ScenarioDefinition(BaseModel):
    schema_version: Literal["1.0"] = Field(default="1.0", alias="schemaVersion")
    id: str
    version: str
    status: Literal["active", "disabled"] = "active"
    title: str
    family: Literal["status_collection_v1"] = "status_collection_v1"
    topology_policy: Literal["locked"] = Field(default="locked", alias="topologyPolicy")
    allowed_roles: list[str] = Field(default_factory=list, alias="allowedRoles")
    participant_selector: ParticipantSelectorDefinition = Field(alias="participantSelector")
    report_schema_version: Literal["1.0"] = Field(
        default="1.0",
        alias="reportSchemaVersion",
    )
    defaults: dict[str, Any] = Field(default_factory=dict)
    policies: dict[str, Any] = Field(default_factory=dict)

    model_config = {"populate_by_name": True, "extra": "forbid"}

    def canonical_payload(self) -> dict[str, Any]:
        return self.model_dump(mode="json", by_alias=True)

    @property
    def sha256(self) -> str:
        encoded = json.dumps(
            self.canonical_payload(),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()


class ScenarioRegistry:
    def __init__(self, definitions_path: str | Path | None = None) -> None:
        self.definitions_path = Path(definitions_path or Path(__file__).with_name("definitions"))
        self._definitions = self._load()

    def _load(self) -> dict[str, list[ScenarioDefinition]]:
        loaded: dict[str, list[ScenarioDefinition]] = {}
        if not self.definitions_path.exists():
            return loaded
        for path in sorted(self.definitions_path.glob("*.json")):
            definition = ScenarioDefinition.model_validate_json(
                path.read_text(encoding="utf-8"),
            )
            loaded.setdefault(definition.id, []).append(definition)
        for definitions in loaded.values():
            definitions.sort(key=lambda item: _version_key(item.version), reverse=True)
        return loaded

    def match(self, scenario_type: str) -> ScenarioDefinition:
        candidates = [
            item
            for item in self._definitions.get(scenario_type, [])
            if item.status == "active"
        ]
        if not candidates:
            raise ScenarioNotFoundError(
                f"no active SOP definition for scenario type {scenario_type}",
            )
        return candidates[0]

    def get(self, scenario_type: str, version: str) -> ScenarioDefinition:
        definition = next(
            (
                item
                for item in self._definitions.get(scenario_type, [])
                if item.version == version
            ),
            None,
        )
        if definition is None:
            raise ScenarioNotFoundError(
                f"SOP {scenario_type}@{version} was not found",
            )
        return definition

    def add(self, definition: ScenarioDefinition) -> None:
        definitions = self._definitions.setdefault(definition.id, [])
        definitions[:] = [item for item in definitions if item.version != definition.version]
        definitions.append(definition)
        definitions.sort(key=lambda item: _version_key(item.version), reverse=True)

    def list(self, *, include_disabled: bool = False) -> list[ScenarioDefinition]:
        return [
            item
            for scenario_id in sorted(self._definitions)
            for item in self._definitions[scenario_id]
            if include_disabled or item.status == "active"
        ]


def _version_key(value: str) -> tuple[int, ...]:
    try:
        return tuple(int(part) for part in value.split("."))
    except ValueError:
        return (0,)
