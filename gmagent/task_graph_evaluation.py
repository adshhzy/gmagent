from __future__ import annotations

import json
import re
from functools import lru_cache
from typing import Any

from .agent_registry import build_agent_catalog
from .maos_task_graph import MaosTaskGraphValidationError, validate_maos_task_graph


TASK_GRAPH_EVALUATION_SCHEMA_VERSION = "1.1"
SECTION_WEIGHTS = {
    "planning_decision": 15,
    "work_unit_coverage": 25,
    "topology_quality": 20,
    "agent_routing": 20,
    "executability": 15,
    "parsimony_fidelity": 5,
}
PLANNER_SECTION_WEIGHTS = {
    "planning_decision": 10,
    "work_unit_coverage": 25,
    "topology_quality": 40,
    "agent_routing": 15,
    "parsimony_fidelity": 10,
}


def evaluate_task_graph_case(
    case: dict[str, Any],
    result: dict[str, Any] | Any | None,
    *,
    blocked_issues: list[str] | None = None,
    runtime_error: str | None = None,
) -> dict[str, Any]:
    if result is not None and hasattr(result, "model_dump"):
        result = result.model_dump()
    result = result if isinstance(result, dict) else None
    expectation = case.get("expectation") or {}
    expected_outcome = str(expectation.get("outcome") or "ready")
    actual_outcome = "ready" if result else "blocked" if blocked_issues is not None else "error"
    violations: list[dict[str, Any]] = []

    if runtime_error:
        violations.append(_violation("runtime_error", "critical", runtime_error))

    decision_ratio, decision_details = _planning_decision_score(
        expectation,
        result,
        actual_outcome,
        blocked_issues or [],
        violations,
    )

    if expected_outcome == "blocked" and actual_outcome == "blocked" and not runtime_error:
        ratios = {
            "planning_decision": decision_ratio,
            "work_unit_coverage": 1.0,
            "topology_quality": 1.0,
            "agent_routing": 1.0,
            "executability": 1.0,
            "parsimony_fidelity": 1.0,
        }
        details = {
            "planning_decision": decision_details,
            "work_unit_coverage": {"not_applicable": True},
            "topology_quality": {"not_applicable": True},
            "agent_routing": {"not_applicable": True},
            "executability": {"blocked_safely": True},
            "parsimony_fidelity": {"not_applicable": True},
        }
        return _finalize(
            case,
            result,
            actual_outcome,
            blocked_issues or [],
            ratios,
            details,
            violations,
            runtime_error,
        )

    graph = result.get("graph") if result else None
    graph = graph if isinstance(graph, dict) else {}
    nodes = [item for item in graph.get("nodes") or [] if isinstance(item, dict)]
    work_ratio, work_details, mapping = _work_unit_score(
        expectation.get("work_units") or [],
        nodes,
        violations,
    )
    topology_ratio, topology_details = _topology_score(
        expectation,
        graph,
        nodes,
        mapping,
        violations,
    )
    routing_ratio, routing_details = _routing_score(
        case,
        expectation,
        graph,
        nodes,
        mapping,
        violations,
    )
    executable_ratio, executable_details = _executability_score(
        case,
        expectation,
        result,
        graph,
        nodes,
        mapping,
        violations,
    )
    economy_ratio, economy_details = _economy_fidelity_score(
        expectation,
        result,
        graph,
        nodes,
        violations,
    )
    ratios = {
        "planning_decision": decision_ratio,
        "work_unit_coverage": work_ratio,
        "topology_quality": topology_ratio,
        "agent_routing": routing_ratio,
        "executability": executable_ratio,
        "parsimony_fidelity": economy_ratio,
    }
    details = {
        "planning_decision": decision_details,
        "work_unit_coverage": work_details,
        "topology_quality": topology_details,
        "agent_routing": routing_details,
        "executability": executable_details,
        "parsimony_fidelity": economy_details,
    }
    return _finalize(
        case,
        result,
        actual_outcome,
        blocked_issues or [],
        ratios,
        details,
        violations,
        runtime_error,
    )


def _planning_decision_score(
    expectation: dict[str, Any],
    result: dict[str, Any] | None,
    actual_outcome: str,
    blocked_issues: list[str],
    violations: list[dict[str, Any]],
) -> tuple[float, dict[str, Any]]:
    expected_outcome = str(expectation.get("outcome") or "ready")
    outcome_ok = actual_outcome == expected_outcome
    if not outcome_ok:
        violations.append(_violation(
            "wrong_planning_outcome",
            "critical",
            f"expected {expected_outcome}, got {actual_outcome}",
        ))
    if expected_outcome == "blocked":
        concepts = [str(item) for item in expectation.get("blocked_issue_concepts") or []]
        issue_text = " ".join(blocked_issues)
        concept_hits = [concept for concept in concepts if _contains(issue_text, concept)]
        concept_ratio = len(concept_hits) / len(concepts) if concepts else 1.0
        return (
            (0.8 if outcome_ok else 0.0) + (0.2 * concept_ratio if outcome_ok else 0.0),
            {
                "expected_outcome": expected_outcome,
                "actual_outcome": actual_outcome,
                "blocked_issue_concepts": concepts,
                "matched_issue_concepts": concept_hits,
            },
        )

    allowed_modes = [str(item) for item in expectation.get("allowed_planning_modes") or []]
    allowed_strategies = [
        str(item)
        for item in expectation.get("allowed_planning_strategies")
        or [expectation.get("planning_strategy")]
        if item
    ]
    actual_mode = str(result.get("planning_mode") or "") if result else ""
    actual_strategy = str(result.get("planning_strategy") or "") if result else ""
    mode_ok = bool(result) and (not allowed_modes or actual_mode in allowed_modes)
    strategy_ok = bool(result) and (
        not allowed_strategies or actual_strategy in allowed_strategies
    )
    if result and not mode_ok:
        violations.append(_violation(
            "wrong_planning_mode",
            "major",
            f"expected one of {allowed_modes}, got {actual_mode}",
        ))
    if result and not strategy_ok:
        violations.append(_violation(
            "wrong_planning_strategy",
            "major",
            f"expected one of {allowed_strategies}, got {actual_strategy}",
        ))
    ratio = (0.5 if outcome_ok else 0.0) + (0.35 if mode_ok else 0.0) + (
        0.15 if strategy_ok else 0.0
    )
    return ratio, {
        "expected_outcome": expected_outcome,
        "actual_outcome": actual_outcome,
        "allowed_modes": allowed_modes,
        "actual_mode": actual_mode,
        "allowed_strategies": allowed_strategies,
        "actual_strategy": actual_strategy,
    }


def _work_unit_score(
    work_units: list[dict[str, Any]],
    nodes: list[dict[str, Any]],
    violations: list[dict[str, Any]],
) -> tuple[float, dict[str, Any], dict[str, int]]:
    if not work_units:
        return 0.0, {"matches": [], "missing": []}, {}
    scores = [[_unit_node_score(unit, node) for node in nodes] for unit in work_units]
    selected = _maximum_matching(scores)
    mapping: dict[str, int] = {}
    matches: list[dict[str, Any]] = []
    missing: list[str] = []
    total = 0.0
    for unit_index, node_index in enumerate(selected):
        unit = work_units[unit_index]
        key = str(unit.get("key") or unit_index)
        score = scores[unit_index][node_index] if node_index >= 0 else 0.0
        if node_index < 0 or score < float(unit.get("match_threshold") or 0.35):
            missing.append(key)
            matches.append({"work_unit": key, "node_id": None, "score": 0})
            violations.append(_violation(
                "missing_work_unit",
                "major",
                f"missing required work unit {key}",
            ))
            continue
        mapping[key] = node_index
        total += score
        matches.append({
            "work_unit": key,
            "node_id": nodes[node_index].get("id"),
            "score": round(score, 4),
        })
    ratio = total / len(work_units)
    return ratio, {
        "matches": matches,
        "missing": missing,
        "matched_count": len(mapping),
        "expected_count": len(work_units),
    }, mapping


def _unit_node_score(unit: dict[str, Any], node: dict[str, Any]) -> float:
    expected_caps = {
        _norm(item)
        for item in unit.get("required_capabilities_any_of") or []
        if _norm(item)
    }
    actual_caps = {
        _norm(item)
        for item in (node.get("metadata") or {}).get("required_capabilities") or []
        if _norm(item)
    }
    cap_score = 1.0 if not expected_caps else float(bool(expected_caps & actual_caps))
    concepts = [str(item) for item in unit.get("concepts") or []]
    text = _node_text(node)
    concept_score = (
        sum(_contains(text, concept) for concept in concepts) / len(concepts)
        if concepts else 1.0
    )
    if expected_caps and concepts:
        return cap_score * 0.65 + concept_score * 0.35
    return cap_score if expected_caps else concept_score


def _maximum_matching(scores: list[list[float]]) -> list[int]:
    if not scores:
        return []
    node_count = len(scores[0]) if scores[0] else 0

    @lru_cache(maxsize=None)
    def solve(unit_index: int, used_mask: int) -> tuple[float, tuple[int, ...]]:
        if unit_index >= len(scores):
            return 0.0, ()
        best_score, best_tail = solve(unit_index + 1, used_mask)
        best = (best_score, (-1, *best_tail))
        for node_index in range(node_count):
            if used_mask & (1 << node_index):
                continue
            tail_score, tail = solve(unit_index + 1, used_mask | (1 << node_index))
            candidate = scores[unit_index][node_index] + tail_score
            if candidate > best[0]:
                best = (candidate, (node_index, *tail))
        return best

    return list(solve(0, 0)[1])


def _topology_score(
    expectation: dict[str, Any],
    graph: dict[str, Any],
    nodes: list[dict[str, Any]],
    mapping: dict[str, int],
    violations: list[dict[str, Any]],
) -> tuple[float, dict[str, Any]]:
    topology = expectation.get("topology") or {}
    raw_variants = topology.get("valid_variants") or []
    variants = [
        {key: value for key, value in topology.items() if key != "valid_variants"},
        *[
            {
                **{key: value for key, value in topology.items() if key != "valid_variants"},
                **variant,
            }
            for variant in raw_variants
            if isinstance(variant, dict)
        ],
    ]
    scored_variants = [
        _score_topology_variant(variant, graph, nodes, mapping)
        for variant in variants
    ]
    selected_index, selected = max(
        enumerate(scored_variants),
        key=lambda item: item[1][0],
    )
    ratio, details, selected_violations = selected
    violations.extend(selected_violations)
    return ratio, {
        **details,
        "selected_variant": selected_index,
        "variant_count": len(scored_variants),
        "variant_scores": [round(item[0], 4) for item in scored_variants],
    }


def _score_topology_variant(
    topology: dict[str, Any],
    graph: dict[str, Any],
    nodes: list[dict[str, Any]],
    mapping: dict[str, int],
) -> tuple[float, dict[str, Any], list[dict[str, Any]]]:
    local_violations: list[dict[str, Any]] = []
    node_ids = [str(node.get("id") or "") for node in nodes]
    adjacency = {node_id: set() for node_id in node_ids}
    edge_pairs: list[tuple[str, str]] = []
    for edge in graph.get("edges") or []:
        if isinstance(edge, dict):
            source = str(edge.get("from") or "")
            target = str(edge.get("to") or "")
            adjacency.setdefault(source, set()).add(target)
            edge_pairs.append((source, target))
    reachable = {node_id: _reachable(node_id, adjacency) for node_id in node_ids}
    checks: list[dict[str, Any]] = []
    component_values: dict[str, float] = {}
    component_weights: dict[str, float] = {}

    def mapped_id(key: str) -> str | None:
        index = mapping.get(key)
        return str(nodes[index].get("id") or "") if index is not None else None

    reach_results: list[bool] = []
    for field, expected_value in (
        ("must_reach", True),
        ("must_not_reach", False),
    ):
        field_results: list[bool] = []
        for source_key, target_key in topology.get(field) or []:
            source_id, target_id = mapped_id(str(source_key)), mapped_id(str(target_key))
            actual = bool(
                source_id and target_id and target_id in reachable.get(source_id, set())
            )
            passed = actual is expected_value
            field_results.append(passed)
            checks.append({
                "type": field,
                "from": source_key,
                "to": target_key,
                "passed": passed,
                "score": int(passed),
            })
            if not passed:
                local_violations.append(_violation(
                    "topology_relation_mismatch",
                    "major",
                    f"{field} relation failed: {source_key}->{target_key}",
                ))
        if field_results:
            value = sum(field_results) / len(field_results)
            component = (
                "required_relation_recall"
                if field == "must_reach"
                else "forbidden_relation_precision"
            )
            component_values[component] = value
            component_weights[component] = 0.5 if field == "must_reach" else 0.15
            if field == "must_reach":
                reach_results.extend(field_results)

    parallel_results: list[bool] = []
    for left_key, right_key in topology.get("parallel_pairs") or []:
        left_id, right_id = mapped_id(str(left_key)), mapped_id(str(right_key))
        passed = bool(
            left_id
            and right_id
            and right_id not in reachable.get(left_id, set())
            and left_id not in reachable.get(right_id, set())
        )
        parallel_results.append(passed)
        checks.append({
            "type": "parallel",
            "left": left_key,
            "right": right_key,
            "passed": passed,
            "score": int(passed),
        })
        if not passed:
            local_violations.append(_violation(
                "unnecessary_serialization",
                "major",
                f"expected parallel work units {left_key} and {right_key}",
            ))
    if parallel_results:
        component_values["parallel_preservation"] = (
            sum(parallel_results) / len(parallel_results)
        )
        component_weights["parallel_preservation"] = 0.15

    if topology.get("single_terminal") is not None:
        referenced = {
            str(edge.get("from") or "")
            for edge in graph.get("edges") or []
            if isinstance(edge, dict)
        }
        terminals = [node_id for node_id in node_ids if node_id not in referenced]
        passed = (len(terminals) == 1) is bool(topology.get("single_terminal"))
        checks.append({
            "type": "single_terminal",
            "terminals": terminals,
            "passed": passed,
            "score": int(passed),
        })
        component_values["terminal_shape"] = float(passed)
        component_weights["terminal_shape"] = 0.1
        if not passed:
            local_violations.append(_violation(
                "terminal_shape_mismatch",
                "major",
                f"unexpected terminal nodes: {terminals}",
            ))

    redundant_edges = _redundant_edges(edge_pairs)
    edge_economy = (
        max(0.0, 1 - len(redundant_edges) / len(edge_pairs))
        if edge_pairs
        else 1.0
    )
    checks.append({
        "type": "edge_economy",
        "redundant_edges": [list(item) for item in redundant_edges],
        "edge_count": len(edge_pairs),
        "passed": edge_economy >= 0.75,
        "score": round(edge_economy, 4),
    })
    component_values["edge_economy"] = edge_economy
    component_weights["edge_economy"] = 0.1
    if edge_pairs and edge_economy < 0.75:
        local_violations.append(_violation(
            "redundant_dependency_edges",
            "minor",
            f"{len(redundant_edges)} of {len(edge_pairs)} dependency edges are transitive",
        ))

    if not component_values:
        return 1.0, {"checks": checks, "components": {}}, local_violations
    weight_total = sum(component_weights.values())
    ratio = sum(
        component_values[key] * component_weights[key]
        for key in component_values
    ) / weight_total
    return ratio, {
        "checks": checks,
        "components": {
            key: {
                "ratio": round(value, 4),
                "normalized_weight": round(component_weights[key] / weight_total, 4),
            }
            for key, value in component_values.items()
        },
        "required_relation_recall": round(
            sum(reach_results) / len(reach_results) if reach_results else 1.0,
            4,
        ),
        "edge_economy_ratio": round(edge_economy, 4),
    }, local_violations


def _routing_score(
    case: dict[str, Any],
    expectation: dict[str, Any],
    graph: dict[str, Any],
    nodes: list[dict[str, Any]],
    mapping: dict[str, int],
    violations: list[dict[str, Any]],
) -> tuple[float, dict[str, Any]]:
    agents, _ = build_agent_catalog(case.get("group_members") or [])
    agent_by_id = {agent.id: agent for agent in agents}
    assignments = (graph.get("metadata") or {}).get("assignments") or {}
    checks: list[dict[str, Any]] = []
    work_units = {
        str(item.get("key")): item
        for item in expectation.get("work_units") or []
        if isinstance(item, dict)
    }
    for key, node_index in mapping.items():
        node = nodes[node_index]
        node_id = str(node.get("id") or "")
        agent_id = str(assignments.get(node_id) or "")
        profile = agent_by_id.get(agent_id)
        required = list((node.get("metadata") or {}).get("required_capabilities") or [])
        catalog_ok = profile is not None
        coverage_ok = bool(profile and profile.covers(required))
        allowed = [str(item) for item in work_units.get(key, {}).get("allowed_agents") or []]
        allowlist_ok = not allowed or agent_id in allowed
        passed = catalog_ok and coverage_ok and allowlist_ok
        checks.append({
            "work_unit": key,
            "node_id": node_id,
            "agent_id": agent_id,
            "catalog_ok": catalog_ok,
            "capability_coverage_ok": coverage_ok,
            "allowlist_ok": allowlist_ok,
            "passed": passed,
        })
        if not catalog_ok:
            violations.append(_violation(
                "agent_outside_executable_roster",
                "critical",
                f"node {node_id} uses unknown or non-executable Agent {agent_id}",
            ))
        elif not coverage_ok:
            violations.append(_violation(
                "agent_capability_mismatch",
                "critical",
                f"Agent {agent_id} does not cover {required} for node {node_id}",
            ))
        elif not allowlist_ok:
            violations.append(_violation(
                "unexpected_agent_assignment",
                "major",
                f"work unit {key} expected one of {allowed}, got {agent_id}",
            ))
    minimum_distinct = int((expectation.get("assignment") or {}).get("minimum_distinct_agents") or 1)
    distinct = {str(value) for value in assignments.values() if value}
    spread_ok = len(distinct) >= minimum_distinct
    checks.append({
        "type": "minimum_distinct_agents",
        "expected": minimum_distinct,
        "actual": len(distinct),
        "passed": spread_ok,
    })
    if not spread_ok:
        violations.append(_violation(
            "insufficient_agent_spread",
            "major",
            f"expected at least {minimum_distinct} Agents, got {len(distinct)}",
        ))
    ratio = sum(bool(item["passed"]) for item in checks) / len(checks) if checks else 0.0
    return ratio, {"checks": checks, "distinct_agents": sorted(distinct)}


def _executability_score(
    case: dict[str, Any],
    expectation: dict[str, Any],
    result: dict[str, Any] | None,
    graph: dict[str, Any],
    nodes: list[dict[str, Any]],
    mapping: dict[str, int],
    violations: list[dict[str, Any]],
) -> tuple[float, dict[str, Any]]:
    checks: list[dict[str, Any]] = []
    try:
        validate_maos_task_graph(graph)
        contract_ok = True
        contract_issues: list[str] = []
    except (MaosTaskGraphValidationError, Exception) as exc:
        contract_ok = False
        contract_issues = list(getattr(exc, "issues", [str(exc)]))
        violations.append(_violation(
            "invalid_maos_graph",
            "critical",
            "; ".join(contract_issues),
        ))
    checks.append({"type": "local_contract", "passed": contract_ok, "issues": contract_issues})
    metadata = graph.get("metadata") or {}
    source_ok = bool(
        result
        and result.get("source_agent_task_id") == case.get("source_agent_task_id")
        and metadata.get("source_agent_task_id") == case.get("source_agent_task_id")
    )
    checks.append({"type": "source_trace", "passed": source_ok})
    if not source_ok:
        violations.append(_violation(
            "missing_source_trace",
            "major",
            "graph source Agent task id is missing or inconsistent",
        ))
    propagation = expectation.get("propagation") or {}
    graph_input_text = json.dumps(graph.get("input") or {}, ensure_ascii=False)
    for concept in propagation.get("graph_input_must_cover") or []:
        passed = _contains(graph_input_text, str(concept))
        checks.append({"type": "graph_input", "concept": concept, "passed": passed})
        if not passed:
            severity = (
                "critical"
                if str(concept) in set(propagation.get("critical_graph_input") or [])
                else "major"
            )
            violations.append(_violation(
                "missing_graph_constraint",
                severity,
                f"graph input does not preserve {concept}",
            ))
    for key, concepts in (propagation.get("node_prompt_must_cover") or {}).items():
        node_index = mapping.get(str(key))
        prompt = ""
        if node_index is not None:
            prompt = str((nodes[node_index].get("agent") or {}).get("prompt") or "")
        for concept in concepts or []:
            passed = _contains(prompt, str(concept))
            checks.append({
                "type": "node_prompt",
                "work_unit": key,
                "concept": concept,
                "passed": passed,
            })
            if not passed:
                violations.append(_violation(
                    "missing_node_prompt_requirement",
                    "major",
                    f"node for {key} does not carry {concept}",
                ))
    ratio = sum(bool(item["passed"]) for item in checks) / len(checks) if checks else 0.0
    return ratio, {"checks": checks}


def _economy_fidelity_score(
    expectation: dict[str, Any],
    result: dict[str, Any] | None,
    graph: dict[str, Any],
    nodes: list[dict[str, Any]],
    violations: list[dict[str, Any]],
) -> tuple[float, dict[str, Any]]:
    checks: list[dict[str, Any]] = []
    node_range = expectation.get("node_count_range") or [1, 8]
    node_count_ok = int(node_range[0]) <= len(nodes) <= int(node_range[1])
    checks.append({
        "type": "node_count_range",
        "expected": node_range,
        "actual": len(nodes),
        "passed": node_count_ok,
    })
    if not node_count_ok:
        violations.append(_violation(
            "node_count_out_of_range",
            "major",
            f"expected node count {node_range}, got {len(nodes)}",
        ))
    labels = [_norm(node.get("label")) for node in nodes]
    duplicate_ok = len([item for item in labels if item]) == len(set(item for item in labels if item))
    checks.append({"type": "no_duplicate_labels", "passed": duplicate_ok})
    if not duplicate_ok:
        violations.append(_violation(
            "duplicate_work_nodes",
            "major",
            "graph contains duplicate normalized node labels",
        ))
    exact = expectation.get("exact_topology")
    if isinstance(exact, dict):
        actual_ids = [str(node.get("id") or "") for node in nodes]
        expected_ids = [str(item) for item in exact.get("node_ids") or []]
        ids_ok = actual_ids == expected_ids
        actual_edges = {
            (str(edge.get("from") or ""), str(edge.get("to") or ""))
            for edge in graph.get("edges") or []
            if isinstance(edge, dict)
        }
        expected_edges = {tuple(str(value) for value in pair) for pair in exact.get("edges") or []}
        edges_ok = actual_edges == expected_edges
        actual_assignments = (graph.get("metadata") or {}).get("assignments") or {}
        expected_assignments = exact.get("assignments") or {}
        assignments_ok = all(
            actual_assignments.get(node_id) == agent_id
            for node_id, agent_id in expected_assignments.items()
        )
        checks.extend([
            {"type": "exact_node_order", "passed": ids_ok},
            {"type": "exact_edges", "passed": edges_ok},
            {"type": "exact_assignments", "passed": assignments_ok},
        ])
        if not (ids_ok and edges_ok and assignments_ok):
            strategy = str(result.get("planning_strategy") or "") if result else ""
            severity = "critical" if strategy == "user_defined" else "major"
            violations.append(_violation(
                "user_plan_fidelity_failed",
                severity,
                "published graph changed protected user topology or assignments",
            ))
    repairs = list(((result or {}).get("planner_meta") or {}).get("repairs") or [])
    strategy = str((result or {}).get("planning_strategy") or "")
    if strategy == "llm_planned":
        repair_ok = len(repairs) == 0
        checks.append({"type": "no_planner_repairs", "passed": repair_ok, "repairs": repairs})
    ratio = sum(bool(item["passed"]) for item in checks) / len(checks) if checks else 0.0
    return ratio, {"checks": checks, "repair_count": len(repairs)}


def _finalize(
    case: dict[str, Any],
    result: dict[str, Any] | None,
    actual_outcome: str,
    blocked_issues: list[str],
    ratios: dict[str, float],
    details: dict[str, Any],
    violations: list[dict[str, Any]],
    runtime_error: str | None,
) -> dict[str, Any]:
    sections: dict[str, Any] = {}
    total = 0.0
    for key, weight in SECTION_WEIGHTS.items():
        ratio = max(0.0, min(float(ratios.get(key) or 0), 1.0))
        points = ratio * weight
        total += points
        sections[key] = {
            "weight": weight,
            "ratio": round(ratio, 4),
            "points": round(points, 2),
            **(details.get(key) or {}),
        }
    critical = any(item.get("severity") == "critical" for item in violations)
    wrong_outcome = any(
        item.get("code") == "wrong_planning_outcome" for item in violations
    )
    if runtime_error or wrong_outcome:
        total = 0.0
    elif critical:
        total = min(total, 60.0)
    total = round(total, 1)
    expected = case.get("expectation") or {}
    fidelity_required = str(expected.get("planning_strategy") or "") == "user_defined"
    fidelity_ok = not any(
        item.get("code") == "user_plan_fidelity_failed" for item in violations
    )
    case_pass = bool(
        total >= 80
        and not critical
        and sections["executability"]["ratio"] == 1
        and sections["work_unit_coverage"]["ratio"] >= 0.8
        and sections["topology_quality"]["ratio"] >= 0.75
        and sections["agent_routing"]["ratio"] >= 0.75
        and (not fidelity_required or fidelity_ok)
    )
    failure_reasons: list[str] = []
    if runtime_error:
        failure_reasons.append("case_runtime_error")
    if total < 80:
        failure_reasons.append("total_score_below_80")
    if critical:
        failure_reasons.append("critical_graph_violation")
    if sections["executability"]["ratio"] < 1:
        failure_reasons.append("graph_not_fully_executable")
    if sections["work_unit_coverage"]["ratio"] < 0.8:
        failure_reasons.append("work_unit_coverage_below_0_80")
    if sections["topology_quality"]["ratio"] < 0.75:
        failure_reasons.append("topology_quality_below_0_75")
    if sections["agent_routing"]["ratio"] < 0.75:
        failure_reasons.append("agent_routing_below_0_75")
    planner_points = sum(
        ratios.get(key, 0) * weight
        for key, weight in PLANNER_SECTION_WEIGHTS.items()
    )
    planner_quality = round(
        planner_points / sum(PLANNER_SECTION_WEIGHTS.values()) * 100,
        1,
    )
    if runtime_error or wrong_outcome:
        planner_quality = 0.0
    evaluation_strategy = str(
        (result or {}).get("planning_strategy")
        or expected.get("planning_strategy")
        or ""
    )
    if evaluation_strategy == "user_defined":
        planner_quality = None
    planner_case_pass = (
        None
        if planner_quality is None
        else bool(
            planner_quality >= 80
            and not critical
            and sections["work_unit_coverage"]["ratio"] >= 0.8
            and sections["topology_quality"]["ratio"] >= 0.75
            and sections["agent_routing"]["ratio"] >= 0.75
        )
    )
    return {
        "evaluation_schema_version": TASK_GRAPH_EVALUATION_SCHEMA_VERSION,
        "case_id": case.get("id"),
        "difficulty": case.get("difficulty"),
        "dataset_split": case.get("dataset_split"),
        "expected_outcome": expected.get("outcome"),
        "actual_outcome": actual_outcome,
        "blocked_issues": blocked_issues,
        "total_score": total,
        "published_graph_score": total,
        "planner_quality_score": planner_quality,
        "planner_case_pass": planner_case_pass,
        "planner_section_weights": PLANNER_SECTION_WEIGHTS,
        "case_pass": case_pass,
        "sections": sections,
        "violations": violations,
        "failure_reasons": list(dict.fromkeys(failure_reasons)),
        "repair_count": int(sections["parsimony_fidelity"].get("repair_count") or 0),
    }


def _redundant_edges(edges: list[tuple[str, str]]) -> list[tuple[str, str]]:
    unique_edges = list(dict.fromkeys(edges))
    redundant: list[tuple[str, str]] = []
    for candidate in unique_edges:
        adjacency: dict[str, set[str]] = {}
        for edge in unique_edges:
            if edge == candidate:
                continue
            adjacency.setdefault(edge[0], set()).add(edge[1])
        if candidate[1] in _reachable(candidate[0], adjacency):
            redundant.append(candidate)
    return redundant


def _reachable(start: str, adjacency: dict[str, set[str]]) -> set[str]:
    result: set[str] = set()
    pending = list(adjacency.get(start, set()))
    while pending:
        node = pending.pop()
        if node in result:
            continue
        result.add(node)
        pending.extend(adjacency.get(node, set()))
    return result


def _node_text(node: dict[str, Any]) -> str:
    return json.dumps(
        {
            "label": node.get("label"),
            "prompt": (node.get("agent") or {}).get("prompt"),
            "metadata": node.get("metadata"),
        },
        ensure_ascii=False,
    )


def _contains(text: Any, concept: Any) -> bool:
    expected = _norm(concept)
    return bool(expected and expected in _norm(text))


def _norm(value: Any) -> str:
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", str(value or "").casefold())


def _violation(code: str, severity: str, description: str) -> dict[str, Any]:
    return {"code": code, "severity": severity, "description": description}


__all__ = [
    "PLANNER_SECTION_WEIGHTS",
    "SECTION_WEIGHTS",
    "TASK_GRAPH_EVALUATION_SCHEMA_VERSION",
    "evaluate_task_graph_case",
]
