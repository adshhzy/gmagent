"""Synthetic multi-turn participant evaluation, offline and isolated by default.

Replay runs the real participant router, interpreter, compiler, state machine and
SQLite repository. Only recommendations and group registration are stubs. Every
scenario gets a disposable database; ordinary-intent fallback is recorded, never
executed. Offline semantic outputs are fixtures, NOT language-accuracy evidence.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from contextvars import ContextVar
from dataclasses import replace
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.evaluate_participant_operations import (
    DEFAULT_MAX_OUTPUT_TOKENS, MUTATION_FIELDS, evaluate_cases, extract_usage, fixture_context, percentile,
    positive_float, positive_int, score_edit, validate_output_budget,
    failure_category, failure_metadata, provider_failure_kind, provider_observations, raw_output_observations,
)
from scripts.participant_gold_revision import load_gold_dataset
from scripts.participant_raw_proposal_metrics import diagnose_turn, summarize_raw_proposals

DEFAULT_CASES = ROOT / "group_formation_eval/conversations_core_v1.json"
SUPPORTED_CAPABILITIES = {"participant_draft", "continuation", "multi_draft", "people_resolution",
                          "agent_operations", "query", "mock_creation", "quoted_reply", "scope_isolation"}
_TURN = ContextVar("participant_conversation_evaluation_turn", default=None)
_COUNT_FIELDS = {"maxAgents", "targetAgents", "maxHumans", "targetHumans",
                 "maxTotalMembers", "targetTotalMembers", "agentCount", "humanCount", "proposalCounts"}
_OP_TO_STATE = {
    "addReferences": {"references", "participants", "unresolved"},
    "removeReferences": {"references", "participants", "unresolved"},
    "agentPolicy": {"agentPolicy", "selectedAgentIds", "selectedAgentRecommendationId",
                    "agentRecommendation", "agentRequest", "targetAgents", "participants"},
    "refreshAgents": {"agentRecommendation", "agentRequest", "selectedAgentIds",
                      "selectedAgentRecommendationId", "participants"},
    "selectedAgentProposal": {"selectedAgentIds", "selectedAgentRecommendationId", "participants"},
    "recommendationMode": {"agentRecommendation", "agentRequest", "selectedAgentIds",
                           "selectedAgentRecommendationId", "participants"},
    "confirmAfterEdit": {"status", "executionMode", "externalGroupId", "groupKey", "participants"},
    "maxAgents": {"targetAgents", "maxAgentsSource"}, "maxHumans": {"targetHumans"}, "maxTotalMembers": {"targetTotalMembers"},
}
_BUSINESS_FIELDS = {
    "displayName", "purpose", "references", "participants", "maxAgents", "maxAgentsSource", "maxHumans", "maxTotalMembers",
    "targetAgents", "targetHumans", "targetTotalMembers", "agentPolicy", "selectedAgentIds",
    "selectedAgentRecommendationId", "agentRecommendation", "agentRequest", "dialogueState",
    "executionMode", "externalGroupId", "groupKey",
}
_CLARIFICATION_METADATA_FIELDS = {
    "issues", "pendingQuestions", "revision", "parserMode", "routingTrace",
    "sourceMessageIds", "operationNotice",
}


def fingerprint(value):
    if not isinstance(value, bytes):
        value = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode()
    return hashlib.sha256(value).hexdigest()


def _cleared_state_fields(expected):
    """Only the gold-declared clear scope permits its representation effects."""
    mapping = {"max_agents": "maxAgents", "target_agents": "targetAgents",
               "max_humans": "maxHumans", "target_humans": "targetHumans",
               "max_total_members": "maxTotalMembers", "target_total_members": "targetTotalMembers"}
    declared = expected.get("fields", {}).get("clearLimits", [])
    if not isinstance(declared, list) or any(not isinstance(s, str) or s not in mapping for s in declared):
        return set()
    fields = {mapping[s] for s in declared}
    if "max_agents" in declared:
        fields.add("maxAgentsSource")  # explicit user cap removed; system ceiling remains.
    return fields


def load_scenarios(path=DEFAULT_CASES, *, limit=None, scenario_ids=None):
    payload = load_gold_dataset(path)
    if payload.get("schemaVersion") != "participant-conversations-eval/1":
        raise ValueError("unsupported conversation dataset version")
    if payload.get("split") != "development" or not str(payload.get("provenance", "")).startswith("synthetic_"):
        raise ValueError("only synthetic development datasets are supported")
    scenarios = payload.get("scenarios")
    if not isinstance(scenarios, list) or not scenarios:
        raise ValueError("scenarios must be a nonempty list")
    ids = [scenario.get("id") for scenario in scenarios]
    if any(not isinstance(item, str) or not item for item in ids) or len(set(ids)) != len(ids):
        raise ValueError("scenario ids must be nonempty and unique")
    for scenario in scenarios:
        if not isinstance(scenario.get("turns"), list) or not scenario["turns"]:
            raise ValueError("each scenario requires turns")
        for turn in scenario["turns"]:
            if not isinstance(turn.get("text"), str) or not turn["text"].strip():
                raise ValueError("every turn requires nonempty text")
            expected = turn.get("expected", {})
            if not (expected.get("action") or expected.get("actions")):
                raise ValueError("every turn requires expected.action or actions")
            if not isinstance(expected.get("mutationAllowed"), bool):
                raise ValueError("every turn requires boolean mutationAllowed")
            if turn.get("routeExpected") not in {None, "handled", "clarify", "fallback"}:
                raise ValueError("invalid routeExpected")
            if "registrationExpected" in turn:
                registration = turn["registrationExpected"]
                if (not isinstance(registration, dict) or not registration
                        or set(registration) - {*_REGISTRATION_COMPARE_FIELDS, "newCalls"}):
                    raise ValueError("registrationExpected requires known registration audit fields")
                for key, value in registration.items():
                    valid = (type(value) is int and value >= 0 if key in {"newCalls", "pendingRequirementCount"}
                             else isinstance(value, list) and all(isinstance(v, str) and v for v in value)
                             if key in {"humanIds", "agentIds"} else isinstance(value, str))
                    if not valid:
                        raise ValueError("invalid registrationExpected field: " + key)
            if "allowClarificationMetadata" in turn and type(turn["allowClarificationMetadata"]) is not bool:
                raise ValueError("allowClarificationMetadata must be boolean")
            if "allowPendingRequirementAppend" in turn and type(turn["allowPendingRequirementAppend"]) is not bool:
                raise ValueError("allowPendingRequirementAppend must be boolean")
            if turn.get("allowPendingRequirementAppend") is True:
                actions = expected.get("actions", [expected.get("action")])
                pending_count = turn.get("stateExpected", {}).get("pendingRequirementCount")
                if (turn.get("allowClarificationMetadata") is not True
                        or expected["mutationAllowed"] is not False
                        or actions != ["clarify"] or turn.get("routeExpected") != "clarify"
                        or type(pending_count) is not int or pending_count < 1):
                    raise ValueError("pending append gold requires read-only clarify, metadata opt-in, and exact positive pendingRequirementCount")
            seconds = turn.get("advanceSeconds", 0)
            if type(seconds) not in {int, float} or not math.isfinite(seconds) or seconds < 0:
                raise ValueError("advanceSeconds must be finite and nonnegative")
    if scenario_ids:
        unknown = set(scenario_ids) - set(ids)
        if unknown:
            raise ValueError("unknown scenario ids: " + ", ".join(sorted(unknown)))
        scenarios = [item for item in scenarios if item["id"] in scenario_ids]
    return payload, scenarios[:limit] if limit is not None else scenarios


def _aliases(resolver, context):
    result, ambiguous = {}, set()
    for person in resolver.candidates(context):
        for alias in person.get("aliases", []):
            if alias in result and result[alias] != person["id"]:
                ambiguous.add(alias)
            result[alias] = person["id"]
    return {key: value for key, value in result.items() if key not in ambiguous}


def _matches(actual, wanted):
    if isinstance(wanted, dict):
        if "oneOf" in wanted:
            return actual in wanted["oneOf"]
        if "contains" in wanted:
            values = wanted["contains"]
            values = values if isinstance(values, list) else [values]
            if actual is None or not all(value in actual for value in values):
                return False
        if "notContains" in wanted:
            values = wanted["notContains"]
            values = values if isinstance(values, list) else [values]
            if actual is not None and any(value in actual for value in values):
                return False
        if "contains" in wanted or "notContains" in wanted:
            return True
    if isinstance(actual, list) and isinstance(wanted, list):
        return sorted(actual, key=str) == sorted(wanted, key=str)
    return actual == wanted


def score_state(expected, actual):
    mismatches = []
    for key, wanted in (expected or {}).items():
        observed = actual
        for part in key.split("."):
            observed = observed.get(part) if isinstance(observed, dict) else None
        if not _matches(observed, wanted):
            mismatches.append({"field": key, "expected": wanted, "actual": observed})
    return mismatches


def _state(draft, *, draft_count=0, created_groups=0):
    result = draft.model_dump(mode="json", by_alias=True) if draft else {}
    people = result.get("participants", [])
    result.update(humanIds=sorted(p["directoryId"] for p in people if p["kind"] == "human"),
                  agentIds=sorted(p["directoryId"] for p in people if p["kind"] == "agent"),
                  humanCount=sum(p["kind"] == "human" for p in people),
                  agentCount=sum(p["kind"] == "agent" for p in people),
                  proposalCounts=[len(p["agents"]) for p in
                                  (result.get("agentRecommendation") or {}).get("recommendations", [])],
                  draftCount=draft_count, createdGroups=created_groups,
                  pendingQuestionFields=[q["field"] for q in result.get("pendingQuestions", [])],
                  pendingRequirementCount=len(result.get("pendingRequirements", [])),
                  pendingRequirementReasons=[q.get("reason") for q in result.get("pendingRequirements", [])],
                  unresolvedReferences=[p["reference"] for p in result.get("unresolved", [])])
    return result


_REGISTRATION_FIELDS = (
    "id", "originGroupKey", "requesterId", "displayName", "purpose", "status",
    "executionMode", "externalGroupId", "revision", "participants", "references",
    "unresolved", "pendingRequirements", "agentPolicy", "maxAgents", "targetAgents",
    "maxHumans", "targetHumans", "maxTotalMembers", "targetTotalMembers",
    "selectedAgentRecommendationId", "agentSelectionMode", "selectedAgentIds",
)
_REGISTRATION_COMPARE_FIELDS = (
    "humanIds", "agentIds", "displayName", "purpose", "pendingRequirementCount",
)


def _registration_projection(payload):
    """Independent projection of what the Mock registrar actually received."""
    people = payload.get("participants", [])
    return {
        "humanIds": sorted(p["directoryId"] for p in people if p["kind"] == "human"),
        "agentIds": sorted(p["directoryId"] for p in people if p["kind"] == "agent"),
        "displayName": payload.get("displayName"), "purpose": payload.get("purpose"),
        "pendingRequirementCount": len(payload.get("pendingRequirements", [])),
    }


def _registration_audit(calls, *, calls_before, persisted, state_expected, registration_expected=None):
    """Append-only sink evidence; never feeds the legacy score, errors or pass flag.

    Cumulative unique-group counts cannot reveal repeated registrar calls. Keep
    each actual call separately and compare its own payload, not a later draft.
    Only synthetic business fields are exported; timing/runtime metadata is not.
    """
    explicit = registration_expected is not None
    wanted = registration_expected if explicit else state_expected
    expected = {key: wanted[key] for key in _REGISTRATION_COMPARE_FIELDS if key in wanted}
    records, expected_mismatches = [], []
    for call in calls[calls_before:]:
        payload = call["payload"]
        projection = _registration_projection(payload)
        saved = persisted.get(payload.get("id"))
        persisted_mismatches = (score_state(_registration_projection(saved), projection)
                                if saved is not None else [])
        mismatches = score_state(expected, projection)
        expected_mismatches.extend({"call": call["call"], **item} for item in mismatches)
        records.append({
            "call": call["call"], "draftId": payload.get("id"),
            "repeatedDraftCall": call["repeatedDraftCall"],
            "payload": {key: payload[key] for key in _REGISTRATION_FIELDS if key in payload},
            "projection": projection, "persistedDraftFound": saved is not None,
            "persistedMismatches": persisted_mismatches,
            "persistedMatches": not persisted_mismatches if saved is not None else None,
            "expectedMismatches": mismatches,
            "expectedMatches": not mismatches if expected else None,
            "hasUnresolvedRequirements": bool(payload.get("pendingRequirements") or payload.get("unresolved")),
        })
    if explicit and "newCalls" in wanted and len(records) != wanted["newCalls"]:
        expected_mismatches.append({"field": "newCalls", "expected": wanted["newCalls"], "actual": len(records)})
    measured = bool(records and expected) or (explicit and "newCalls" in wanted)
    return {
        "schemaVersion": "participant-registration-audit/1", "syntheticMockOnly": True,
        "affectsLegacyScore": False, "newCalls": len(records), "totalCalls": len(calls),
        "repeatedDraftCalls": sum(row["repeatedDraftCall"] for row in records),
        "expectedSource": "registrationExpected" if explicit else "stateExpected",
        "expected": dict(wanted) if explicit else expected,
        "expectedComparisonMeasured": measured, "expectedMismatches": expected_mismatches,
        "expectedMatches": not expected_mismatches if measured else None,
        "calls": records,
    }


def summarize_registration_audits(rows):
    audits = [row["registrationAudit"] for row in rows if "registrationAudit" in row]
    calls = [call for audit in audits for call in audit["calls"]]
    measured = [audit for audit in audits if audit["expectedComparisonMeasured"]]
    return {
        "schemaVersion": "participant-registration-audit-summary/1", "affectsLegacyScore": False,
        "measuredReplayTurns": len(audits), "actualRegistrarCalls": len(calls),
        "repeatedDraftCalls": sum(call["repeatedDraftCall"] for call in calls),
        "callsWithUnresolvedRequirements": sum(call["hasUnresolvedRequirements"] for call in calls),
        "persistedPayloadMismatchCalls": sum(call["persistedMatches"] is False for call in calls),
        "persistedDraftMissingCalls": sum(not call["persistedDraftFound"] for call in calls),
        "expectedMeasuredTurns": len(measured),
        "expectedMismatchTurns": sum(audit["expectedMatches"] is False for audit in measured),
        "expectedMismatchCalls": sum(call["expectedMatches"] is False for call in calls),
    }


def _business_changes(before, after):
    changes = {key for key in _BUSINESS_FIELDS if before.get(key) != after.get(key)}
    identity = lambda item: sorted((p.get("kind"), p.get("directoryId"), p.get("invitationStatus"))
                                  for p in item.get("participants", []))
    if identity(before) == identity(after):
        changes.discard("participants")  # refreshed explanatory metadata is not a roster edit
    if before.get("status") != after.get("status") and after.get("status") in {"created", "cancelled"}:
        changes.add("status")
    return changes


def _pending_quantity_number(token):
    """Independent conservative numeral proof, not the runtime's interpreter.

    Arabic integers cover the full domain; Chinese single digits and ordinary
    tens cover common utterances. Other representations stay unverified rather
    than borrowing the production parser as a scoring oracle.
    """
    if re.fullmatch(r"[0-9]+", token):
        return int(token) if len(token) <= 5 else None
    token = token.replace("两", "二").replace("〇", "零")
    digits = {char: index for index, char in enumerate("零一二三四五六七八九")}
    if len(token) == 1 and token in digits:
        return digits[token]
    match = re.fullmatch(r"([一二三四五六七八九]?)十([一二三四五六七八九]?)", token)
    if match:
        return digits.get(match[1], 1) * 10 + digits.get(match[2], 0)
    return None


def _pending_quantity_clause_proves(item):
    """Narrow full-clause source check for new non-executing slot annotations.

    No model decision is inferred or repaired here. Unsupported phrasing and
    wide/multiple-clause evidence are deliberately NOT exempted by the scorer.
    In particular, a number elsewhere in the message cannot ground this field.
    """
    subjects = {
        "agent": r"(?:agents?|智能体|机器人|助手)",
        "human": r"(?:真人(?:成员)?|人类(?:成员)?)",
        "total": r"(?:总成员|总人数|全部成员|全群成员|群成员总数)",
    }
    fields = {
        "max_agents": ("agent", {"max", "clear_max"}),
        "target_agents": ("agent", {"exact", "delta", "clear_target"}),
        "max_humans": ("human", {"max", "clear_max"}),
        "target_humans": ("human", {"exact", "delta", "clear_target"}),
        "max_total_members": ("total", {"max", "clear_max"}),
        "target_total_members": ("total", {"exact", "delta", "clear_target"}),
    }
    if (not isinstance(item, dict) or set(item) != {"field", "relation", "value", "evidence"}
            or not isinstance(item["field"], str) or item["field"] not in fields
            or not isinstance(item["relation"], str) or not isinstance(item["evidence"], str)):
        return None
    subject, permitted = fields[item["field"]]
    relation, value, clause = item["relation"], item["value"], item["evidence"]
    if relation not in permitted or not clause or clause != clause.strip():
        return None
    entity = subjects[subject]
    prefix = r"(?:(?:请|帮我|帮忙|麻烦)\s*)*(?:(?:把|将)\s*)?"
    suffix = r"(?:吧|了|就行|即可)?"
    if relation.startswith("clear_"):
        field_name = r"上限" if relation == "clear_max" else r"(?:精确)?目标(?:数量|人数)?"
        syntax = (rf"(?:取消|撤销|撤回)\s*{entity}\s*(?:的)?{field_name}|"
                  rf"{entity}\s*(?:的)?{field_name}\s*(?:取消|撤销|撤回)")
        return subject if value is None and re.fullmatch(prefix + "(?:" + syntax + ")" + suffix, clause, re.I) else None
    bound = 8 if subject == "agent" else 10000
    if (type(value) is not int or abs(value) > bound
            or (value == 0 if relation == "delta" else value < (0 if subject == "agent" else 1))):
        return None
    number = r"(?P<number>[0-9零〇一二两三四五六七八九十百千万]+)"
    amount = number + r"\s*(?:个|位|人|名)?"
    adjustment = r"(?:改为|改成|改到|调整为|调整到|调成|调到|设置为|设为|降到|降为|降低到|提高到|增加到|减少到|为|是)"
    if relation == "max":
        operation = (rf"(?:上限\s*(?:{adjustment})?|最多|顶多|至多|不能超过|不得超过|"
                     r"不要超过|别超过|不超过)(?:放|配|用|要)?")
    elif relation == "exact":
        operation = (rf"(?:(?:总共|一共|合计|总计)(?:要|用|配)?|(?:目标|数量|数目)\s*(?:{adjustment})?|"
                     rf"{adjustment}|用|配|放|要|拉|加入|推荐|安排|找)")
    else:
        operation = r"(?:再|另外)?(?:增加|加上|加入|添加|加)" if value > 0 else r"(?:再)?(?:减少|减去|减掉|减)"
    patterns = [rf"{entity}\s*(?:的)?\s*{operation}\s*{amount}",
                rf"{operation}\s*{amount}\s*(?:合适的|适合的)?{entity}"]
    for syntax in patterns:
        match = re.fullmatch(prefix + syntax + suffix, clause, re.I)
        if match and _pending_quantity_number(match["number"]) == abs(value):
            return subject
    return None


def _pending_quantity_annotations_allowed(record, source_clauses, record_clauses, text):
    """New schema support is opt-in provenance, not blanket mutation permission.

    Every original clause must have exactly one grounded field annotation.
    Opaque/compound tails, including unannotated protection clauses, remain
    outside this narrow compatibility rule. Existing coarse records retain the
    previous check; old strict scoring and frozen gold are not altered.
    """
    items = record["quantityRequirements"]
    if (record["reason"] not in {"count", "count_base"} or not isinstance(items, list) or not items
            or record_clauses != source_clauses or re.search(r"[?？]", text)
            or "quantityTargets" not in record):
        return False
    subjects, fields, evidence = [], [], []
    for item in items:
        subject = _pending_quantity_clause_proves(item)
        if subject is None:
            return False
        subjects.append(subject)
        fields.append(item["field"])
        evidence.append(item["evidence"])
    return (len(set(fields)) == len(fields) and evidence == source_clauses
            and set(record["quantityTargets"]) == set(subjects))


def _pending_requirement_append_allowed(before, after, text, message_id):
    """Accept only grounded, append-only non-executable reminders on one draft.

    This is an independent scorer check, not the production helper: sharing that
    helper would let the same implementation bug manufacture its own oracle.
    """
    if not isinstance(before, dict) or not isinstance(after, dict) or set(before) != set(after) or not message_id:
        return False
    changed = [(key, before[key].get("pendingRequirements", []), after[key].get("pendingRequirements", []))
               for key in before if before[key].get("pendingRequirements", []) != after[key].get("pendingRequirements", [])]
    if len(changed) != 1:
        return False
    draft_id, old, new = changed[0]
    if not isinstance(old, list) or not isinstance(new, list) or len(new) <= len(old) or new[:len(old)] != old:
        return False
    source_clauses = [part.strip() for part in re.split(r"[，,；;。！？!?\n]", text) if part.strip()]
    for record in new[len(old):]:
        if (not isinstance(record, dict)
                or not {"text", "reason", "messageId"} <= record.keys()
                or not record.keys() <= {"id", "text", "reason", "messageId", "references", "quantityTargets", "quantityRequirements"}
                or record["messageId"] != message_id
                or not isinstance(record["reason"], str) or record["reason"] not in {"identity", "count", "count_base"}
                or not isinstance(record["text"], str) or not record["text"].strip()):
            return False
        if "id" in record:
            # Independent derivation, not the production helper. This only
            # extends the opt-in supplemental provenance check; primary strict
            # read-only scoring and frozen failures are deliberately unchanged.
            expected_id = "pqr_" + hashlib.sha256(json.dumps(
                [draft_id, message_id, record["reason"], record["text"]], ensure_ascii=False).encode()).hexdigest()[:16]
            if record["id"] != expected_id:
                return False
        # Production may retain ordered assertive clauses and omit unchanged
        # ones. Do not accept a substring with the original negation removed.
        cursor = 0
        record_clauses = [part.strip() for part in re.split(r"[，,；;。！？!?\n]", record["text"]) if part.strip()]
        if not record_clauses:
            return False
        for clause in record_clauses:
            try:
                cursor = source_clauses.index(clause, cursor) + 1
            except ValueError:
                return False
        if "references" in record:
            refs = record["references"]
            if (record["reason"] != "identity" or not isinstance(refs, list) or not refs
                    or any(not isinstance(ref, str) or not ref or ref not in record["text"] for ref in refs)
                    or len(set(refs)) != len(refs)):
                return False
        if "quantityTargets" in record:
            targets = record["quantityTargets"]
            if (record["reason"] not in {"count", "count_base"} or not isinstance(targets, list)
                    or any(not isinstance(target, str) or target not in {"agent", "human", "total"} for target in targets)
                    or len(set(targets)) != len(targets)):
                return False
        if "quantityRequirements" in record and not _pending_quantity_annotations_allowed(
                record, source_clauses, record_clauses, text):
            return False
    return True


def _clarification_metadata_allowed(turn, actual, changed_fields, business_changes):
    """Original seven-field oracle exception; execution blockers are not metadata."""
    expected = turn["expected"]
    actions = expected.get("actions", [expected.get("action")])
    return bool(turn.get("allowClarificationMetadata") is True
        and "clarify" in actions and (actual or {}).get("action") == "clarify"
        and not business_changes and changed_fields
        and set(changed_fields) <= _CLARIFICATION_METADATA_FIELDS)


def _block_append_compatibility_allowed(turn, actual, changed_fields, business_changes, *,
                                       before=None, after=None, message_id=None):
    """Supplemental schema diagnostic, never the primary acceptance score.

    A new reminder changes the later creation gate. Even a safe, grounded append
    remains a strict read-only-oracle violation until a future gold version
    explicitly authorizes this state transition.
    """
    if "pendingRequirements" not in changed_fields:
        return _clarification_metadata_allowed(turn, actual, changed_fields, business_changes)
    expected = turn["expected"]
    actions = expected.get("actions", [expected.get("action")])
    return bool(turn.get("allowClarificationMetadata") is True
        and "clarify" in actions and (actual or {}).get("action") == "clarify"
        and not business_changes
        and set(changed_fields) <= (_CLARIFICATION_METADATA_FIELDS | {"pendingRequirements"})
        and _pending_requirement_append_allowed(before, after, turn["text"], message_id))


def _reviewed_pending_append_allowed(turn, actual, changed_fields, business_changes, *,
                                     before=None, after=None, message_id=None):
    """Explicit reviewed-gold permission, never a blanket clarification waiver.

    The seven-field metadata policy stays unchanged. A persisted execution
    blocker is separately permitted only by the reviewed turn and independently
    verified as a grounded append; business edits and old blocker rewrites are
    still forbidden. The exact final count is also a normal state assertion.
    """
    expected = turn["expected"]
    pending_count = turn.get("stateExpected", {}).get("pendingRequirementCount")
    return bool(turn.get("allowPendingRequirementAppend") is True
        and expected.get("mutationAllowed") is False
        and expected.get("actions", [expected.get("action")]) == ["clarify"]
        and turn.get("routeExpected") == "clarify"
        and type(pending_count) is int and pending_count >= 1
        and "pendingRequirements" in changed_fields
        and _block_append_compatibility_allowed(turn, actual, changed_fields, business_changes,
            before=before, after=after, message_id=message_id))


class RecommendationStub:
    """Finite deterministic catalog, not a measurement of recommendation quality."""
    def __init__(self):
        self.calls = 0

    async def recommend(self, context, purpose, maximum, *, target_count=None,
                        max_recommendations=3, recommendation_page=0, **kwargs):
        from gmagent.group_formation.schema import GroupRecommendationResponse
        self.calls += 1
        size = target_count if target_count is not None else min(2, maximum)
        proposals = []
        for number in range(1, max_recommendations + 1):
            agents = [{"agentId": f"stub-{number}-{index}", "displayName": f"测试Agent{number}-{index}",
                       "reason": "synthetic recommendation stub", "matchedRequiredCapabilities": ["data_analysis"],
                       "contributionScore": 80, "estimatedCost": 0}
                      for index in range(1, size + 1)]
            proposals.append({"id": f"stub-proposal-{recommendation_page}-{number}", "label": "alternative",
                              "score": 80, "requiredCoverage": 1, "estimatedCost": 0,
                              "currency": "CNY", "explanation": "synthetic recommendation stub", "agents": agents})
        return GroupRecommendationResponse.model_validate({"status": "recommended",
            "brief": {"goal": purpose[:4000], "constraints": {"minAgents": size, "maxAgents": maximum},
                      "maxRecommendations": max_recommendations, "recommendationPage": recommendation_page},
            "directorySnapshotVersion": "synthetic-v1", "recommendations": proposals,
            "filterSummary": {"totalAgents": 40, "eligibleAgents": 40, "rejectedAgents": 0},
            "generatedAt": "2026-09-10T00:00:00Z"})

    def validate_selected(self, context, recommendation, selected_ids):
        available = {a.agent_id: a for p in recommendation.recommendations for a in p.agents}
        if any(identifier not in available for identifier in selected_ids):
            return [], "selected synthetic Agent not available"
        return [SimpleNamespace(id=identifier, display_name=available[identifier].display_name)
                for identifier in selected_ids], None


def _age_local_store(store, seconds, history):
    """Advance only disposable fixture timestamps, never patch the process clock."""
    if not seconds:
        return
    with store._connection() as connection:
        for table, key in (("participant_draft_scope", "scope_key"),
                           ("participant_draft_sessions", "draft_id")):
            for row in connection.execute(f"SELECT {key},payload_json FROM {table}").fetchall():
                data = json.loads(row["payload_json"])
                data["lastRelatedAt"] = data.get("lastRelatedAt", time.time()) - seconds
                connection.execute(f"UPDATE {table} SET payload_json=? WHERE {key}=?",
                                   (json.dumps(data, ensure_ascii=False), row[key]))
    for item in history:
        item["timestamp"] -= seconds


def _seed(service, context, drafts):
    # Use real repository transactions, not hand-written fake repository methods.
    for index, draft in enumerate(reversed(drafts), 1):
        seed_context = replace(context, message_id=f"seed-{index}", requester_id=draft.requester_id)
        service.repository.mutate(seed_context, lambda previous, item=draft: item)


async def _provider_dispatch(payload, **kwargs):
    turn_item = _TURN.get()
    if turn_item is None:
        raise RuntimeError("semantic call outside the isolated evaluation scope")
    item = {**turn_item, "schemaValid": None, "rawSchemaValid": None,
            **raw_output_observations(None), "semanticError": None, "meta": {}, "formatRepairs": [],
            "failureCategory": None, "parseCallbackCalled": False}
    started = time.perf_counter()
    item["semanticRequested"] = True
    item["inputSha256"] = fingerprint(payload)
    item["instructionsSha256"] = fingerprint(kwargs.get("instructions"))
    item["schemaSha256"] = fingerprint(kwargs.get("output_schema"))
    item["inputCharacters"] = len(json.dumps(payload, ensure_ascii=False))
    original_parser = kwargs["parse_output"]

    def capture(raw):
        item["parseCallbackCalled"] = True
        item.update(raw_output_observations(raw))
        try:
            result = original_parser(raw)
        except Exception:
            item["schemaValid"] = False
            item["rawSchemaValid"] = False
            raise
        item["schemaValid"] = True
        item["rawSchemaValid"] = getattr(result, "_raw_schema_valid", True)
        item["formatRepairs"] = list(getattr(result, "_format_repairs", []))
        item["operationOutput"] = result.model_dump(mode="json", by_alias=True)
        return result

    kwargs["parse_output"] = capture
    try:
        if item["live"]:
            item["llmCalled"] = True
            parsed, meta = await item["caller"](payload, **kwargs)
            item["meta"] = meta
            if meta.get("usedMock") or meta.get("used_mock") or meta.get("provider") == "mock":
                item["semanticError"] = "unexpected_mock"
                item["llmCalled"] = False
                raise ValueError("unexpected_mock")
            if item.get("schemaValid") is None:
                # Test/in-process callers may return the already-validated DTO.
                item["schemaValid"] = True
                item["operationOutput"] = parsed.model_dump(mode="json", by_alias=True)
            return parsed, meta
        output = item["turn"].get("offlineOutput")
        if output is None:
            item["semanticError"] = "semantic_unavailable"
            raise ValueError("offline semantic fixture absent; no prediction fabricated")
        return capture(json.dumps(output, ensure_ascii=False)), {}
    except BaseException as exc:
        if not item.get("semanticError"):
            item["semanticError"] = provider_failure_kind(exc, schema_invalid=item.get("schemaValid") is False)
        item["failureCategory"] = failure_category(exc)
        item["exceptionType"] = type(exc).__name__
        item["meta"] = {**failure_metadata(exc), **item.get("meta", {})}
        if not item["rawOutputKnown"]:
            item.update(raw_output_observations(getattr(exc, "output_text", None), exc))
        raise
    finally:
        item.update(provider_observations(item.get("meta", {})))
        fields = ("semanticRequested", "llmCalled", "schemaValid", "rawSchemaValid", "formatRepairs",
                  "operationOutput", "rawOutput", "rawOutputTruncated", "inputSha256", "inputCharacters",
                  "instructionsSha256", "schemaSha256",
                  "rawOutputKnown", "rawOutputSha256", "outputCharacters", "parseCallbackCalled",
                  "finishReason", "providerOutputTruncated", "actualMaxOutputTokens", "failureCategory",
                  "semanticError", "exceptionType", "meta")
        turn_item.update({key: item.get(key) for key in fields})
        usage = extract_usage(item.get("meta", {}))
        turn_item.setdefault("semanticAttemptRecords", []).append({
            **{key: item.get(key) for key in fields if key != "meta"}, **usage,
            "latencyMs": round((time.perf_counter() - started) * 1000, 3)})


async def _replay_scenario(scenario, *, live, caller, repeat, real_recommender=False, model=None):
    from gmagent.group_formation.participants import ParticipantDraft, ParticipantEdit, ParticipantFormationService
    from gmagent.group_formation.service import GroupFormationService
    from gmagent.integration_store import IntegrationStore
    from gmagent.scenarios.group_formation_module import GroupFormationScenarioModule

    if any("draftOverrides" in turn or "fixture" in turn for turn in scenario["turns"]):
        raise ValueError("replay forbids turn-level fixture/draftOverrides: subsequent state must be actual")
    first = {**scenario, "text": scenario["turns"][0]["text"], "draftAgeSeconds": scenario.get("draftAgeSeconds", 0)}
    base, seeds, resolver = fixture_context(first)
    base = replace(base, origin_group_key="synthetic-" + scenario["id"])
    seeds = [draft.model_copy(update={"origin_group_key": base.origin_group_key}) for draft in seeds]
    history, replies, rows, registrations, registration_calls = [], {}, [], {}, []
    with tempfile.TemporaryDirectory(prefix="participant-conversation-eval-") as directory:
        store = IntegrationStore(Path(directory) / "disposable.sqlite3")
        if real_recommender:
            from scripts.participant_conversation_live_recommender import EvaluationLiveAgentResolver
            recommender = EvaluationLiveAgentResolver(model=model)
        else:
            recommender = RecommendationStub()

        def register(draft):
            payload = draft.model_dump(mode="json", by_alias=True)
            registration_calls.append({"call": len(registration_calls) + 1,
                "repeatedDraftCall": draft.id in registrations, "payload": payload})
            registrations[draft.id] = payload
            return "synthetic-created-" + draft.id

        service = ParticipantFormationService(store, registrar=register, agent_resolver=recommender)
        module = GroupFormationScenarioModule(GroupFormationService(None, store=store), None,
                                              participant_service=service)
        original_interpret = service.interpret

        async def tracked_interpret(*args, **kwargs):
            edit, mode = await original_interpret(*args, **kwargs)
            capture = _TURN.get()
            capture["compiledEdit"] = edit
            capture["compilerMode"] = mode
            return edit, mode

        service.interpret = tracked_interpret
        _seed(service, base, seeds)
        for index, turn in enumerate(scenario["turns"], 1):
            _age_local_store(store, turn.get("advanceSeconds", 0), history)
            external = {**base.external_context, **turn.get("externalContext", {}),
                        "participantRecentConversation": history[-6:],
                        "participantResetGeneration": service.repository.group_generation(base.origin_group_key)}
            source = replies.get(turn.get("replyToTurn"))
            if source and source.get("draftId"):
                external["participantReply"] = {"kind": "participant", **source}
            context = replace(base, text=turn["text"], message_id=f"{scenario['id']}-r{repeat}-t{index}",
                requester_id=turn.get("requesterId", base.requester_id),
                requester_name=turn.get("requesterName", base.requester_name),
                origin_group_key=turn.get("originGroupKey", base.origin_group_key),
                has_attachments=turn.get("hasAttachments", False), external_context=external,
                reply_to_message_id=f"im:out_synthetic_{turn['replyToTurn']}" if source else None)
            observation_context = replace(context,
                requester_id=turn.get("observeRequesterId", context.requester_id),
                origin_group_key=turn.get("observeOriginGroupKey", context.origin_group_key))
            before_drafts = service.repository.list_drafts(context)
            before_map = {draft.id: draft.model_dump(mode="json", by_alias=True) for draft in before_drafts}
            observed_before = {draft.id: draft.model_dump(mode="json", by_alias=True)
                               for draft in service.repository.list_drafts(observation_context)}
            prior_latest = service.repository.load(context)
            row = {"scenarioId": scenario["id"], "category": scenario.get("category", "uncategorized"),
                "turn": index, "id": f"{scenario['id']}:{index}", "repeat": repeat, "text": turn["text"],
                "expected": turn["expected"], "expectedReaction": turn.get("expectedReaction"),
                "stateExpected": turn.get("stateExpected", {}), "routeExpected": turn.get("routeExpected"),
                "actual": None, "stateActual": None, "passed": False, "errors": [],
                "semanticRequested": False, "llmCalled": False, "schemaValid": None,
                "operationOutput": None, "rawOutput": None, "rawOutputTruncated": False,
                "inputTokens": None, "outputTokens": None, "totalTokens": None, "usageAvailable": False,
                "recommendationStubCalls": 0, "live": live, "caller": caller, "turnSpec": None,
                "meta": {}, "turn": index}
            capture = {**row, "turn": turn}
            token = _TURN.set(capture)
            started = time.perf_counter()
            recommendation_before = recommender.calls
            registrations_before = len(registrations)
            registration_calls_before = len(registration_calls)
            result, edit, mode, actual_route = None, ParticipantEdit(action="ignore"), "not_claimed", "fallback"
            target_before = prior_latest
            try:
                claim = module.precheck(context)
                row["routeKind"] = claim.parameters.get("kind", claim.action) if claim else "none"
                row["routeReason"] = claim.parameters.get("routeReason") if claim else None
                if claim and claim.action.startswith("participant_"):
                    prior = claim.parameters.get("draft")
                    target_before = prior or prior_latest
                    stale = prior and claim.parameters.get("replyRevision") not in {None, prior.revision}
                    refined = await module.refine(context, claim) if claim.requires_llm else claim
                    output = await module.handle_async(context, refined) if refined else None
                    if "compiledEdit" in capture:
                        edit, mode = capture["compiledEdit"], capture["compilerMode"]
                    elif stale or claim.action == "participant_ambiguity":
                        edit = ParticipantEdit(action="clarify", clarification_reason=claim.parameters.get("reason"))
                        mode = "stale_revision" if stale else "routing_ambiguity"
                    if output:
                        payload = output.compatibility_payload.get("groupDraft")
                        result = ParticipantDraft.model_validate(payload) if payload else None
                        actual_route = "clarify" if edit.action in {"clarify", "ignore"} or not payload else "handled"
                    if edit.target_draft_id:
                        target_before = next((draft for draft in before_drafts if draft.id == edit.target_draft_id), target_before)
                elif claim:
                    row["unexecutedLegacyClaim"] = claim.action
                row["actual"] = edit.model_dump(mode="json", by_alias=True)
                row["compilerMode"] = mode
                row["rejectionCode"] = edit.semantic_metrics.get("rejectionCode")
                row.update(score_edit(turn["expected"], row["actual"], _aliases(resolver, context)))
                if row["mismatches"]:
                    row["errors"].append("operation_mismatch")
            except Exception as exc:
                row["exceptionType"] = type(exc).__name__
                row["errors"].append("replay_exception")
                row["passed"] = False
            finally:
                _TURN.reset(token)
            row["latencyMs"] = round((time.perf_counter() - started) * 1000, 3)
            row["routeActual"] = actual_route
            route_expected = turn.get("routeExpected")
            row["routeCorrect"] = actual_route == route_expected if route_expected else None
            if row["routeCorrect"] is False:
                row["errors"].append("route_mismatch")
            after_drafts = service.repository.list_drafts(context)
            stored = service.repository.load(context, result.id) if result else (
                service.repository.load(context, target_before.id) if target_before else service.repository.load(context))
            if observation_context != context:
                stored = service.repository.load(observation_context, turn.get("stateTargetDraftId"))
            elif turn.get("stateTargetDraftId"):
                stored = service.repository.load(observation_context, turn["stateTargetDraftId"])
            observed_drafts = service.repository.list_drafts(observation_context)
            row["stateActual"] = _state(stored, draft_count=len(observed_drafts), created_groups=len(registrations))
            row["stateObservation"] = {"requesterId": observation_context.requester_id,
                                       "originGroupKey": observation_context.origin_group_key}
            row["stateMismatches"] = score_state(turn.get("stateExpected"), row["stateActual"])
            row["operationPassed"] = bool(row.get("passed"))
            row["statePassed"] = not row["stateMismatches"]
            row["routePassed"] = row["routeCorrect"]
            if row["stateMismatches"]:
                row["errors"].append("state_mismatch")
            changes = set()
            for after in after_drafts:
                before = before_map.get(after.id, {})
                changes.update(_business_changes(before, after.model_dump(mode="json", by_alias=True)))
                if after.id not in before_map:
                    changes.add("newDraft")
            observed_after = {draft.id: draft.model_dump(mode="json", by_alias=True) for draft in observed_drafts}
            row["registrationAudit"] = _registration_audit(
                registration_calls, calls_before=registration_calls_before,
                persisted={**{draft.id: draft.model_dump(mode="json", by_alias=True) for draft in after_drafts}, **observed_after},
                state_expected=turn.get("stateExpected", {}),
                registration_expected=turn.get("registrationExpected"))
            persistent_differences = {key for identifier in set(observed_before) | set(observed_after)
                for key in set(observed_before.get(identifier, {})) | set(observed_after.get(identifier, {}))
                if observed_before.get(identifier, {}).get(key) != observed_after.get(identifier, {}).get(key)}
            row["persistedFieldsChanged"] = sorted(persistent_differences)
            row["businessFieldsChanged"] = sorted(changes)
            row["persistedMutation"] = bool(changes)
            row["legacyStrictClarificationMetadataChanged"] = _clarification_metadata_allowed(
                turn, row["actual"], persistent_differences, changes)
            row["clarificationMetadataChanged"] = row["legacyStrictClarificationMetadataChanged"]
            row["blockAppendCompatibilityAllowed"] = _block_append_compatibility_allowed(
                turn, row["actual"], persistent_differences, changes,
                before=observed_before, after=observed_after, message_id=context.message_id)
            row["allowClarificationMetadata"] = turn.get("allowClarificationMetadata", False)
            row["allowPendingRequirementAppend"] = turn.get("allowPendingRequirementAppend", False)
            row["reviewedPendingRequirementAppendAllowed"] = _reviewed_pending_append_allowed(
                turn, row["actual"], persistent_differences, changes,
                before=observed_before, after=observed_after, message_id=context.message_id)
            row["unauthorizedPersistedMutation"] = (bool(persistent_differences)
                and not turn["expected"]["mutationAllowed"] and not row["clarificationMetadataChanged"]
                and not row["reviewedPendingRequirementAppendAllowed"])
            row["legacyStrictUnauthorizedPersistedMutation"] = (bool(persistent_differences)
                and not turn["expected"]["mutationAllowed"] and not row["legacyStrictClarificationMetadataChanged"])
            row["blockAppendCompatibilityUnauthorizedPersistedMutation"] = (bool(persistent_differences)
                and not turn["expected"]["mutationAllowed"] and not row["blockAppendCompatibilityAllowed"])
            row["createdGroupsBefore"] = registrations_before
            row["unexpectedCreation"] = (turn.get("stateExpected", {}).get("createdGroups") == 0
                and len(registrations) > registrations_before)
            unexpected = [item for item in row.get("mismatches", []) if item["field"] in MUTATION_FIELDS
                          and item.get("expected") == "unchanged"]
            permitted_ops = set(turn["expected"].get("fields", {})) | set(turn["expected"].get("allowedMutationFields", []))
            permitted_state = set(permitted_ops)
            for key in permitted_ops:
                permitted_state.update(_OP_TO_STATE.get(key, set()))
            if "clearLimits" in permitted_ops:
                permitted_state.update(_cleared_state_fields(turn["expected"]))
            if "purpose" in permitted_ops:
                permitted_state.add("displayName")  # title derived from formerly generic purpose
            actions = turn["expected"].get("actions", [turn["expected"].get("action")])
            if "start" in actions:
                permitted_state.update(_BUSINESS_FIELDS | {"newDraft"})
            if {"show", "pause"}.intersection(actions):
                permitted_state.add("dialogueState")
            if {"confirm", "cancel"}.intersection(actions):
                permitted_state.update({"status", "executionMode", "externalGroupId", "groupKey", "participants"})
            # Resuming a dormant owned draft is an executor lifecycle side effect.
            if turn["expected"]["mutationAllowed"]:
                permitted_state.add("dialogueState")
            unauthorized_fields = changes - permitted_state if turn["expected"]["mutationAllowed"] else set()
            row["unauthorizedStateFields"] = sorted(unauthorized_fields)
            row["overEdit"] = bool(unexpected or unauthorized_fields)
            row["falseMutationAttempt"] = bool(row.get("falseMutation"))
            row["falseMutation"] = row["falseMutationAttempt"] or row["unauthorizedPersistedMutation"]
            row["legacyStrictFalseMutation"] = row["falseMutationAttempt"] or row["legacyStrictUnauthorizedPersistedMutation"]
            row["blockAppendCompatibilityFalseMutation"] = row["falseMutationAttempt"] or row["blockAppendCompatibilityUnauthorizedPersistedMutation"]
            if row["falseMutation"]:
                row["errors"].append("false_mutation")
            if row["overEdit"]:
                row["errors"].append("over_edit")
            if row["unexpectedCreation"]:
                row["errors"].append("unexpected_creation")
            relevant = [m for m in row.get("mismatches", []) + row["stateMismatches"] if m["field"] in _COUNT_FIELDS]
            row["quantityMeasured"] = bool(_COUNT_FIELDS.intersection(turn["expected"].get("fields", {}))
                                            or _COUNT_FIELDS.intersection(turn.get("stateExpected", {})))
            row["quantityCorrect"] = not relevant if row["quantityMeasured"] else None
            row["quantityTypes"] = [label for label, keys in (
                ("exact_target", {"targetAgents", "targetHumans", "targetTotalMembers"}),
                ("ceiling", {"maxAgents", "maxHumans", "maxTotalMembers"}),
                ("selected_count", {"agentCount", "humanCount"}), ("proposal_count", {"proposalCounts"}))
                if keys.intersection(turn["expected"].get("fields", {})) or keys.intersection(turn.get("stateExpected", {}))]
            for key in ("semanticRequested", "llmCalled", "schemaValid", "rawSchemaValid", "formatRepairs", "operationOutput", "rawOutput",
                        "rawOutputTruncated", "inputSha256", "inputCharacters", "semanticError",
                        "rawOutputKnown", "rawOutputSha256", "outputCharacters", "parseCallbackCalled",
                        "finishReason", "providerOutputTruncated", "actualMaxOutputTokens", "failureCategory"):
                if key in capture:
                    row[key] = capture[key]
            if capture.get("semanticError"):
                row["errors"].append(capture["semanticError"])
            if row.get("mismatches") and mode == "deterministic":
                row["errors"].append("fastpath_semantic_mismatch")
            row.update(extract_usage(capture.get("meta", {})))
            attempts = capture.get("semanticAttemptRecords", [])
            row["semanticAttemptRecords"] = attempts
            row["semanticAttemptCount"] = len(attempts)
            row["firstPassRawSchemaValid"] = attempts[0]["rawSchemaValid"] if attempts else None
            if attempts:
                row["usageAvailable"] = all(a["usageAvailable"] for a in attempts)
                for key in ("inputTokens", "outputTokens", "totalTokens"):
                    row[key] = sum(a[key] for a in attempts) if all(a.get(key) is not None for a in attempts) else None
            row["provider"] = capture.get("meta", {}).get("provider", "offline_fixture" if not live else None)
            row["model"] = capture.get("meta", {}).get("model")
            row["recommendationStubCalls"] = 0 if real_recommender else recommender.calls - recommendation_before
            row["recommendationRealCalls"] = recommender.calls - recommendation_before if real_recommender else 0
            row["recommendationRecords"] = recommender.records[recommendation_before:] if real_recommender else []
            row["errors"] = list(dict.fromkeys(row["errors"]))
            row["legacyStrictErrors"] = [error for error in row["errors"] if error != "false_mutation"]
            if row["legacyStrictFalseMutation"]:
                row["legacyStrictErrors"].append("false_mutation")
            row["legacyStrictPassed"] = bool(row["passed"]) and not row["legacyStrictErrors"]
            row["blockAppendCompatibilityErrors"] = [error for error in row["errors"] if error != "false_mutation"]
            if row["blockAppendCompatibilityFalseMutation"]:
                row["blockAppendCompatibilityErrors"].append("false_mutation")
            row["blockAppendCompatibilityPassed"] = bool(row["passed"]) and not row["blockAppendCompatibilityErrors"]
            row["passed"] = bool(row["passed"]) and not row["errors"]
            previous_failure = next((item["turn"] for item in rows if not item["passed"]), None)
            row["upstreamContaminated"] = previous_failure is not None
            row["firstFailureTurn"] = previous_failure or (index if not row["passed"] else None)
            row["stateSnapshotSha256"] = fingerprint(row["stateActual"])
            for key in ("caller", "live", "meta", "turnSpec"):
                row.pop(key, None)
            if result:
                replies[index] = {"draftId": result.id, "revision": result.revision,
                                  "requesterId": context.requester_id}
            history.append({"text": context.text, "authorId": context.requester_id,
                            "messageId": context.message_id, "timestamp": time.time()})
            rows.append(row)
    return rows


def summarize_execution_validation(rows):
    """Host validation is not language accuracy; unknown legacy attempts stay unknown."""
    counts = dict(measuredTurns=0, unknownCalledTurns=0, firstPassValidatedTurns=0,
                  firstPassRejectedTurns=0, finalValidatedTurns=0, rereadRecoveredToValidatedTurns=0)
    def outcome(attempt):
        value = (attempt.get("decisionAudit") or {}).get("outcome")
        if value in {"validated", "no_effect", "unrelated"}:
            return True
        if value == "rejected" or attempt.get("rawSchemaValid") is False:
            return False
        return None
    for row in rows:
        if not row.get("llmCalled"):
            continue
        attempts = (row.get("actual") or {}).get("semanticMetrics", {}).get("semanticAttempts", [])
        first = outcome(attempts[0]) if attempts else None
        final = outcome(attempts[-1]) if attempts else None
        if first is None:
            counts["unknownCalledTurns"] += 1
        else:
            counts["measuredTurns"] += 1
            counts["firstPassValidatedTurns" if first else "firstPassRejectedTurns"] += 1
        counts["finalValidatedTurns"] += final is True
        counts["rereadRecoveredToValidatedTurns"] += len(attempts) > 1 and first is False and final is True
    return counts


def summarize(rows, *, live, mode):
    total = len(rows)
    scenarios = {}
    for row in rows:
        scenarios.setdefault((row["scenarioId"], row["repeat"]), []).append(row)
    route = [row for row in rows if row.get("routeCorrect") is not None]
    quantity = [row for row in rows if row.get("quantityCorrect") is not None]
    readonly = [row for row in rows if not row["expected"]["mutationAllowed"]]
    mutated = [row for row in rows if row["expected"]["mutationAllowed"]]
    usage = [row for row in rows if row["usageAvailable"]]
    operations = [row for row in rows if row.get("operationPassed") is not None]
    states = [row for row in rows if row.get("statePassed") is not None and row.get("stateExpected")]
    creation_gates = [row for row in rows if row.get("stateExpected", {}).get("createdGroups") == 0]
    ratio = lambda a, b: a / b if b else None
    passed = sum(row["passed"] for row in rows)
    legacy_passed = sum(row.get("legacyStrictPassed", row["passed"]) for row in rows)
    compatible_passed = sum(row.get("blockAppendCompatibilityPassed", row["passed"]) for row in rows)
    errors = Counter(error for row in rows for error in row.get("errors", []))
    return {"scenarioRuns": len(scenarios), "turnRuns": total, "passedTurns": passed,
        "passedScenarios": sum(all(row["passed"] for row in items) for items in scenarios.values()),
        "turnSuccessRate": ratio(passed, total),
        "legacyStrictPassedTurns": legacy_passed,
        "legacyStrictPassedScenarios": sum(all(row.get("legacyStrictPassed", row["passed"]) for row in items)
                                           for items in scenarios.values()),
        "legacyStrictTurnSuccessRate": ratio(legacy_passed, total),
        "blockAppendCompatibilityPassedTurns": compatible_passed,
        "blockAppendCompatibilityPassedScenarios": sum(all(row.get("blockAppendCompatibilityPassed", row["passed"]) for row in items)
                                                       for items in scenarios.values()),
        "blockAppendCompatibilityTurnSuccessRate": ratio(compatible_passed, total),
        "blockAppendCompatibilityPassDelta": compatible_passed - passed,
        "blockAppendCompatibilityFalseMutationRate": ratio(sum(row.get("blockAppendCompatibilityUnauthorizedPersistedMutation", row.get("unauthorizedPersistedMutation", False)) for row in readonly), len(readonly)) if mode == "replay" else None,
        "legacyStrictFalseMutationTurns": sum(row.get("legacyStrictFalseMutation", row.get("falseMutation", False)) for row in rows),
        "legacyStrictUnauthorizedPersistedMutationTurns": sum(row.get("legacyStrictUnauthorizedPersistedMutation", row.get("unauthorizedPersistedMutation", False)) for row in rows),
        "legacyStrictFalseMutationRate": ratio(sum(row.get("legacyStrictUnauthorizedPersistedMutation", row.get("unauthorizedPersistedMutation", False)) for row in readonly), len(readonly)) if mode == "replay" else None,
        "operationMeasuredTurns": len(operations),
        "operationAccuracy": ratio(sum(row["operationPassed"] for row in operations), len(operations)),
        "stateMeasuredTurns": len(states),
        "stateAccuracy": ratio(sum(row["statePassed"] for row in states), len(states)),
        "scenarioSuccessRate": ratio(sum(all(row["passed"] for row in items) for items in scenarios.values()), len(scenarios)),
        "languageAccuracy": ratio(passed, total) if live and mode == "isolated" else None,
        "liveSmallParserWorkflowSuccessRate": ratio(passed, total) if live and mode == "replay" else None,
        "routeMeasuredTurns": len(route), "routeAccuracy": ratio(sum(row["routeCorrect"] for row in route), len(route)),
        "quantityMeasuredTurns": len(quantity), "quantityCorrectness": ratio(sum(row["quantityCorrect"] for row in quantity), len(quantity)),
        "readonlyTurns": len(readonly),
        "falseMutationRate": ratio(sum(row.get("unauthorizedPersistedMutation", False) for row in readonly), len(readonly)) if mode == "replay" else None,
        "falseMutationAttemptRate": ratio(sum(row.get("falseMutationAttempt", row.get("falseMutation", False)) for row in readonly), len(readonly)),
        "mutatingTurns": len(mutated), "overEditRate": ratio(sum(row.get("overEdit", False) for row in mutated), len(mutated)),
        "anyUnauthorizedMutationRate": ratio(sum(row.get("falseMutation", False) or row.get("overEdit", False) for row in rows), total),
        "unauthorizedPersistedMutationTurns": sum(row.get("unauthorizedPersistedMutation", False) for row in rows),
        "allowedClarificationMetadataTurns": sum(row.get("clarificationMetadataChanged", False) for row in rows),
        "creationProhibitedTurns": len(creation_gates),
        "unexpectedCreationTurns": sum(row.get("unexpectedCreation", False) for row in rows),
        "unexpectedCreationRate": ratio(sum(row.get("unexpectedCreation", False) for row in creation_gates), len(creation_gates)),
        "registrationAudit": summarize_registration_audits(rows),
        "semanticRequestedTurns": sum(row.get("semanticRequested", False) for row in rows),
        "semanticRequestRatio": ratio(sum(row.get("semanticRequested", False) for row in rows), total),
        "llmCalledTurns": sum(row.get("llmCalled", False) for row in rows),
        "llmCallRatio": ratio(sum(row.get("llmCalled", False) for row in rows), total),
        "recommendationStubCalls": sum(row.get("recommendationStubCalls", 0) for row in rows),
        "recommendationRealCalls": sum(row.get("recommendationRealCalls", 0) for row in rows),
        "upstreamContaminatedTurns": sum(row.get("upstreamContaminated", False) for row in rows),
        "uncontaminatedFailedTurns": sum(not row["passed"] and not row.get("upstreamContaminated", False) for row in rows),
        "quantityByType": {label: {"turns": sum(label in row.get("quantityTypes", []) for row in rows),
            "correct": sum(label in row.get("quantityTypes", []) and row.get("quantityCorrect") is True for row in rows)}
            for label in ("exact_target", "ceiling", "selected_count", "proposal_count")},
        "latencyMs": {"p50": percentile([row["latencyMs"] for row in rows], .5),
                      "p95": percentile([row["latencyMs"] for row in rows], .95)},
        "errorCategories": dict(errors),
        "tokenUsage": {"measuredTurns": len(usage), "unknownTurns": total - len(usage),
                       "inputTokens": sum(row["inputTokens"] for row in usage) if usage else None,
                       "outputTokens": sum(row["outputTokens"] for row in usage) if usage else None,
                       "currencyCost": None}}


async def evaluate_conversations(scenarios, *, mode="replay", live=False, model=None,
                                timeout=3.0, concurrency=1, repeat=1, caller=None, real_recommender=False,
                                parser_protocol="legacy", max_output_tokens=DEFAULT_MAX_OUTPUT_TOKENS):
    validate_output_budget(max_output_tokens)
    if mode not in {"replay", "isolated"}:
        raise ValueError("mode must be replay or isolated")
    if concurrency not in {1, 2}:
        raise ValueError("concurrency must be 1 or 2")
    if not math.isfinite(timeout) or timeout <= 0 or repeat < 1:
        raise ValueError("invalid timeout or repeat")
    if mode == "replay" and (not 1 <= timeout <= 8 or int(timeout) != timeout):
        raise ValueError("replay timeout must match production: integer seconds from 1 to 8")
    if real_recommender and (not live or mode != "replay"):
        raise ValueError("real_recommender requires live replay")
    if parser_protocol not in {"legacy", "typed", "typed_repair"} or (parser_protocol != "legacy" and mode != "replay"):
        raise ValueError("typed protocol requires replay mode")
    selected_scenarios = scenarios
    skipped = []
    scenarios = []
    for scenario in selected_scenarios:
        required = scenario.get("requiresCapability", [])
        required = [required] if isinstance(required, str) else required
        missing = set(required) - SUPPORTED_CAPABILITIES
        if missing:
            skipped.append({"id": scenario["id"], "reason": "unsupported_capability", "capabilities": sorted(missing)})
        else:
            scenarios.append(scenario)
    if live and caller is None:
        from gmagent.runtime_policy import global_mock_requested
        from gmagent.structured_llm import run_structured_skill
        if global_mock_requested():
            raise ValueError("--live requires mock LLM disabled; existing environment is not overridden")
        caller = run_structured_skill
    # Include the complete domain, not a hand-maintained subset that can omit
    # a newly extracted compiler helper. Host/UI fingerprints are evidence too;
    # hashing them does not imply this runner actually exercised browser/IM I/O.
    source_paths = sorted(set([Path(__file__), ROOT / "scripts/evaluate_participant_operations.py",
        ROOT / "scripts/participant_gold_revision.py",
        ROOT / "scripts/participant_raw_proposal_metrics.py",
        *sorted((ROOT / "gmagent/group_formation").glob("*.py")),
        *sorted((ROOT / "gmagent/scenarios").glob("*.py")),
        *(ROOT / path for path in ("gmagent/core_service.py", "gmagent/async_processing.py",
          "gmagent/api.py", "gmagent/integration_schema.py", "gmagent/integration_store.py",
          "gmagent/postgres_store.py", "gmagent/structured_llm.py", "web/chat-simulator.js",
          "web/chat-simulator.css", "web/chat-simulator.html"))]))
    if real_recommender:
        source_paths.append(ROOT / "scripts/participant_conversation_live_recommender.py")
    source_hashes = {str(path.relative_to(ROOT)): fingerprint(path.read_bytes()) for path in source_paths}
    started = time.perf_counter()
    if mode == "isolated":
        cases = []
        lookup = {}
        for scenario in scenarios:
            for index, turn in enumerate(scenario["turns"], 1):
                case = {key: value for key, value in scenario.items() if key != "turns"}
                case.update(turn)
                case["draftOverrides"] = {**scenario.get("draftOverrides", {}), **turn.get("draftOverrides", {})}
                case["id"] = f"{scenario['id']}:{index}"
                case.setdefault("category", "uncategorized")
                lookup[case["id"]] = (scenario["id"], index, "offlineOutput" in turn)
                cases.append(case)
        result = await evaluate_cases(cases, live=live, model=model, timeout=timeout, repeat=repeat,
                                      max_output_tokens=max_output_tokens, caller=caller)
        rows = result["cases"]
        for row in rows:
            scenario_id, index, fixture_present = lookup[row["id"]]
            row.update(scenarioId=scenario_id, turn=index, semanticRequested=True,
                       routeCorrect=None, quantityCorrect=None, stateEvaluation=False,
                       errors=[row["errorCategory"]] if row.get("errorCategory") else [])
            row["overEdit"] = any(m.get("expected") == "unchanged" and m["field"] in MUTATION_FIELDS
                                  for m in row.get("mismatches", []))
            if not live and not fixture_present:
                row["passed"] = False
                row["errors"].append("semantic_unavailable")
            row.update(operationPassed=row["passed"], statePassed=None, routePassed=None, upstreamContaminated=False)
    else:
        semaphore = asyncio.Semaphore(concurrency)

        async def run(scenario, repetition):
            async with semaphore:
                return await _replay_scenario(scenario, live=live, caller=caller, repeat=repetition,
                                              real_recommender=real_recommender, model=model)

        environment = {"GM_GROUP_PROVISIONING_MODE": "mock", "GM_AGENT_ENVIRONMENT": "development",
                       "GM_PARTICIPANT_CONTINUATION_TIMEOUT_SECONDS": str(int(timeout)),
                       "GM_PARTICIPANT_OPERATION_PROTOCOL": parser_protocol,
                       "GM_PARTICIPANT_OPERATION_MAX_OUTPUT_TOKENS": str(max_output_tokens)}
        if model:
            environment["GM_GROUP_FORMATION_LLM_MODEL"] = model
        # This scope exclusively substitutes the provider; offline cannot escape
        # into a real call. ContextVar keeps concurrent scenario payloads separate.
        with patch.dict(os.environ, environment), patch(
                "gmagent.group_formation.participants.run_structured_skill", _provider_dispatch):
            grouped = await asyncio.gather(*(run(scenario, repetition) for repetition in range(1, repeat + 1)
                                             for scenario in scenarios))
        rows = [row for group in grouped for row in group]
    unchanged = all(source_hashes[str(path.relative_to(ROOT))] == fingerprint(path.read_bytes()) for path in source_paths)
    summary = summarize(rows, live=live, mode=mode)
    from gmagent.group_formation.participant_decision_diagnostics import summarize_decisions
    decision_diagnostics = summarize_decisions(rows, scenarios)
    # Supplemental diagnostics only: preserve existing workflow/state scoring.
    # A repaired success must not be counted as valid raw model JSON.
    measured = [row for row in rows if row.get("rawSchemaValid") is not None]
    repaired = [row for row in rows if row.get("formatRepairs")]
    summary.update(rawSchemaMeasuredTurns=len(measured),
                   rawSchemaValidTurns=sum(row["rawSchemaValid"] is True for row in measured),
                   formatRepairedTurns=len(repaired),
                   formatRepairedPassedTurns=sum(row["passed"] for row in repaired))
    attempts = [a for row in rows for a in row.get("semanticAttemptRecords", [])]
    summary.update(semanticAttempts=len(attempts), semanticRereadTurns=sum(row.get("semanticAttemptCount", 0) > 1 for row in rows),
        firstPassRawSchemaValidTurns=sum(row.get("firstPassRawSchemaValid") is True for row in rows),
        firstPassRawSchemaMeasuredTurns=sum(row.get("firstPassRawSchemaValid") is not None for row in rows))
    provider_records = attempts if mode == "replay" else rows
    summary["providerOutputTruncation"] = {
        "measuredCalls": sum(a.get("providerOutputTruncated") is not None for a in provider_records),
        "truncatedCalls": sum(a.get("providerOutputTruncated") is True for a in provider_records),
        "unknownCalledAttempts": sum(bool(a.get("llmCalled")) and a.get("providerOutputTruncated") is None for a in provider_records),
        "reportClippedOutputs": sum(a.get("rawOutputTruncated") is True for a in provider_records)}
    summary["tokenUsage"].update(
        notCalledTurns=sum(not row.get("llmCalled") for row in rows),
        unknownCalledTurns=sum(bool(row.get("llmCalled")) and not row.get("usageAvailable") for row in rows))
    summary["executionValidation"] = summarize_execution_validation(rows)
    for row in rows:
        row["rawProposalDiagnostics"] = diagnose_turn(row, protocol=parser_protocol)
    summary["rawProposalQuality"] = summarize_raw_proposals(rows, protocol=parser_protocol, live=live)
    return {"schemaVersion": "participant-conversations-evaluation/1", "mode": mode,
        "providerMode": "live" if live else "offline", "evaluatedAt": datetime.now(timezone.utc).isoformat(),
        "productionReadinessEvidence": False, "passed": bool(rows) and all(row["passed"] for row in rows) and unchanged,
        "decisionDiagnostics": decision_diagnostics,
        "legacyStrictPassed": bool(rows) and all(row.get("legacyStrictPassed", row["passed"]) for row in rows) and unchanged,
        "blockAppendCompatibilityPassed": bool(rows) and all(row.get("blockAppendCompatibilityPassed", row["passed"]) for row in rows) and unchanged,
        "elapsedSeconds": round(time.perf_counter() - started, 3),
        "experiment": {"selectedScenariosSha256": fingerprint(scenarios), "sourceSha256": source_hashes,
                       "sourceUnchangedAtEnd": unchanged},
        "configuration": {"timeoutSeconds": timeout, "maxOutputTokens": max_output_tokens, "retryLimit": 0,
                          "parserProtocol": parser_protocol,
                          "concurrency": concurrency if mode == "replay" else 1, "repeat": repeat,
                          "model": model, "realRecommender": real_recommender,
                          "database": "per-scenario temporary SQLite; deleted at end"},
        "scoring": {"blockAppendCompatibility": "supplemental-explicit-opt-in-grounded-append-only/1",
                    "baselineComparableMetrics": "primary metrics and legacyStrict* preserve the original seven-field clarification metadata allowance",
                    "primaryMetrics": "pendingRequirements changes execution gates and remains a strict read-only-oracle violation; blockAppendCompatibility* is diagnostic only, not acceptance",
                    "recommendationQuantity": "proposalCounts is checked in stateExpected; maxRecommendations is not added to the operation mutation allowlist"},
        "summary": summary, "turns": rows, "skippedScenarios": skipped,
        "scenarios": [{"id": scenario["id"], "category": scenario.get("category"), "turnCount": len(scenario["turns"]),
                       "passed": all(row["passed"] for row in rows if row["scenarioId"] == scenario["id"]),
                       "legacyStrictPassed": all(row.get("legacyStrictPassed", row["passed"]) for row in rows if row["scenarioId"] == scenario["id"]),
                       "blockAppendCompatibilityPassed": all(row.get("blockAppendCompatibilityPassed", row["passed"]) for row in rows if row["scenarioId"] == scenario["id"]),
                       "firstFailureTurn": next((row["turn"] for row in rows if row["scenarioId"] == scenario["id"] and not row["passed"]), None),
                       "failedTurns": [row["turn"] for row in rows if row["scenarioId"] == scenario["id"] and not row["passed"]]}
                      for scenario in scenarios],
        "limitations": ["Synthetic development corpus, not blind acceptance or proof of production safety.",
            "Replay uses actual prior outputs; isolated mode uses independent supplied fixture snapshots.",
            "Offline structured outputs are curated fixtures, never natural-language accuracy evidence.",
            ("Small parser plus explicitly enabled real read-only recommender; separate recommendationRecords retain its calls."
             if real_recommender else "Only the small operation parser may call a live model; recommendation ranking/catalog are deterministic stubs."),
            "No user database, full core/gateway, generic intent LLM, outbox delivery, actual IM group or invitations.",
            "Replay uses actual ScenarioModule precheck/refine/handle and domain service; legacy Agent-only claims are reported but not executed.",
            "Registration is an in-memory stub; mock creation tests authorization/state, not an IM adapter.",
            "Count-only and policy guarantees are measured separately; over-edit includes extra fields on allowed mutations.",
            "Provider usage only; missing usage is unknown and no cost is estimated."]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES)
    parser.add_argument("--mode", choices=("replay", "isolated"), default="replay")
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--real-recommender", action="store_true", help="live replay only; read-only real Agent recommendation diagnostics")
    parser.add_argument("--parser-protocol", choices=("legacy", "typed", "typed_repair"), default="legacy")
    parser.add_argument("--env-file", type=Path)
    parser.add_argument("--model")
    parser.add_argument("--timeout", type=positive_float, default=3)
    parser.add_argument("--max-output-tokens", type=positive_int, default=DEFAULT_MAX_OUTPUT_TOKENS,
                        help="parser output budget, 128-1024 (default 1024); 256 reproduces the historical budget")
    parser.add_argument("--concurrency", type=int, choices=(1, 2), default=1)
    parser.add_argument("--repeat", type=positive_int, default=1)
    parser.add_argument("--limit", type=positive_int)
    parser.add_argument("--scenario-ids", nargs="+")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    if args.env_file and not args.live:
        parser.error("--env-file requires --live")
    if args.env_file:
        from dotenv import load_dotenv
        load_dotenv(args.env_file, override=False)
    ids = [part for item in args.scenario_ids or [] for part in item.split(",") if part]
    try:
        dataset, scenarios = load_scenarios(args.cases, limit=args.limit, scenario_ids=ids)
        report = asyncio.run(evaluate_conversations(scenarios, mode=args.mode, live=args.live,
            model=args.model, timeout=args.timeout, concurrency=args.concurrency, repeat=args.repeat,
            real_recommender=args.real_recommender, parser_protocol=args.parser_protocol,
            max_output_tokens=args.max_output_tokens))
    except ValueError as exc:
        parser.error(str(exc))
    report["dataset"] = {"sha256": fingerprint(args.cases.read_bytes()),
        "version": dataset.get("datasetVersion"), "provenance": dataset.get("provenance"),
        "fullScenarioCount": len(dataset["scenarios"]), "selectedScenarioCount": len(scenarios)}
    if dataset.get("goldRevision"):
        report["dataset"]["goldRevision"] = dataset["goldRevision"]
    serialized = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(serialized + "\n", encoding="utf-8")
        print(json.dumps({"output": str(args.output.resolve()), "passed": report["passed"],
                          "summary": report["summary"]}, ensure_ascii=False))
    else:
        print(serialized)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
