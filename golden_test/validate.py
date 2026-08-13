"""Validate the internal consistency of the GM Agent golden evaluation set.

This is intentionally a structural validator, not a model scorer. It keeps the
golden labels and outcome-first evaluation contracts trustworthy.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parent
PROJECT_ROOT = ROOT.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from gmagent.presets import (
    SCENARIO_STYLES,
    resolve_scenario_style,
    scenario_group_member_issues,
)


LEVELS = ("easy", "medium", "hard", "extreme")
DATASET_SPLITS = ("regression", "dev", "held_out")
REALISM_DIMENSIONS = {
    "colloquial_language",
    "social_noise",
    "fragmented_context",
    "interleaved_intents",
    "intent_revision",
    "implicit_tasking",
    "proactive_intervention",
    "single_and_multi_task_mix",
}
PRODUCTION_REQUIRED_DIMENSIONS = {
    "colloquial_language",
    "social_noise",
    "fragmented_context",
}
FINAL_STATES = {
    "merged_into_task",
    "pending_new_intent",
    "pending_task_change",
    "reopened_task_change",
    "ignored",
}
MESSAGE_ROLES = {
    "new_task",
    "update_task",
    "assign_owner",
    "add_constraint",
    "set_deadline",
    "report_progress",
    "raise_risk",
    "ask_help",
    "decision",
    "cancel_task",
    "approval",
    "irrelevant",
}
INTENT_EFFECTS = {
    "new_intent_track",
    "update_intent_track",
    "commit_task",
    "cancel_intent_track",
    "none",
}
REQUIRED_CASE_FIELDS = {
    "schema_version",
    "id",
    "difficulty",
    "dataset_split",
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
MANIFEST_PATH = ROOT / "manifest.json"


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
    if data.get("dataset_split") not in DATASET_SPLITS:
        errors.append(
            f"{path}: dataset_split must be one of {list(DATASET_SPLITS)}, "
            f"got {data.get('dataset_split')!r}"
        )
    if data.get("dataset_split") == "held_out" and data.get("generated_by"):
        errors.append(f"{path}: generated cases must not be assigned to held_out")

    declared_style = data.get("scenario_style")
    if declared_style is not None and declared_style not in SCENARIO_STYLES:
        errors.append(
            f"{path}: scenario_style must be one of {sorted(SCENARIO_STYLES)}, "
            f"got {declared_style!r}"
        )
    dimensions = data.get("realism_dimensions") or []
    if len(dimensions) != len(set(dimensions)):
        errors.append(f"{path}: realism_dimensions must be unique")
    unknown_dimensions = set(dimensions) - REALISM_DIMENSIONS
    if unknown_dimensions:
        errors.append(
            f"{path}: unknown realism_dimensions: {sorted(unknown_dimensions)}"
        )
    if resolve_scenario_style(data) == "production_simulation":
        missing_dimensions = PRODUCTION_REQUIRED_DIMENSIONS - set(dimensions)
        if missing_dimensions:
            errors.append(
                f"{path}: production_simulation is missing realism dimensions: "
                f"{sorted(missing_dimensions)}"
            )
        if len(data.get("messages") or []) < 8:
            errors.append(
                f"{path}: production_simulation must contain at least 8 messages"
            )
        author_count = len({
            str(message.get("author") or "")
            for message in data.get("messages") or []
            if str(message.get("author") or "")
        })
        if author_count < 3:
            errors.append(
                f"{path}: production_simulation must contain at least 3 speakers"
            )
        irrelevant_count = sum(
            expectation.get("must_analyze") is False
            for expectation in data.get("message_expectations") or []
        )
        if irrelevant_count < 1:
            errors.append(
                f"{path}: production_simulation must contain labelled social/noise turns"
            )

    member_issues = scenario_group_member_issues(data)
    for issue_type, identities in member_issues.items():
        if identities:
            errors.append(f"{path}: {issue_type}: {identities}")

    track_keys = [track.get("track_key") for track in data["tracks"]]
    if not all(track_keys) or len(track_keys) != len(set(track_keys)):
        errors.append(f"{path}: track_key values must be non-empty and unique")
    track_set = set(track_keys)

    message_ids = [message.get("id") for message in data["messages"]]
    if not all(message_ids) or len(message_ids) != len(set(message_ids)):
        errors.append(f"{path}: message IDs must be non-empty and unique")
    message_set = set(message_ids)

    for track in data["tracks"]:
        if not track.get("canonical_title"):
            errors.append(f"{path}: track {track.get('track_key')} needs canonical_title")
        if track.get("expected_final_state") not in FINAL_STATES:
            errors.append(
                f"{path}: track {track.get('track_key')} has invalid expected_final_state "
                f"{track.get('expected_final_state')!r}"
            )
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
    missing_expectation_ids = message_set - set(expectation_ids)
    if missing_expectation_ids:
        errors.append(
            f"{path}: messages missing expectations: {sorted(missing_expectation_ids)}"
        )

    for item in data["message_expectations"]:
        unknown_tracks = set(item.get("track_keys", [])) - track_set
        if unknown_tracks:
            errors.append(f"{path}: message expectation references unknown tracks: {sorted(unknown_tracks)}")
        if item.get("role") not in MESSAGE_ROLES:
            errors.append(
                f"{path}: message {item.get('message_id')} has invalid role "
                f"{item.get('role')!r}"
            )
        if item.get("intent_effect") not in INTENT_EFFECTS:
            errors.append(
                f"{path}: message {item.get('message_id')} has invalid intent_effect "
                f"{item.get('intent_effect')!r}"
            )
        if not isinstance(item.get("must_analyze"), bool):
            errors.append(
                f"{path}: message {item.get('message_id')} must declare boolean must_analyze"
            )
        if item.get("must_analyze") is False and (
            item.get("role") != "irrelevant"
            or item.get("intent_effect") != "none"
            or item.get("track_keys")
        ):
            errors.append(
                f"{path}: skipped message {item.get('message_id')} must be irrelevant, "
                "have no track keys, and have intent_effect=none"
            )

    for checkpoint in data["checkpoints"]:
        after_message = checkpoint.get("after_message_id")
        if after_message not in message_set:
            errors.append(f"{path}: checkpoint references unknown message: {after_message}")
        for state in checkpoint.get("track_states", []):
            track_key = state.get("track_key")
            if track_key not in track_set:
                errors.append(f"{path}: checkpoint references unknown track: {track_key}")
            if state.get("state") not in FINAL_STATES:
                errors.append(
                    f"{path}: checkpoint {after_message} has invalid track state "
                    f"{state.get('state')!r}"
                )
            target_key = state.get("target_task_key")
            if target_key and target_key not in track_set:
                errors.append(f"{path}: checkpoint has unknown target_task_key: {target_key}")
        unknown_formal = set(checkpoint.get("formal_tasks") or []) - track_set
        if unknown_formal:
            errors.append(
                f"{path}: checkpoint has unknown formal_tasks: {sorted(unknown_formal)}"
            )
        human_action = checkpoint.get("human_action") or {}
        if human_action.get("track_key") and human_action["track_key"] not in track_set:
            errors.append(f"{path}: human action references unknown track: {human_action['track_key']}")
        agent_action = checkpoint.get("agent_action") or {}
        if agent_action.get("track_key") and agent_action["track_key"] not in track_set:
            errors.append(f"{path}: agent action references unknown track: {agent_action['track_key']}")
        if agent_action and "human_confirmation_required" not in agent_action:
            errors.append(f"{path}: agent action must declare human_confirmation_required")
        decision = checkpoint.get("decision") or {}
        if decision.get("should_speak") is True and not (
            decision.get("action") or agent_action
        ):
            errors.append(
                f"{path}: speaking checkpoint {after_message} needs an action"
            )

    final = data["final_expectation"]
    partitions = {
        key: set(final.get(key, []))
        for key in ("formal_task_keys", "pending_track_keys", "ignored_track_keys")
    }
    for key in ("formal_task_keys", "pending_track_keys", "ignored_track_keys"):
        unknown_tracks = partitions[key] - track_set
        if unknown_tracks:
            errors.append(f"{path}: final {key} has unknown tracks: {sorted(unknown_tracks)}")
    partition_union = set().union(*partitions.values())
    if partition_union != track_set:
        errors.append(
            f"{path}: final track partitions must cover every track exactly; "
            f"missing={sorted(track_set - partition_union)}"
        )
    partition_total = sum(len(values) for values in partitions.values())
    if partition_total != len(partition_union):
        errors.append(f"{path}: final track partitions overlap")
    expected_partition = {
        "merged_into_task": "formal_task_keys",
        "ignored": "ignored_track_keys",
    }
    for track in data["tracks"]:
        state = track.get("expected_final_state")
        partition = expected_partition.get(state, "pending_track_keys")
        if track.get("track_key") not in partitions[partition]:
            errors.append(
                f"{path}: track {track.get('track_key')} state {state!r} "
                f"does not match final {partition}"
            )
    for action in final.get("agent_actions", []):
        if action.get("track_key") not in track_set:
            errors.append(f"{path}: final agent action references unknown track: {action.get('track_key')}")
        if "human_confirmation_required" not in action:
            errors.append(
                f"{path}: final agent action must declare human_confirmation_required"
            )

    weights = data["score_weights"]
    if not all(isinstance(value, (int, float)) for value in weights.values()):
        errors.append(f"{path}: score weights must be numeric")
    elif sum(weights.values()) != 100:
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
        for rule_index, rule in enumerate(contract.get("forbidden_action_windows") or []):
            rule_name = rule.get("code") or f"forbidden_{rule_index}"
            earliest = rule.get("earliest_after")
            latest = rule.get("latest_after")
            if earliest not in message_index or latest not in message_index:
                errors.append(
                    f"{CONTRACT_PATH}: {case_id}/{rule_name} references unknown window messages"
                )
                continue
            if message_index[earliest] > message_index[latest]:
                errors.append(
                    f"{CONTRACT_PATH}: {case_id}/{rule_name} has a reversed window"
                )
            if not rule.get("actions"):
                errors.append(
                    f"{CONTRACT_PATH}: {case_id}/{rule_name} needs forbidden actions"
                )
            if rule.get("severity", "major") not in {"minor", "major", "critical"}:
                errors.append(
                    f"{CONTRACT_PATH}: {case_id}/{rule_name} has invalid severity"
                )
    return errors


def validate_manifest(cases: list[Path]) -> list[str]:
    errors: list[str] = []
    try:
        manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError) as exc:
        return [f"{MANIFEST_PATH}: invalid or missing manifest: {exc}"]

    case_data = [
        (path, json.loads(path.read_text(encoding="utf-8")))
        for path in cases
    ]
    if manifest.get("case_count") != len(case_data):
        errors.append(
            f"{MANIFEST_PATH}: case_count={manifest.get('case_count')} "
            f"does not match {len(case_data)} files"
        )

    actual_splits = Counter(
        data.get("dataset_split")
        for _, data in case_data
    )
    if manifest.get("dataset_splits") != {
        split: actual_splits.get(split, 0)
        for split in DATASET_SPLITS
    }:
        errors.append(
            f"{MANIFEST_PATH}: dataset_splits does not match case files"
        )

    actual_styles = Counter(resolve_scenario_style(data) for _, data in case_data)
    declared_styles = manifest.get("scenario_styles") or {}
    expected_styles = {
        style: actual_styles.get(style, 0)
        for style in (
            "diagnostic",
            "curated_conversation",
            "production_simulation",
        )
    }
    if (declared_styles.get("counts") or {}) != expected_styles:
        errors.append(
            f"{MANIFEST_PATH}: scenario_styles.counts does not match case files"
        )
    target = declared_styles.get("commercial_chat_target_ratio") or []
    commercial_count = sum(
        actual_styles.get(style, 0)
        for style in ("curated_conversation", "production_simulation")
    )
    commercial_ratio = commercial_count / len(case_data) if case_data else 0
    if (
        not isinstance(target, list)
        or len(target) != 2
        or not all(isinstance(value, (int, float)) for value in target)
        or not float(target[0]) <= commercial_ratio <= float(target[1])
    ):
        errors.append(
            f"{MANIFEST_PATH}: commercial chat ratio {commercial_ratio:.3f} "
            f"is outside declared target {target!r}"
        )

    levels = manifest.get("difficulty_levels") or {}
    for level in LEVELS:
        expected_paths = {
            str(path.relative_to(ROOT)).replace("\\", "/")
            for path, _ in case_data
            if path.parent.name == level
        }
        declared_paths = set((levels.get(level) or {}).get("cases") or [])
        if declared_paths != expected_paths:
            errors.append(
                f"{MANIFEST_PATH}: {level} case list differs from files; "
                f"missing={sorted(expected_paths - declared_paths)}, "
                f"extra={sorted(declared_paths - expected_paths)}"
            )
    return errors


def validate_held_out_isolation(cases: list[Path]) -> list[str]:
    errors: list[str] = []
    case_data = [
        json.loads(path.read_text(encoding="utf-8"))
        for path in cases
    ]
    held_out = [case for case in case_data if case.get("dataset_split") == "held_out"]
    held_out_counts = Counter(case.get("difficulty") for case in held_out)
    expected_counts = {level: 3 for level in LEVELS}
    if dict(held_out_counts) != expected_counts:
        errors.append(
            f"{MANIFEST_PATH}: held_out must contain three independent cases per "
            f"difficulty, got {dict(held_out_counts)}"
        )
    generated_held_out = [
        case.get("id") for case in held_out if case.get("generated_by")
    ]
    if generated_held_out:
        errors.append(
            f"{MANIFEST_PATH}: generated held_out cases are not isolated: "
            f"{sorted(generated_held_out)}"
        )

    held_out_conversations = {
        str(case.get("id")): tuple(
            " ".join(str(message.get("text") or "").split())
            for message in case.get("messages") or []
        )
        for case in held_out
    }
    for case in case_data:
        if case.get("dataset_split") == "held_out":
            continue
        tuning_texts = tuple(
            " ".join(str(message.get("text") or "").split())
            for message in case.get("messages") or []
        )
        tuning_set = set(tuning_texts)
        for held_case, held_texts in held_out_conversations.items():
            overlap = tuning_set.intersection(held_texts)
            if tuning_texts != held_texts and len(overlap) < 2:
                continue
            errors.append(
                f"{case.get('id')} duplicates held_out conversation content "
                f"from {held_case}: shared_messages={len(overlap)}"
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
    errors.extend(validate_manifest(cases))
    errors.extend(validate_held_out_isolation(cases))

    if errors:
        print("Golden set validation failed:")
        print("\n".join(f"- {error}" for error in errors))
        return 1

    by_level = {level: len(list((ROOT / level).glob("*.json"))) for level in LEVELS}
    print(f"Golden set valid: {len(cases)} cases ({by_level})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
