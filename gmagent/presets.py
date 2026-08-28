from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from .evaluation import build_evaluation_contract


ROOT = Path(__file__).resolve().parent.parent
PRESET_DIR = ROOT / "presets"
GOLDEN_TEST_DIR = ROOT / "golden_test"
GOLDEN_ADJUNCT_DIRS = ("post_dispatch_lifecycle",)
EVALUATION_CONTRACTS_PATH = GOLDEN_TEST_DIR / "evaluation_contracts.json"
PRESET_ID_PATTERN = re.compile(r"^[a-zA-Z0-9_-]+$")
SCENARIO_SOURCES = {"regular", "golden"}
SCENARIO_STYLES = {
    "diagnostic",
    "curated_conversation",
    "production_simulation",
}
AGENT_NAME_PATTERN = re.compile(r"(?<![A-Za-z0-9_-])([A-Z][A-Za-z0-9]*Agent)(?![A-Za-z0-9_-])")
CHINESE_AGENT_REFERENCE_PATTERN = re.compile(
    # Do not use bare ``请`` as a boundary: in “请立即派数据运维助手” it
    # greedily turned the action phrase “立即派数据运维助手” into a second,
    # fictitious Agent identity.  Concrete assignment verbs and @ mentions
    # remain unambiguous roster evidence.
    r"(?:请让|请派|交给|派给|@|让|派|由)\s*"
    r"([\u4e00-\u9fffA-Za-z0-9_-]{2,16}(?:助手|智能体))"
)
AGENT_REFERENCE_FIELDS = {"target_agent", "assigned_agent", "agent_name", "agent"}


def complete_group_members(preset: dict[str, Any]) -> list[dict[str, Any]]:
    """Return a complete runtime roster for a preset or golden scenario.

    Scenario files predate executable Agent routing, so some contain only chat
    messages while others name an Agent only in their expected result. Preserve
    every explicit member and fill only identities that the scenario itself
    proves must be in the group.
    """
    members = [
        dict(member)
        for member in (preset.get("group_members") or [])
        if isinstance(member, dict) and _member_name(member)
    ]
    # A scenario may mention an Agent by its IM id/alias while displaying a
    # Chinese name in the roster.  Treat every directory reference as the same
    # identity; otherwise completion creates a second synthetic Agent and exact
    # resolution becomes ambiguous at dispatch time.
    known_names = {
        reference
        for member in members
        for reference in _member_reference_keys(member)
    }
    authority_names = _scenario_authority_names(preset, members)

    for message in preset.get("messages") or []:
        if not isinstance(message, dict):
            continue
        author = str(message.get("author") or "").strip()
        if not author or author.casefold() in known_names:
            continue
        members.append(_inferred_human_member(author, author in authority_names))
        known_names.add(author.casefold())

    for agent_name in sorted(_referenced_agent_names(preset)):
        if agent_name.casefold() in known_names:
            continue
        members.append(_inferred_agent_member(agent_name))
        known_names.add(agent_name.casefold())
    return members


def _member_reference_keys(member: dict[str, Any]) -> set[str]:
    metadata = (
        member.get("metadata")
        if isinstance(member.get("metadata"), dict)
        else {}
    )
    values: list[Any] = [
        _member_name(member),
        member.get("id"),
        member.get("name"),
        member.get("displayName"),
        member.get("display_name"),
    ]
    for raw_aliases in (
        member.get("aliases"),
        member.get("alias"),
        metadata.get("aliases"),
        metadata.get("alias"),
    ):
        values.extend(
            raw_aliases if isinstance(raw_aliases, list) else [raw_aliases]
        )
    return {
        str(value or "").strip().lstrip("@").casefold()
        for value in values
        if str(value or "").strip()
    }


def scenario_group_member_issues(preset: dict[str, Any]) -> dict[str, list[str]]:
    """Report scenario identities that are absent from its current roster."""
    member_names: set[str] = set()
    for member in preset.get("group_members") or []:
        if not isinstance(member, dict):
            continue
        metadata = member.get("metadata") or {}
        aliases: list[Any] = [
            _member_name(member),
            str(member.get("id") or "").strip(),
            str(member.get("name") or "").strip(),
        ]
        for raw_aliases in (member.get("aliases"), metadata.get("aliases")):
            if not raw_aliases:
                continue
            aliases.extend(raw_aliases if isinstance(raw_aliases, list) else [raw_aliases])
        member_names.update(
            str(alias).strip().casefold()
            for alias in aliases
            if str(alias).strip()
        )
    missing_authors = sorted({
        author
        for message in (preset.get("messages") or [])
        if isinstance(message, dict)
        for author in [str(message.get("author") or "").strip()]
        if author and author.casefold() not in member_names
    })
    missing_agents = sorted({
        name
        for name in _referenced_agent_names(preset)
        if name.casefold() not in member_names
    })
    return {
        "missing_authors": missing_authors,
        "missing_agents": missing_agents,
    }


def list_presets(source: str = "regular") -> list[dict[str, Any]]:
    normalized_source = _normalize_source(source)
    return [_scenario_summary(path, normalized_source) for path in _scenario_paths(normalized_source)]


def resolve_scenario_style(preset: dict[str, Any]) -> str:
    """Return the benchmark style without relying on filename heuristics.

    Older golden cases predate explicit style metadata. Template-generated
    cases are diagnostic by construction; independently authored cases form a
    lighter conversational slice. New high-fidelity cases must opt in to
    ``production_simulation`` and satisfy the golden validator's realism
    profile.
    """
    declared = str(preset.get("scenario_style") or "").strip()
    if declared in SCENARIO_STYLES:
        return declared
    if preset.get("generated_by"):
        return "diagnostic"
    return "curated_conversation"


def load_preset(preset_id: str | None = None, source: str = "regular") -> dict[str, Any]:
    normalized_source = _normalize_source(source)
    paths_by_id = {
        (_read_preset(path).get("id") or path.stem): path
        for path in _scenario_paths(normalized_source)
    }
    if not paths_by_id:
        return {"id": "empty", "title": "No presets", "messages": []}

    selected_id = preset_id or next(iter(paths_by_id))
    if not PRESET_ID_PATTERN.match(selected_id):
        raise KeyError(selected_id)

    path = paths_by_id.get(selected_id)
    if path is None:
        raise KeyError(selected_id)

    preset = _read_preset(path)
    preset["id"] = preset.get("id") or selected_id
    preset["messages"] = preset.get("messages") or []
    preset["group_members"] = complete_group_members(preset)
    preset["source"] = normalized_source
    if normalized_source == "golden":
        preset["evaluation"] = _golden_evaluation_payload(preset)
    return preset


def _read_preset(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _member_name(member: dict[str, Any]) -> str:
    return str(
        member.get("displayName")
        or member.get("display_name")
        or member.get("name")
        or ""
    ).strip()


def _scenario_authority_names(
    preset: dict[str, Any],
    members: list[dict[str, Any]],
) -> set[str]:
    names = {
        _member_name(member)
        for member in members
        if (
            member.get("decision_authority")
            or member.get("decisionAuthority")
            or (member.get("metadata") or {}).get("decision_authority")
            or str(member.get("role") or "") in {"decision_maker", "incident_commander"}
            or "decision_maker" in (member.get("roles") or [])
        )
    }
    for checkpoint in preset.get("checkpoints") or []:
        action = checkpoint.get("human_action") if isinstance(checkpoint, dict) else None
        actor = str((action or {}).get("actor") or "").strip()
        if actor:
            names.add(actor)
    if preset.get("expected_agent_task"):
        human_authors = [
            str(message.get("author") or "").strip()
            for message in (preset.get("messages") or [])
            if isinstance(message, dict)
            and str(message.get("author") or "").strip()
            and str(message.get("author") or "").strip() != "GM-Agent"
        ]
        if human_authors:
            names.add(human_authors[-1])
    return names


def _inferred_human_member(name: str, explicit_authority: bool) -> dict[str, Any]:
    if name == "GM-Agent":
        return {
            "id": _stable_actor_id("system", name),
            "displayName": name,
            "actorType": "system",
            "roles": ["group_moderator"],
            "metadata": {"role": "group_moderator", "system_actor": True},
        }

    authority_hint = any(token in name.casefold() for token in (
        "pm-", "lead-", "director-", "负责人", "指挥官",
    ))
    decision_authority = explicit_authority or authority_hint
    role = "decision_maker" if decision_authority else _inferred_human_role(name)
    metadata: dict[str, Any] = {"role": role, "inferred_from_scenario": True}
    if decision_authority:
        metadata["decision_authority"] = True
    return {
        "id": _stable_actor_id("user", name),
        "displayName": name,
        "actorType": "human",
        "roles": [role],
        "metadata": metadata,
    }


def _inferred_human_role(name: str) -> str:
    lowered = name.casefold()
    role_hints = (
        (("qa", "测试", "质量"), "qa"),
        (("sre", "ops", "运维"), "operations"),
        (("data", "数据"), "data_owner"),
        (("legal", "法务"), "legal_reviewer"),
        (("security", "安全"), "security_reviewer"),
        (("sales", "销售"), "sales"),
        (("finance", "财务"), "finance"),
        (("cs-", "客服", "客户成功"), "customer_success"),
        (("dev", "engineer", "backend", "frontend", "研发"), "engineer"),
        (("design", "设计"), "designer"),
    )
    for tokens, role in role_hints:
        if any(token in lowered for token in tokens):
            return role
    return "member"


def _referenced_agent_names(value: Any, field_name: str | None = None) -> set[str]:
    names: set[str] = set()
    if isinstance(value, dict):
        for key, item in value.items():
            names.update(_referenced_agent_names(item, str(key)))
        return names
    if isinstance(value, list):
        for item in value:
            names.update(_referenced_agent_names(item, field_name))
        return names
    if not isinstance(value, str):
        return names

    text = value.strip()
    if (
        field_name in AGENT_REFERENCE_FIELDS
        and text
        and text.casefold() != "agent"
    ):
        # Explicit schema fields are authoritative identities.  Older presets
        # used English names ending in ``Agent``; production-facing presets now
        # use Chinese display names such as “测试用例助手”.  Requiring an English
        # suffix silently dropped those Agents from the runtime roster and made
        # routing fall back to legacy internal aliases.
        names.add(text)
    names.update(
        match.group(1)
        for match in AGENT_NAME_PATTERN.finditer(value)
        if match.group(1) != "Agent"
    )
    names.update(
        match.group(1)
        for match in CHINESE_AGENT_REFERENCE_PATTERN.finditer(value)
    )
    return names


def _inferred_agent_member(name: str) -> dict[str, Any]:
    agent_key, roles, capabilities = _agent_profile(name)
    return {
        "id": _stable_actor_id("agent", name),
        "displayName": name,
        "actorType": "agent",
        "roles": roles,
        "metadata": {
            "role": roles[0],
            "inferred_from_scenario": True,
            "capabilities": capabilities,
            "execution": {
                "backend": "hermes",
                "agent_key": agent_key,
                "agent_name": name,
                "context_policy": "provided_context_only",
                "runtime_profile": "hermes_oneshot",
                "execution_mode": "hermes_oneshot",
                "artifact_transfer_mode": "inline",
                "timeout_seconds": 1800,
                "max_concurrency": 1,
            },
        },
    }


def _agent_profile(name: str) -> tuple[str, list[str], list[dict[str, str]]]:
    lowered = name.casefold()
    profiles = (
        (("data", "数据运维", "数据"), "data", ["data_analyst"], [("data_analysis", "数据分析")]),
        (("research", "调研", "研究"), "research", ["research_specialist"], [("research", "公开资料调研")]),
        (("writing", "内容撰写", "写作"), "writing", ["writing_specialist"], [("writing", "文档与沟通写作")]),
        (("testcase", "qa", "测试用例", "测试"), "test", ["test_specialist"], [("test_case_generation", "测试用例生成")]),
        (("runbook", "复盘总结", "复盘"), "incident", ["operations_specialist"], [("runbook_generation", "运行手册生成")]),
    )
    for tokens, agent_key, roles, capability_pairs in profiles:
        if any(token in lowered for token in tokens):
            return agent_key, roles, [
                {"id": capability_id, "name": capability_name}
                for capability_id, capability_name in capability_pairs
            ]
    key = re.sub(r"agent$", "", name, flags=re.I).casefold() or "general"
    return key, ["general_specialist"], [{"id": "general_execution", "name": "通用任务执行"}]


def _stable_actor_id(prefix: str, name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.casefold()).strip("-")
    if not slug:
        slug = hashlib.sha1(name.encode("utf-8")).hexdigest()[:12]
    return f"{prefix}-{slug[:48]}"


def _normalize_source(source: str | None) -> str:
    normalized = str(source or "regular").strip().lower()
    if normalized not in SCENARIO_SOURCES:
        raise KeyError(normalized)
    return normalized


def _scenario_paths(source: str) -> list[Path]:
    if source == "regular":
        return sorted(PRESET_DIR.glob("*.json"))
    core = [
        path
        for level in ("easy", "medium", "hard", "extreme")
        for path in (GOLDEN_TEST_DIR / level).glob("*.json")
    ]
    adjunct = [
        path
        for suite in GOLDEN_ADJUNCT_DIRS
        for level in ("easy", "medium", "hard", "extreme")
        for path in (GOLDEN_TEST_DIR / suite / level).glob("*.json")
    ]
    return sorted([*core, *adjunct])


def _scenario_summary(path: Path, source: str) -> dict[str, Any]:
    preset = _read_preset(path)
    summary = {
        "id": preset.get("id") or path.stem,
        "title": preset.get("title") or path.stem,
        "description": preset.get("description") or "",
        "tags": preset.get("tags") or [],
        "message_count": len(preset.get("messages") or []),
        "source": source,
    }
    if source == "golden":
        summary["difficulty"] = preset.get("difficulty") or path.parent.name
        summary["track_count"] = len(preset.get("tracks") or [])
        summary["dataset_split"] = preset.get("dataset_split") or "regression"
        summary["scenario_style"] = resolve_scenario_style(preset)
        summary["realism_dimensions"] = preset.get("realism_dimensions") or []
        summary["benchmark_scope"] = preset.get("benchmark_scope") or "core"
        summary["default_in_full_suite"] = bool(
            preset.get("default_in_full_suite", True)
        )
    return summary


def _golden_evaluation_payload(case: dict[str, Any]) -> dict[str, Any]:
    tracks = case.get("tracks") or []
    contract_overrides = load_evaluation_contract(str(case.get("id") or ""))
    return {
        "case_id": case.get("id"),
        "difficulty": case.get("difficulty"),
        "tracks": [
            {
                "track_key": track.get("track_key"),
                "canonical_title": track.get("canonical_title"),
                "expected_final_state": track.get("expected_final_state"),
                "final_task": track.get("final_task") or {},
            }
            for track in tracks
        ],
        "message_expectations": case.get("message_expectations") or [],
        "checkpoints": case.get("checkpoints") or [],
        "final_expectation": case.get("final_expectation") or {},
        "ideal_gm_response": case.get("ideal_gm_response") or {},
        "score_weights": case.get("score_weights") or {},
        "evaluation_contract": build_evaluation_contract(case, contract_overrides),
    }


def load_evaluation_contract(case_id: str) -> dict[str, Any]:
    if not EVALUATION_CONTRACTS_PATH.exists():
        return {}
    contracts = _read_preset(EVALUATION_CONTRACTS_PATH)
    case_contract = (contracts.get("cases") or {}).get(case_id) or {}
    return {
        "weights": contracts.get("weights") or {},
        "hard_invariants": [
            *(contracts.get("hard_invariants") or []),
            *(case_contract.get("hard_invariants") or []),
        ],
        "opportunity_windows": case_contract.get("opportunity_windows") or [],
        "allowed_action_windows": case_contract.get("allowed_action_windows") or [],
        "silence_windows": case_contract.get("silence_windows") or [],
        "forbidden_action_windows": case_contract.get("forbidden_action_windows") or [],
        # An explicitly empty opportunity list is different from an omitted
        # list: some cases intentionally exercise human-owned work and must
        # not inherit action opportunities from diagnostic checkpoints.
        "derive_checkpoint_opportunities": case_contract.get(
            "derive_checkpoint_opportunities",
            True,
        ),
        "satisfied_without_outward_windows": case_contract.get(
            "satisfied_without_outward_windows"
        ) or [],
        "intervention_policy": {
            **(contracts.get("intervention_policy") or {}),
            **(case_contract.get("intervention_policy") or {}),
        },
    }
