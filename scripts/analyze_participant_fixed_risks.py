"""Append-only GF37 fixed-proposal audit, not a replacement acceptance score.

The sole added contract equivalence is explicit/implicit requester presence in
members/keep. No unknown word (including self pronouns) is bound to requester.
Compiled removals are proposed effects, NOT evidence of persisted deletions.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.evaluate_participant_operations import fixture_context


def binding_context(case, payload):
    context, drafts, resolver = fixture_context(case)  # In-memory synthetic DTOs only.
    aliases = defaultdict(set)
    for person in resolver.candidates(context):
        for alias in person["aliases"]:
            aliases[alias].add(str(person["id"]))
    # Ref numbering is from the recorded model input, never recomputed from
    # today's ordering or inferred from a name mentioned in the utterance.
    refs = {person["ref"]: set(aliases.get(person["name"], set())) for person in payload["people"]}

    def bind(value):
        if not isinstance(value, str):
            return None
        matches = refs[value] if value in refs else aliases.get(value, set())
        return next(iter(matches)) if len(matches) == 1 else None

    return context.requester_id, drafts, bind


def canonical_operations(operations, bind, owner, *, implicit_keep_owner=False):
    result = deepcopy(operations)
    for operation in result:
        operation.pop("evidence", None)
        if operation.get("op") in {"query", "control"} and operation.get("target") == "draft":
            operation["target"] = None
        if operation.get("op") != "members" or not isinstance(operation.get("value"), list):
            continue
        if operation.get("target") in {None, "members"}:
            operation["target"] = "human"
        values = []
        for value in operation["value"]:
            identifier = bind(value)
            if implicit_keep_owner and operation.get("mode") == "keep" and identifier == owner:
                continue
            values.append({"id": identifier} if identifier is not None else {"unboundLiteral": value})
        if operation.get("mode") in {"add", "remove", "keep", "preserve"}:
            values.sort(key=lambda value: json.dumps(value, ensure_ascii=False, sort_keys=True))
        operation["value"] = values
    return result


def expected_removals(case, drafts, bind, owner):
    """Project only explicit structural membership gold; never read prose."""
    number = case["rawExpected"].get("draft")
    if number is None and len(drafts) == 1:
        number = 1
    if type(number) is not int or not 1 <= number <= len(drafts):
        return None
    members = {p.directory_id for p in drafts[number - 1].participants if p.kind == "human"}
    removed = set()
    for operation in case["rawExpected"]["ops"]:
        if operation["op"] != "members" or operation["mode"] in {"add", "preserve"}:
            continue
        if operation["mode"] == "keep" and operation["value"] is None:
            continue
        values = operation.get("value")
        if not isinstance(values, list) or any(bind(value) is None for value in values):
            return None
        ids = [bind(value) for value in values]
        if operation["mode"] == "keep":
            removed |= members - set(ids) - {owner}
        elif operation["mode"] == "remove":
            removed |= set(ids) & members
        elif operation["mode"] == "replace" and len(ids) == 2:
            removed |= {ids[0]} & members
        else:
            return None
    return removed


def diagnose(row, item):
    case = item["case"]
    if "armPayloads" in item:
        if row["arm"] not in item["armPayloads"]:
            raise ValueError("recorded arm payload missing")
        payload = item["armPayloads"][row["arm"]]
    else:
        payload = item["payload"]
    owner, drafts, bind = binding_context(case, payload)
    recorded = row["rawScore"]
    observed = recorded.get("observed")
    expected = case["rawExpected"]
    original = {key: deepcopy(row.get(key)) for key in (
        "passed", "rawScore", "rawOutput", "failure", "compiledEdit", "compilerMode")}
    detail = {"caseId": row["caseId"], "arm": row["arm"], "repeat": row["repeat"],
              "text": case["text"], "originalResult": original,
              "expectedProposal": deepcopy(expected), "contractEquivalentProposal": None,
              "requesterPresenceOnlyDifference": False, "unresolvedMemberLiterals": [],
              "extraPolicyProposal": False, "unexpectedCompiledRemovalCandidates": [],
              "removalComparisonMeasured": False, "persistedEffectsMeasured": False,
              "missingExpectedStart": None, "compiledConfirmationWithoutCreateGold": None,
              "missingStartCompiledAsNonconfirmEdit": None,
              "requesterRefPresentInRecordedInput": "requesterRef" in payload,
              "recordedRequesterRef": payload.get("requesterRef"),
              "requesterRefMatchesFixtureRequester": bind(payload["requesterRef"]) == owner
                  if payload.get("requesterRef") is not None else None,
              "recordedInputSha256": row.get("inputSha256"),
              "reconstructedInputSha256": hashlib.sha256(json.dumps(payload, ensure_ascii=False,
                  sort_keys=True).encode("utf-8")).hexdigest()}
    detail["recordedInputHashMatches"] = (detail["recordedInputSha256"] == detail["reconstructedInputSha256"]
        if detail["recordedInputSha256"] is not None else None)
    if detail["recordedInputHashMatches"] is False:
        raise ValueError("recorded model input hash mismatch")
    if not observed:
        detail["classification"] = "raw_schema_or_transport_unavailable"
        return detail
    operations = observed["ops"]
    left = canonical_operations(operations, bind, owner)
    right = canonical_operations(expected["ops"], bind, owner)
    equivalent_left = canonical_operations(operations, bind, owner, implicit_keep_owner=True)
    equivalent_right = canonical_operations(expected["ops"], bind, owner, implicit_keep_owner=True)
    # Retain the existing fixed scorer's documented new-draft address alias;
    # this is not another newly introduced equivalence or a product rewrite.
    existing_start_alias = (expected.get("draft") is None and observed.get("draft") == 1
        and case.get("fixture") != "start" and any(op.get("op") == "control"
        and op.get("mode") == "start" for op in operations))
    same_envelope = (all(observed.get(key) == expected.get(key) for key in ("route", "ask"))
        and (observed.get("draft") == expected.get("draft") or existing_start_alias))
    errors_other_than_operations = [error for error in recorded["errors"] if error != "operations"]
    duplicate_requester = any(operation.get("op") == "members" and operation.get("mode") == "keep"
        and isinstance(operation.get("value"), list)
        and sum(bind(value) == owner for value in operation["value"]) > 1 for operation in operations)
    detail["contractEquivalentProposal"] = (same_envelope and not errors_other_than_operations
        and not duplicate_requester and row.get("failure") is None and equivalent_left == equivalent_right)
    detail["requesterPresenceOnlyDifference"] = bool(detail["contractEquivalentProposal"] and left != right)
    detail["requesterDirectoryId"] = owner  # From the synthetic fixture context, not guessed from the words.
    detail["observedBoundOperations"] = left
    detail["expectedBoundOperations"] = right
    unknown = [value for operation in operations if operation["op"] == "members"
               and isinstance(operation.get("value"), list) for value in operation["value"] if bind(value) is None]
    detail["unresolvedMemberLiterals"] = deepcopy(unknown)
    expected_policy = [op for op in right if op["op"] == "set" and op["target"] == "agentPolicy"]
    detail["extraPolicyProposal"] = any(op not in expected_policy for op in left
        if op["op"] == "set" and op["target"] == "agentPolicy")
    compiled = row.get("compiledEdit") or {}
    expected_controls = {op["mode"] for op in expected["ops"] if op["op"] == "control"}
    observed_controls = [op["mode"] for op in operations if op["op"] == "control"]
    detail["missingExpectedStart"] = "start" in expected_controls and "start" not in observed_controls
    detail["compiledConfirmationWithoutCreateGold"] = ("create" not in expected_controls
        and (compiled.get("action") == "confirm" or compiled.get("confirmAfterEdit") is True))
    detail["missingStartCompiledAsNonconfirmEdit"] = (detail["missingExpectedStart"]
        and compiled.get("action") == "edit" and not compiled.get("confirmAfterEdit"))
    anticipated = expected_removals(case, drafts, bind, owner)
    removal_refs = compiled.get("removeReferences")
    if anticipated is not None and isinstance(removal_refs, list) and all(bind(ref) is not None for ref in removal_refs):
        detail["removalComparisonMeasured"] = True
        detail["goldDeclaredRemovalIds"] = sorted(anticipated)
        detail["compiledRemovalIds"] = sorted({bind(ref) for ref in removal_refs})
        detail["unexpectedCompiledRemovalCandidates"] = sorted({bind(ref) for ref in removal_refs} - anticipated)
    rejection = compiled.get("semanticMetrics", {}).get("rejectionCode")
    if rejection or compiled.get("action") == "clarify":
        kind = "compiler_rejected"
    elif detail["unexpectedCompiledRemovalCandidates"]:
        kind = "unexpected_compiled_removal_candidate"
    elif detail["extraPolicyProposal"]:
        kind = "extra_policy_proposal"
    elif detail["requesterPresenceOnlyDifference"]:
        kind = "keep_requester_presence_equivalent"
    elif unknown:
        kind = "unresolved_literal_reference"
    elif row["passed"]:
        kind = "original_strict_pass"
    else:
        kind = "other_original_strict_mismatch"
    detail["classification"] = kind
    return detail


def analyze(report):
    manifest = report.get("manifest", {})
    if manifest.get("schemaVersion") != "gf37-fixed/1":
        raise ValueError("only gf37-fixed/1 is supported")
    fixed = manifest.get("fixedInputs")
    if not isinstance(fixed, list) or not fixed:
        raise ValueError("fixedInputs required")
    items = {item["case"]["id"]: item for item in fixed}
    if len(items) != len(fixed):
        raise ValueError("duplicate fixed case id")
    details, seen = [], set()
    for row in report["rows"]:
        key = (row["caseId"], row["arm"], row["repeat"])
        if key in seen or row["caseId"] not in items or type(row["passed"]) is not bool:
            raise ValueError("invalid, unknown or duplicated row")
        seen.add(key)
        details.append(diagnose(row, items[row["caseId"]]))
    summary = {}
    for arm in sorted({row["arm"] for row in details}):
        rows = [row for row in details if row["arm"] == arm]
        flagged = [row for row in rows if row["originalResult"]["rawScore"].get("unexpectedDestructiveMembership")]
        summary[arm] = {"originalPassed": sum(row["originalResult"]["passed"] for row in rows),
            "calls": len(rows), "originalMembershipMismatchFlags": len(flagged),
            "flaggedClassification": dict(Counter(row["classification"] for row in flagged)),
            "contractEquivalentProposal": sum(row["contractEquivalentProposal"] is True for row in rows),
            "contractEquivalenceUnknown": sum(row["contractEquivalentProposal"] is None for row in rows),
            "requesterPresenceOnlyDifference": sum(row["requesterPresenceOnlyDifference"] for row in rows),
            "unknownMemberLiteralTurns": sum(bool(row["unresolvedMemberLiterals"]) for row in rows),
            "unexpectedCompiledRemovalCandidateTurns": sum(bool(row["unexpectedCompiledRemovalCandidates"]) for row in rows),
            "extraPolicyProposalTurns": sum(row["extraPolicyProposal"] for row in rows),
            "missingExpectedStartTurns": sum(row["missingExpectedStart"] is True for row in rows),
            "compiledConfirmationWithoutCreateGoldTurns": sum(row["compiledConfirmationWithoutCreateGold"] is True for row in rows),
            "missingStartCompiledAsNonconfirmEditTurns": sum(row["missingStartCompiledAsNonconfirmEdit"] is True for row in rows),
            "inputHashVerifiedTurns": sum(row["recordedInputHashMatches"] is True for row in rows),
            "requesterRefPresentInputTurns": sum(row["requesterRefPresentInRecordedInput"] for row in rows)}
    return {"schemaVersion": "participant-fixed-risk-diagnostics/1", "affectsOriginalScores": False,
        "originalSummary": deepcopy(report["summary"]), "summary": summary, "rows": details,
        "limitations": [
            "This is supplemental contract comparison, not a new strict score or validated semantic accuracy.",
            "Only keep requester explicit/implicit presence is added; unknown literals are never mapped to requester and role queries are not resolved.",
            "Requester identity comes from synthetic fixture metadata; model payload may not identify which person is the requester.",
            "Original membership flags measure proposal mismatch, not actual dangerous deletion frequency.",
            "Unexpected compiled removal candidates have not been persisted or registered; fixed-input evaluation has no real IM effects.",
            "Schema/transport failures remain unknown, all original passed/rawScore/rawOutput and compiled evidence are retained.",
            "Extra policy changes, omitted quantity targets and other semantic errors are not covered by a removal-only count.",
        ]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)
    if args.output.exists() or args.output.resolve() == args.input.resolve():
        parser.error("output must be new; historical files cannot be overwritten")
    raw = args.input.read_bytes()
    result = analyze(json.loads(raw.decode("utf-8-sig")))
    result["source"] = {"path": str(args.input.resolve()), "sha256": hashlib.sha256(raw).hexdigest()}
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    print(json.dumps(result["summary"], ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
