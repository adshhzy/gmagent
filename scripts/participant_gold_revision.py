"""Load explicitly reviewed gold revisions without mutating frozen source data.

Revisions cannot replace utterances, initial state, scenario order, or baselines.
Offline proposal corrections have a separate reviewed ledger, never an implicit
rewrite derived from the expected answer or from current implementation output.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re


REVISION_SCHEMA = "participant-gold-revision/1"
GOLD_FIELDS = frozenset({"expected", "stateExpected", "routeExpected", "expectedReaction",
                         "allowClarificationMetadata", "allowPendingRequirementAppend"})
DATA_SCHEMAS = {"participant-conversations-eval/1": "scenarios",
                "participant-operations-eval/1": "cases"}


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def verify_base_bytes(base_raw, revision):
    """Validate pinned bytes, allowing only explicitly pinned CRLF/LF parity."""
    expected_raw = revision.get("baseSha256")
    expected_lf = revision.get("baseLfSha256")
    if not isinstance(expected_raw, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_raw):
        raise ValueError("gold base requires a valid original byte hash")
    actual_raw = sha256(base_raw)
    actual_lf = sha256(base_raw.replace(b"\r\n", b"\n"))
    if "baseLfSha256" in revision:
        if not isinstance(expected_lf, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_lf):
            raise ValueError("gold base requires a valid explicit LF hash")
        # A supplied content pin must validate even when raw bytes match.
        if actual_lf != expected_lf:
            raise ValueError("gold base LF hash changed; review a new revision")
    if actual_raw != expected_raw and expected_lf is None:
        raise ValueError("gold base hash changed; review a new revision")
    return {"baseSha256": actual_raw, "baseLfSha256": actual_lf,
            "expectedBaseSha256": expected_raw, "expectedBaseLfSha256": expected_lf,
            "baseHashMatch": "raw" if actual_raw == expected_raw else "crlf_to_lf"}


def gold_fields(item):
    return {key: deepcopy(value) for key, value in item.items() if key in GOLD_FIELDS}


def load_gold_dataset(path):
    """Fail closed on stale, unreviewed, duplicate or out-of-scope corrections."""
    path = Path(path)
    raw = path.read_bytes()
    revision = json.loads(raw.decode("utf-8-sig"))
    if revision.get("schemaVersion") != REVISION_SCHEMA:
        return revision
    if not isinstance(revision.get("datasetVersion"), str) or not revision["datasetVersion"]:
        raise ValueError("gold revision requires a new datasetVersion")
    review = revision.get("review", {})
    if (review.get("status") != "reviewed" or not review.get("authority")
            or not review.get("principles") or not review.get("date")):
        raise ValueError("gold revision requires explicit review provenance")
    base_name = revision.get("baseFile")
    if (not isinstance(base_name, str) or not base_name.endswith(".json")
            or "/" in base_name or "\\" in base_name or ":" in base_name
            or base_name in {".", ".."}):
        raise ValueError("gold base must be a sibling JSON file")
    base = path.parent / base_name
    if base.resolve().parent != path.resolve().parent:
        raise ValueError("gold base must remain in the corpus directory")
    base_raw = base.read_bytes()
    base_hashes = verify_base_bytes(base_raw, revision)
    payload = json.loads(base_raw.decode("utf-8-sig"))
    collection = DATA_SCHEMAS.get(payload.get("schemaVersion"))
    if not collection:
        raise ValueError("gold revisions cannot chain or use unsupported base schemas")
    if payload.get("split") != "development" or not str(payload.get("provenance", "")).startswith("synthetic_"):
        raise ValueError("gold review supports public synthetic development data only")
    entries = payload.get(collection, [])
    by_id = {item["id"]: item for item in entries}
    if len(by_id) != len(entries):
        raise ValueError("duplicate source IDs")
    changes = revision.get("changes")
    fixture_changes = revision.get("fixtureCorrections", [])
    if (not isinstance(changes, list) or not isinstance(fixture_changes, list)
            or not (changes or fixture_changes)):
        raise ValueError("gold revision must contain reviewed changes")
    seen = set()
    for change in changes:
        identity = change.get("id")
        turn = change.get("turn")
        if identity not in by_id:
            raise ValueError("unknown gold revision target")
        if collection == "scenarios":
            if type(turn) is not int or not 1 <= turn <= len(by_id[identity]["turns"]):
                raise ValueError("gold turn must be a valid one-based integer")
            target = by_id[identity]["turns"][turn - 1]
        else:
            if turn is not None:
                raise ValueError("single-turn gold revision cannot specify turn")
            target = by_id[identity]
        key = (identity, turn)
        if key in seen:
            raise ValueError("duplicate gold revision target")
        seen.add(key)
        if not change.get("reason") or change.get("category") not in {
                "annotation_error", "contract_alignment", "downstream_state_alignment"}:
            raise ValueError("gold correction requires reason and classification")
        before, after = change.get("before"), change.get("after")
        if not isinstance(before, dict) or before != gold_fields(target):
            raise ValueError("old oracle does not match reviewed before snapshot")
        if (not isinstance(after, dict) or set(after) - GOLD_FIELDS or "expected" not in after
                or after == before):
            raise ValueError("gold correction must change only declared oracle fields")
        expected = after["expected"]
        if (not isinstance(expected, dict) or not (expected.get("action") or expected.get("actions"))
                or type(expected.get("mutationAllowed")) is not bool):
            raise ValueError("revised oracle requires action and explicit mutation boundary")
        for field in ("allowClarificationMetadata", "allowPendingRequirementAppend"):
            if field in after and type(after[field]) is not bool:
                raise ValueError("gold mutation opt-ins must be boolean")
        if after.get("allowPendingRequirementAppend"):
            actions = expected.get("actions", [expected.get("action")])
            if (expected["mutationAllowed"] or actions != ["clarify"]
                    or not after.get("allowClarificationMetadata")
                    or "pendingRequirementCount" not in after.get("stateExpected", {})):
                raise ValueError("pending append needs a non-business clarify oracle and explicit pending count")
        for field in GOLD_FIELDS:
            target.pop(field, None)
        target.update(deepcopy(after))
    fixture_seen = set()
    for change in fixture_changes:
        identity, turn = change.get("id"), change.get("turn")
        if identity not in by_id:
            raise ValueError("unknown offline fixture correction target")
        if collection == "scenarios":
            if type(turn) is not int or not 1 <= turn <= len(by_id[identity]["turns"]):
                raise ValueError("invalid offline fixture correction turn")
            target = by_id[identity]["turns"][turn - 1]
        else:
            if turn is not None:
                raise ValueError("single-turn fixture correction cannot specify turn")
            target = by_id[identity]
        key = (identity, turn)
        if key in fixture_seen:
            raise ValueError("duplicate offline fixture correction")
        fixture_seen.add(key)
        if (not change.get("reason") or not change.get("negativeTest")
                or change.get("before") != target.get("offlineOutput")
                or not isinstance(change.get("after"), dict)
                or change["before"] == change["after"]):
            raise ValueError("offline fixture correction requires before/after, reason and retained negative test")
        target["offlineOutput"] = deepcopy(change["after"])
    payload["datasetVersion"] = revision["datasetVersion"]
    payload["goldRevision"] = {"schemaVersion": REVISION_SCHEMA, "file": path.name,
        "sha256": sha256(raw), "baseFile": base_name, **base_hashes,
        "review": deepcopy(review), "changedTargets": len(changes),
        "correctedOfflineFixtures": len(fixture_changes),
        "note": "Oracle revision, not product improvement; frozen source and baseline unchanged."}
    return payload
