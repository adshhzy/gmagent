"""Validate the internal consistency of the GM Agent golden evaluation set.

This is intentionally a structural validator, not a model scorer. It keeps the
golden labels and outcome-first evaluation contracts trustworthy.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parent
LEVELS = ("easy", "medium", "hard", "extreme")
REQUIRED_CASE_FIELDS = {
    "schema_version",
    "id",
    "difficulty",
    "title",
    "tracks",
    "messages",
    "message_expectations",
    "checkpoints",
    "final_expectation",
    "score_weights",
}
REQUIRED_TASK_FIELDS = {
    "owner",
    "participants",
    "deadline",
    "constraints",
    "dependencies",
    "risks",
    "acceptance_criteria",
    "evidence_message_ids",
}
CONTRACT_PATH = ROOT / "evaluation_contracts.json"


def validate_case(path: Path) -> list[str]:
    errors: list[str] = []
    try:
        data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return [f"{path}: invalid JSON: {exc}"]

    missing = REQUIRED_CASE_FIELDS - data.keys()
    if missing:
        errors.append(f"{path}: missing required fields: {sorted(missing)}")
        return errors

    if data["difficulty"] != path.parent.name:
        errors.append(f"{path}: difficulty does not match its directory")

    track_keys = [track.get("track_key") for track in data["tracks"]]
    if not all(track_keys) or len(track_keys) != len(set(track_keys)):
        errors.append(f"{path}: track_key values must be non-empty and unique")
    track_set = set(track_keys)

    message_ids = [message.get("id") for message in data["messages"]]
    if not all(message_ids) or len(message_ids) != len(set(message_ids)):
        errors.append(f"{path}: message IDs must be non-empty and unique")
    message_set = set(message_ids)

    for track in data["tracks"]:
        final_task = track.get("final_task") or {}
        missing_task_fields = REQUIRED_TASK_FIELDS - final_task.keys()
        if missing_task_fields:
            errors.append(
                f"{path}: track {track.get('track_key')} is missing task fields: "
                f"{sorted(missing_task_fields)}"
            )
        unknown_evidence = set(final_task.get("evidence_message_ids", [])) - message_set
        if unknown_evidence:
            errors.append(
                f"{path}: track {track.get('track_key')} references unknown evidence messages: "
                f"{sorted(unknown_evidence)}"
            )

    expectation_ids = [item.get("message_id") for item in data["message_expectations"]]
    unknown_expectation_ids = set(expectation_ids) - message_set
    if unknown_expectation_ids:
        errors.append(f"{path}: expectations reference unknown messages: {sorted(unknown_expectation_ids)}")
    if len(expectation_ids) != len(set(expectation_ids)):
        errors.append(f"{path}: only one message expectation is allowed per message")

    for item in data["message_expectations"]:
        unknown_tracks = set(item.get("track_keys", [])) - track_set
        if unknown_tracks:
            errors.append(f"{path}: message expectation references unknown tracks: {sorted(unknown_tracks)}")

    for checkpoint in data["checkpoints"]:
        after_message = checkpoint.get("after_message_id")
        if after_message not in message_set:
            errors.append(f"{path}: checkpoint references unknown message: {after_message}")
        for state in checkpoint.get("track_states", []):
            track_key = state.get("track_key")
            if track_key not in track_set:
                errors.append(f"{path}: checkpoint references unknown track: {track_key}")
            target_key = state.get("target_task_key")
            if target_key and target_key not in track_set:
                errors.append(f"{path}: checkpoint has unknown target_task_key: {target_key}")
        human_action = checkpoint.get("human_action") or {}
        if human_action.get("track_key") and human_action["track_key"] not in track_set:
            errors.append(f"{path}: human action references unknown track: {human_action['track_key']}")
        agent_action = checkpoint.get("agent_action") or {}
        if agent_action.get("track_key") and agent_action["track_key"] not in track_set:
            errors.append(f"{path}: agent action references unknown track: {agent_action['track_key']}")
        if agent_action and "human_confirmation_required" not in agent_action:
            errors.append(f"{path}: agent action must declare human_confirmation_required")

    final = data["final_expectation"]
    for key in ("formal_task_keys", "pending_track_keys", "ignored_track_keys"):
        unknown_tracks = set(final.get(key, [])) - track_set
        if unknown_tracks:
            errors.append(f"{path}: final {key} has unknown tracks: {sorted(unknown_tracks)}")
    for action in final.get("agent_actions", []):
        if action.get("track_key") not in track_set:
            errors.append(f"{path}: final agent action references unknown track: {action.get('track_key')}")

    weights = data["score_weights"]
    if sum(weights.values()) != 100:
        errors.append(f"{path}: score weights must total 100, got {sum(weights.values())}")

    return errors


def validate_contracts(cases: list[Path]) -> list[str]:
    errors: list[str] = []
    try:
        contracts = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError) as exc:
        return [f"{CONTRACT_PATH}: invalid or missing evaluation contracts: {exc}"]

    weights = contracts.get("weights") or {}
    if sum(weights.values()) != 100:
        errors.append(f"{CONTRACT_PATH}: outcome-first weights must total 100")

    case_data = {
        data["id"]: data
        for path in cases
        for data in [json.loads(path.read_text(encoding="utf-8"))]
    }
    unknown_cases = set((contracts.get("cases") or {}).keys()) - case_data.keys()
    if unknown_cases:
        errors.append(f"{CONTRACT_PATH}: contracts reference unknown cases: {sorted(unknown_cases)}")

    for case_id, contract in (contracts.get("cases") or {}).items():
        messages = [item.get("id") for item in case_data[case_id].get("messages") or []]
        message_index = {message_id: index for index, message_id in enumerate(messages)}
        opportunity_ids: set[str] = set()
        for opportunity in contract.get("opportunity_windows") or []:
            opportunity_id = opportunity.get("id")
            if not opportunity_id or opportunity_id in opportunity_ids:
                errors.append(f"{CONTRACT_PATH}: {case_id} has duplicate or empty opportunity ID")
            opportunity_ids.add(opportunity_id)
            earliest = opportunity.get("earliest_after")
            latest = opportunity.get("latest_after")
            if earliest not in message_index or latest not in message_index:
                errors.append(
                    f"{CONTRACT_PATH}: {case_id}/{opportunity_id} references unknown window messages"
                )
                continue
            if message_index[earliest] > message_index[latest]:
                errors.append(
                    f"{CONTRACT_PATH}: {case_id}/{opportunity_id} has a reversed window"
                )
            if not opportunity.get("acceptable_actions"):
                errors.append(
                    f"{CONTRACT_PATH}: {case_id}/{opportunity_id} needs acceptable_actions"
                )
    return errors


def main() -> int:
    errors: list[str] = []
    cases: list[Path] = []
    for level in LEVELS:
        cases.extend(sorted((ROOT / level).glob("*.json")))

    for case_path in cases:
        errors.extend(validate_case(case_path))
    errors.extend(validate_contracts(cases))

    if errors:
        print("Golden set validation failed:")
        print("\n".join(f"- {error}" for error in errors))
        return 1

    by_level = {level: len(list((ROOT / level).glob("*.json"))) for level in LEVELS}
    print(f"Golden set valid: {len(cases)} cases ({by_level})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
