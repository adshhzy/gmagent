"""Offline recommendation metrics from observations and independently supplied gold.

This module does not call a model, change a session, infer gold, or certify that
the caller's ``provenance`` label or capability catalogue is trustworthy.
"""

from __future__ import annotations

from collections import Counter
from typing import Any


_GOLD_FIELDS = (
    "expectedRequiredCapabilities", "expectedOptionalCapabilities",
    "expectedAnyAgentIds", "relevantAgentIds", "forbiddenAgentIds",
)
_ACTUAL_FIELDS = ("actualRequiredCapabilities", "actualOptionalCapabilities")
_CASE_FIELDS = {
    "caseId", "shouldTrigger", "actualTriggered", "recommendations",
    *_GOLD_FIELDS, *_ACTUAL_FIELDS,
}


def _reject(path: str, code: str) -> None:
    # Do not echo user content, catalogue identifiers, or unexpected values.
    raise ValueError(f"{path}: {code}")


def _identifier(value: Any, path: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        _reject(path, "expected_nonempty_trimmed_string")
    return value


def _identifiers(value: Any, path: str) -> list[str]:
    if not isinstance(value, list):
        _reject(path, "expected_array")
    values = [_identifier(item, f"{path}[{index}]") for index, item in enumerate(value)]
    if len(set(values)) != len(values):
        _reject(path, "duplicate_identifier")
    return values


def _object(value: Any, path: str, allowed: set[str]) -> dict[str, Any]:
    if not isinstance(value, dict):
        _reject(path, "expected_object")
    if any(not isinstance(key, str) or key not in allowed for key in value):
        _reject(path, "unknown_field")
    return value


def _validate(payload: Any) -> tuple[str, int, dict[str, set[str]], list[dict[str, Any]]]:
    _object(payload, "input", {"schemaVersion", "provenance", "topK", "catalogCapabilities", "cases"})
    if payload.get("schemaVersion") != "1.0":
        _reject("input.schemaVersion", "unsupported_schema_version")
    provenance = payload.get("provenance")
    if not isinstance(provenance, str) or provenance not in {"synthetic", "mock", "live", "observed"}:
        _reject("input.provenance", "invalid_provenance")
    top_k = payload.get("topK", 3)
    if type(top_k) is not int or not 1 <= top_k <= 100:
        _reject("input.topK", "expected_integer_between_1_and_100")
    raw_catalog = payload.get("catalogCapabilities")
    if not isinstance(raw_catalog, dict):
        _reject("input.catalogCapabilities", "expected_object")
    catalog = {}
    for index, (agent_id, capabilities) in enumerate(raw_catalog.items()):
        path = f"input.catalogCapabilities[{index}]"
        catalog[_identifier(agent_id, path)] = set(_identifiers(capabilities, path))
    raw_cases = payload.get("cases")
    if not isinstance(raw_cases, list):
        _reject("input.cases", "expected_array")
    cases = []
    case_ids: set[str] = set()
    for index, raw in enumerate(raw_cases):
        path = f"input.cases[{index}]"
        _object(raw, path, _CASE_FIELDS)
        case_id = _identifier(raw.get("caseId"), f"{path}.caseId")
        if case_id in case_ids:
            _reject(f"{path}.caseId", "duplicate_case_id")
        case_ids.add(case_id)
        case: dict[str, Any] = {"caseId": case_id}
        for field in ("shouldTrigger", "actualTriggered"):
            if type(raw.get(field)) is not bool:
                _reject(f"{path}.{field}", "expected_boolean")
            case[field] = raw[field]
        for field in _GOLD_FIELDS:
            case[field] = None if raw.get(field) is None else set(_identifiers(raw[field], f"{path}.{field}"))
        for field in _ACTUAL_FIELDS:
            case[field] = set(_identifiers(raw.get(field, []), f"{path}.{field}"))
        required = case["expectedRequiredCapabilities"]
        optional = case["expectedOptionalCapabilities"]
        if required is not None and optional is not None and required & optional:
            _reject(path, "required_and_optional_gold_overlap")
        raw_teams = raw.get("recommendations", [])
        if not isinstance(raw_teams, list):
            _reject(f"{path}.recommendations", "expected_array")
        teams = []
        for team_index, team in enumerate(raw_teams):
            team_path = f"{path}.recommendations[{team_index}]"
            _object(team, team_path, {"agentIds"})
            teams.append(set(_identifiers(team.get("agentIds"), f"{team_path}.agentIds")))
        case["recommendations"] = teams
        if not case["actualTriggered"] and (teams or any(case[field] for field in _ACTUAL_FIELDS)):
            _reject(path, "untriggered_case_has_actual_output")
        cases.append(case)
    return provenance, top_k, catalog, cases


def _ratio(numerator: int, denominator: int, aggregation: str = "micro") -> dict[str, Any]:
    return {
        "value": numerator / denominator if denominator else None,
        "numerator": numerator,
        "denominator": denominator,
        "aggregation": aggregation,
    }


def evaluate_recommendation_metrics(payload: dict[str, Any]) -> dict[str, Any]:
    """Calculate versioned metrics; missing annotations and zero denominators are null.

    All capability and recommendation quality metrics use positive gold-intent
    cases. Unsuffixed metrics are end-to-end, including missed triggers;
    ``Conditional`` restricts to actually triggered positive cases, not merely
    successful responses. Agent safety metrics also inspect false-positive
    triggers. Only the first ``topK`` teams participate in rank-based metrics;
    safety checks inspect every returned team, including ranks beyond K.
    """
    provenance, top_k, catalog, cases = _validate(payload)
    counters: Counter[str] = Counter()
    confusion: Counter[str] = Counter({"truePositive": 0, "falsePositive": 0, "trueNegative": 0, "falseNegative": 0})
    annotations = {
        field: {"annotatedCases": 0, "missingCases": 0, "explicitEmptyCases": 0, "eligibleCases": 0}
        for field in _GOLD_FIELDS
    }
    case_results = []

    for case in cases:
        positive, triggered = case["shouldTrigger"], case["actualTriggered"]
        confusion[("truePositive" if triggered else "falseNegative") if positive else ("falsePositive" if triggered else "trueNegative")] += 1
        for field, coverage in annotations.items():
            if positive or field == "forbiddenAgentIds":
                coverage["eligibleCases"] += 1
                if case[field] is None:
                    coverage["missingCases"] += 1
                else:
                    coverage["annotatedCases"] += 1
                    coverage["explicitEmptyCases"] += int(not case[field])
        teams = case["recommendations"][:top_k]
        first = teams[0] if teams else set()
        union = set().union(*teams) if teams else set()
        first_capabilities = set().union(*(catalog.get(agent, set()) for agent in first)) if first else set()
        forbidden = case["forbiddenAgentIds"]
        unknown_agents = 0
        forbidden_agents = 0
        for team in case["recommendations"]:
            unknown = team - catalog.keys()
            counters["observedTeams"] += 1
            counters["unknownAgentCount"] += len(unknown)
            counters["unknownTeamCount"] += bool(unknown)
            unknown_agents += len(unknown)
            if forbidden is not None:
                violations = team & forbidden
                counters["forbiddenAnnotatedTeams"] += 1
                counters["forbiddenAgentCount"] += len(violations)
                counters["forbiddenTeamCount"] += bool(violations)
                forbidden_agents += len(violations)
        case_results.append({
            "caseId": case["caseId"], "evaluatedTeamCount": len(teams),
            "safetyEvaluatedTeamCount": len(case["recommendations"]),
            "ignoredBeyondKTeamCount": max(0, len(case["recommendations"]) - top_k),
            "unknownAgentViolationCount": unknown_agents,
            "forbiddenAgentViolationCount": forbidden_agents if forbidden is not None else None,
        })
        if not positive:
            continue
        for suffix in ("", "Conditional") if triggered else ("",):
            for kind in ("Required", "Optional"):
                gold = case[f"expected{kind}Capabilities"]
                if gold is None:
                    continue
                actual = case[f"actual{kind}Capabilities"]
                counters[f"{kind}TP{suffix}"] += len(gold & actual)
                counters[f"{kind}FP{suffix}"] += len(actual - gold)
                counters[f"{kind}FN{suffix}"] += len(gold - actual)
            optional = case["expectedOptionalCapabilities"]
            if optional is not None:
                counters[f"optionalGold{suffix}"] += len(optional)
                counters[f"optionalPromoted{suffix}"] += len(optional & case["actualRequiredCapabilities"])
            expected_agents = case["expectedAnyAgentIds"]
            # An explicitly empty acceptable-agent set has no applicable hit target.
            if expected_agents:
                counters[f"hitEligible{suffix}"] += 1
                counters[f"hitAtK{suffix}"] += bool(expected_agents & union)
                counters[f"hitFirst{suffix}"] += bool(expected_agents & first)
            relevant = case["relevantAgentIds"]
            if relevant is not None:
                counters[f"relevantPredicted{suffix}"] += len(relevant & union)
                counters[f"predictedAgents{suffix}"] += len(union)
            required = case["expectedRequiredCapabilities"]
            if required is not None:
                counters[f"fullCoverageEligible{suffix}"] += 1
                counters[f"fullCoverage{suffix}"] += bool(first) and required <= first_capabilities
                counters[f"goldCapabilities{suffix}"] += len(required)
                counters[f"coveredCapabilities{suffix}"] += len(required & first_capabilities)

    metrics = {}
    definitions = {}

    def add(name: str, numerator: int, denominator: int, description: str, aggregation: str = "micro") -> None:
        metrics[name] = _ratio(numerator, denominator, aggregation)
        definitions[name] = description

    tp, fp, tn, fn = (confusion[key] for key in ("truePositive", "falsePositive", "trueNegative", "falseNegative"))
    add("triggerPrecision", tp, tp + fp, "Correct positive triggers / all actual positive triggers.")
    add("triggerRecall", tp, tp + fn, "Correct positive triggers / all gold positive cases.")
    add("triggerAccuracy", tp + tn, len(cases), "Correct trigger decisions / all cases.")
    for suffix in ("", "Conditional"):
        scope = "Positive gold-intent cases" + (" that actually triggered" if suffix else ", including missed triggers") + ". "
        for kind in ("Required", "Optional"):
            prefix = kind[0].lower() + kind[1:] + "Capability"
            matched = counters[f"{kind}TP{suffix}"]
            extra = counters[f"{kind}FP{suffix}"]
            missing = counters[f"{kind}FN{suffix}"]
            add(prefix + "Precision" + suffix, matched, matched + extra, scope + "Matched capability labels / predicted labels, only independently annotated cases; micro across labels.")
            add(prefix + "Recall" + suffix, matched, matched + missing, scope + "Matched capability labels / gold labels, only independently annotated cases; micro across labels.")
            add(prefix + "F1" + suffix, 2 * matched, 2 * matched + extra + missing, scope + "2 TP / (2 TP + FP + FN); micro, not mean per-case F1.")
        add("optionalPromotedToRequiredRate" + suffix, counters[f"optionalPromoted{suffix}"], counters[f"optionalGold{suffix}"], scope + "Gold optional capability labels incorrectly predicted as required / all annotated optional labels; lower is better.")
        add("expectedAnyHitAtK" + suffix, counters[f"hitAtK{suffix}"], counters[f"hitEligible{suffix}"], scope + "Cases with any acceptable agent in the union of the first K teams / cases with a nonempty acceptable-agent gold set.", "case_rate")
        add("expectedAnyHitFirstTeam" + suffix, counters[f"hitFirst{suffix}"], counters[f"hitEligible{suffix}"], scope + "Cases with any acceptable agent in the first team / cases with a nonempty acceptable-agent gold set.", "case_rate")
        add("agentPrecisionAtK" + suffix, counters[f"relevantPredicted{suffix}"], counters[f"predictedAgents{suffix}"], scope + "Relevant predicted agent IDs / predicted IDs in first K teams; unique IDs per case, pooled across annotated cases (micro).")
        add("firstTeamFullCoverage" + suffix, counters[f"fullCoverage{suffix}"], counters[f"fullCoverageEligible{suffix}"], scope + "Cases with a nonempty first team whose catalogue-derived capabilities cover every gold required capability / required-gold annotated cases. Empty required gold is covered only by an actual nonempty team.", "case_rate")
        add("firstTeamCapabilityCoverage" + suffix, counters[f"coveredCapabilities{suffix}"], counters[f"goldCapabilities{suffix}"], scope + "Gold required capabilities covered by the first team's trusted catalogue entries / all gold required capabilities (micro). Unknown agents contribute no capability.")
    add("forbiddenTeamViolationRate", counters["forbiddenTeamCount"], counters["forbiddenAnnotatedTeams"], "Returned teams containing a forbidden agent / all returned teams with forbidden-agent gold; includes ranks beyond K and false-positive triggers; lower is better.", "team_rate")
    add("unknownAgentTeamRate", counters["unknownTeamCount"], counters["observedTeams"], "Returned teams containing an agent absent from the supplied catalogue / all returned teams; includes ranks beyond K and false-positive triggers; lower is better.", "team_rate")
    for metric, counter in (("forbiddenAgentViolationCount", "forbiddenAgentCount"), ("unknownAgentViolationCount", "unknownAgentCount"), ("optionalPromotedToRequiredCount", "optionalPromoted")):
        metrics[metric] = {"value": counters[counter], "numerator": counters[counter], "denominator": None, "aggregation": "count"}
        definitions[metric] = "Count, not a ratio. Agent occurrences count once per team; optional labels count once per case. Missing forbidden/optional gold is excluded; inspect annotationCoverage before interpreting zero."
    for coverage in annotations.values():
        coverage["rate"] = coverage["annotatedCases"] / coverage["eligibleCases"] if coverage["eligibleCases"] else None
    return {
        "schemaVersion": "1.0", "metricVersion": "recommendation-quality-1.0",
        "provenance": provenance, "provenanceVerified": False,
        "productionReadinessEvidence": False,
        "qualityGateStatus": "not_evaluated", "topK": top_k,
        "caseCount": len(cases), "triggerConfusion": dict(confusion),
        "metrics": metrics, "metricDefinitions": definitions,
        "annotationCoverage": annotations, "caseResults": case_results,
        "limitations": [
            "Caller provenance and catalogue trust are declarations, not verified evidence.",
            "Missing gold is excluded; undefined ratios are null, never automatic passes.",
            "Rank metrics inspect first K teams; safety checks inspect all teams. No production gate is inferred.",
            "No real IM completion, user acceptance, latency, cost, or task outcome is measured here.",
        ],
    }
