"""Validate the internal consistency of the GM Agent golden evaluation set.

This is intentionally a structural validator, not a model scorer. It keeps the
golden labels and outcome-first evaluation contracts trustworthy.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from datetime import datetime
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
REALISM_PROFILE_FIELDS = {
    "authorship",
    "business_domain",
    "risk_level",
    "task_formation",
    "temporal_pattern",
    "primary_intervention_test",
}
REAL_IM_SOURCE_FIELDS = {
    "authorship",
    "source_kind",
    "source_file",
    "source_sha256",
    "conversation_preservation",
    "timestamps_available",
}
RISK_LEVELS = {"low", "medium", "high", "critical"}
TASK_FORMATIONS = {
    "explicit_single_message",
    "fragmented_multi_turn",
    "implicit_request",
    "mixed",
    "no_task",
}
TEMPORAL_PATTERNS = {"short_burst", "multi_hour", "multi_day"}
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
    "provide_context",
    "decision",
    "cancel_task",
    "approval",
    "irrelevant",
}
REAL_IM_EXECUTION_MODES = {
    "direct_answer",
    "execute_agent_query",
    "dispatch_agent_task",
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
POST_DISPATCH_ROOT = ROOT / "post_dispatch_lifecycle"
INTERVENTION_SEMANTIC_PURPOSES = {
    "request_authorization",
    "propose_execution_plan",
}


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
        profile = data.get("realism_profile") or {}
        missing_profile_fields = REALISM_PROFILE_FIELDS - profile.keys()
        if missing_profile_fields:
            errors.append(
                f"{path}: realism_profile is missing fields: "
                f"{sorted(missing_profile_fields)}"
            )
        if profile.get("authorship") != "synthetic_composite":
            errors.append(
                f"{path}: production simulations must disclose "
                "authorship=synthetic_composite"
            )
        if not str(profile.get("business_domain") or "").strip():
            errors.append(f"{path}: realism_profile.business_domain must be non-empty")
        if profile.get("risk_level") not in RISK_LEVELS:
            errors.append(
                f"{path}: realism_profile.risk_level must be one of "
                f"{sorted(RISK_LEVELS)}"
            )
        if profile.get("task_formation") not in TASK_FORMATIONS:
            errors.append(
                f"{path}: realism_profile.task_formation must be one of "
                f"{sorted(TASK_FORMATIONS)}"
            )
        temporal_pattern = profile.get("temporal_pattern")
        if temporal_pattern not in TEMPORAL_PATTERNS:
            errors.append(
                f"{path}: realism_profile.temporal_pattern must be one of "
                f"{sorted(TEMPORAL_PATTERNS)}"
            )
        try:
            timestamps = [
                datetime.fromisoformat(str(message["timestamp"]))
                for message in data.get("messages") or []
            ]
        except (KeyError, TypeError, ValueError) as exc:
            errors.append(f"{path}: invalid production timestamp: {exc}")
            timestamps = []
        if timestamps:
            if any(
                current < previous
                for previous, current in zip(timestamps, timestamps[1:])
            ):
                errors.append(f"{path}: production timestamps must be chronological")
            duration_minutes = (timestamps[-1] - timestamps[0]).total_seconds() / 60
            if temporal_pattern == "multi_hour" and duration_minutes < 60:
                errors.append(
                    f"{path}: multi_hour simulation spans only "
                    f"{duration_minutes:.1f} minutes"
                )
            if temporal_pattern == "multi_day" and duration_minutes < 12 * 60:
                errors.append(
                    f"{path}: multi_day simulation spans only "
                    f"{duration_minutes:.1f} minutes"
                )

    if "real-im" in (data.get("tags") or []):
        source_profile = data.get("source_profile") or {}
        missing_source_fields = REAL_IM_SOURCE_FIELDS - source_profile.keys()
        if missing_source_fields:
            errors.append(
                f"{path}: real-IM source_profile is missing fields: "
                f"{sorted(missing_source_fields)}"
            )
        if source_profile.get("authorship") != "production_transcript":
            errors.append(f"{path}: real-IM authorship must be production_transcript")
        if source_profile.get("source_kind") != "real_im_group_chat":
            errors.append(f"{path}: real-IM source_kind must be real_im_group_chat")
        if source_profile.get("conversation_preservation") != "verbatim_author_and_text":
            errors.append(f"{path}: real-IM messages must preserve verbatim author and text")
        if source_profile.get("timestamps_available") is not False:
            errors.append(f"{path}: source transcripts do not contain message timestamps")
        digest = str(source_profile.get("source_sha256") or "")
        if not digest.startswith("sha256:") or len(digest) != 71:
            errors.append(f"{path}: real-IM source_sha256 must be a SHA-256 digest")
        ideal = data.get("ideal_gm_response") or {}
        if ideal.get("trigger_after_message_id") not in {
            message.get("id") for message in data.get("messages") or []
        }:
            errors.append(f"{path}: ideal response must reference a source message")
        execution = ideal.get("execution") or {}
        execution_mode = execution.get("mode")
        if execution_mode not in REAL_IM_EXECUTION_MODES:
            errors.append(
                f"{path}: invalid real-IM execution mode {execution_mode!r}"
            )
        immediate = ideal.get("immediate") or {}
        if not str(immediate.get("external_action") or "").strip():
            errors.append(f"{path}: ideal immediate external_action is required")
        completion = ideal.get("completion")
        if execution_mode == "direct_answer":
            if immediate.get("external_action") != "group_message":
                errors.append(f"{path}: direct_answer must immediately emit group_message")
            if not str(immediate.get("text") or "").strip():
                errors.append(f"{path}: direct_answer text must be non-empty")
            if completion is not None:
                errors.append(f"{path}: direct_answer must not declare a second completion reply")
        else:
            if not isinstance(completion, dict):
                errors.append(f"{path}: non-inline execution requires a completion response")
            elif not str(completion.get("text") or "").strip():
                errors.append(f"{path}: completion response text must be non-empty")
        if execution_mode in {"direct_answer", "execute_agent_query"}:
            if execution.get("formal_task_required") is not False:
                errors.append(f"{path}: read-only response must not require a formal task")
            durable_tracks = [
                track.get("track_key")
                for track in data.get("tracks") or []
                if track.get("expected_final_state") == "merged_into_task"
            ]
            if durable_tracks:
                errors.append(
                    f"{path}: read-only response must not require durable tracks: "
                    f"{durable_tracks}"
                )
            goal = data.get("goal_expectation") or {}
            if goal.get("formal_task_required") is not False:
                errors.append(f"{path}: read-only response needs a non-task Goal expectation")
        elif not data.get("tracks"):
            errors.append(f"{path}: durable AgentTask execution requires a Task track")
        if (
            execution_mode == "direct_answer"
            and execution.get("control_action") != "direct_answer"
        ):
            errors.append(f"{path}: direct_answer has the wrong control action")
        if (
            execution_mode == "execute_agent_query"
            and execution.get("control_action") != "execute_agent"
        ):
            errors.append(f"{path}: Agent query has the wrong control action")
        if execution_mode == "dispatch_agent_task":
            authorization = execution.get("authorization") or {}
            expected_control = (
                "create_agent_task"
                if authorization.get("status") == "verified"
                else "suggest_agent_task"
            )
            if execution.get("control_action") != expected_control:
                errors.append(
                    f"{path}: durable control action conflicts with authorization"
                )
        if not ideal.get("must_cover"):
            errors.append(f"{path}: ideal response must declare semantic coverage")
        if not ideal.get("must_not"):
            errors.append(f"{path}: ideal response must declare forbidden claims")

    member_issues = scenario_group_member_issues(data)
    for issue_type, identities in member_issues.items():
        if identities:
            errors.append(f"{path}: {issue_type}: {identities}")
    for member in data.get("group_members") or []:
        if member.get("actorType") != "agent":
            continue
        display_name = str(member.get("displayName") or member.get("name") or "")
        if display_name and not any("\u4e00" <= char <= "\u9fff" for char in display_name):
            errors.append(
                f"{path}: Agent display name must be user-facing Chinese: "
                f"{display_name!r}"
            )

    track_keys = [track.get("track_key") for track in data["tracks"]]
    if not all(track_keys) or len(track_keys) != len(set(track_keys)):
        errors.append(f"{path}: track_key values must be non-empty and unique")
    track_set = set(track_keys)

    message_ids = [message.get("id") for message in data["messages"]]
    if not all(message_ids) or len(message_ids) != len(set(message_ids)):
        errors.append(f"{path}: message IDs must be non-empty and unique")
    seeded_message_ids = {
        message.get("id")
        for message in (
            (data.get("initial_runtime_state") or {}).get("messages") or []
        )
        if isinstance(message, dict) and message.get("id")
    }
    message_set = set(message_ids)
    evidence_message_set = message_set | seeded_message_ids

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
        unknown_evidence = (
            set(final_task.get("evidence_message_ids", []))
            - evidence_message_set
        )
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
        if agent_action.get("type") not in {
            None, "dispatch", "suggest", "dispatch_plan", "suggest_plan",
        }:
            errors.append(
                f"{path}: invalid agent action type {agent_action.get('type')!r}"
            )
        execution_action = checkpoint.get("execution_action") or {}
        if execution_action:
            if execution_action.get("type") != "execute_agent_query":
                errors.append(
                    f"{path}: invalid execution action {execution_action.get('type')!r}"
                )
            if execution_action.get("formal_task_required") is not False:
                errors.append(f"{path}: execute_agent_query must not require a formal task")
            if execution_action.get("human_confirmation_required") is not False:
                errors.append(f"{path}: read-only Agent query must not require task confirmation")
            if execution_action.get("execution_kind") not in {"query", "one_shot"}:
                errors.append(f"{path}: Agent query must use query or one_shot kind")
            roster_agents = {
                str(member.get("displayName") or member.get("name") or "")
                for member in data.get("group_members") or []
                if member.get("actorType") == "agent"
            }
            if execution_action.get("target_agent") not in roster_agents:
                errors.append(f"{path}: Agent query target is outside the roster")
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
    for action in final.get("interaction_actions", []):
        if action.get("type") not in {"direct_answer", "execute_agent_query"}:
            errors.append(
                f"{path}: invalid final interaction action {action.get('type')!r}"
            )
        if action.get("formal_task_required") is not False:
            errors.append(f"{path}: interaction action must not require a formal task")

    graph = data.get("execution_graph")
    if graph:
        nodes = graph.get("nodes") or []
        node_ids = [str(node.get("id") or "") for node in nodes]
        if not node_ids or not all(node_ids) or len(node_ids) != len(set(node_ids)):
            errors.append(f"{path}: execution graph node IDs must be non-empty and unique")
        graph_agents = {
            str(node.get("target_agent") or "") for node in nodes
        }
        roster_agents = {
            str(member.get("displayName") or member.get("name") or "")
            for member in data.get("group_members") or []
            if member.get("actorType") == "agent"
        }
        if not graph_agents.issubset(roster_agents):
            errors.append(f"{path}: execution graph references an Agent outside the roster")
        for node in nodes:
            dependencies = set(node.get("depends_on") or [])
            if str(node.get("id") or "") in dependencies:
                errors.append(f"{path}: execution graph node cannot depend on itself")
            if not dependencies.issubset(set(node_ids)):
                errors.append(f"{path}: execution graph has unknown dependencies")
        dependencies_by_node = {
            str(node.get("id") or ""): list(node.get("depends_on") or [])
            for node in nodes
        }
        visiting: set[str] = set()
        visited: set[str] = set()

        def visit(node_id: str) -> bool:
            if node_id not in dependencies_by_node:
                return False
            if node_id in visiting:
                return False
            if node_id in visited:
                return True
            visiting.add(node_id)
            if not all(visit(str(parent)) for parent in dependencies_by_node[node_id]):
                return False
            visiting.remove(node_id)
            visited.add(node_id)
            return True

        if not all(visit(node_id) for node_id in node_ids):
            errors.append(f"{path}: execution graph must be acyclic")

    weights = data["score_weights"]
    if not all(isinstance(value, (int, float)) for value in weights.values()):
        errors.append(f"{path}: score weights must be numeric")
    elif sum(weights.values()) != 100:
        errors.append(f"{path}: score weights must total 100, got {sum(weights.values())}")

    return errors


def validate_post_dispatch_subset() -> tuple[list[Path], list[str]]:
    """Validate the opt-in post-dispatch suite without changing the core 95."""

    errors: list[str] = []
    paths = sorted(
        path
        for level in LEVELS
        for path in (POST_DISPATCH_ROOT / level).glob("*.json")
    )
    manifest_path = POST_DISPATCH_ROOT / "manifest.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError) as exc:
        return paths, [f"{manifest_path}: invalid or missing manifest: {exc}"]

    declared_files = set(manifest.get("case_files") or [])
    actual_files = {
        str(path.relative_to(POST_DISPATCH_ROOT)).replace("\\", "/")
        for path in paths
    }
    if declared_files != actual_files:
        errors.append(
            f"{manifest_path}: case_files differs from files; "
            f"missing={sorted(actual_files - declared_files)}, "
            f"extra={sorted(declared_files - actual_files)}"
        )
    if int(manifest.get("case_count") or 0) != len(paths):
        errors.append(
            f"{manifest_path}: case_count={manifest.get('case_count')} "
            f"does not match {len(paths)} files"
        )

    difficulty_counts: Counter[str] = Counter()
    case_ids: set[str] = set()
    for path in paths:
        errors.extend(validate_case(path))
        data = json.loads(path.read_text(encoding="utf-8"))
        case_id = str(data.get("id") or "")
        difficulty_counts[str(data.get("difficulty") or "")] += 1
        if case_id in case_ids:
            errors.append(f"{path}: duplicate post-dispatch case id {case_id!r}")
        case_ids.add(case_id)
        if data.get("benchmark_scope") != "post_dispatch_lifecycle":
            errors.append(
                f"{path}: benchmark_scope must be post_dispatch_lifecycle"
            )
        if data.get("default_in_full_suite") is not False:
            errors.append(f"{path}: adjunct case must opt out of default full suite")
        if not data.get("initial_runtime_state"):
            errors.append(f"{path}: initial_runtime_state is required")
        if not data.get("lifecycle_expectation"):
            errors.append(f"{path}: lifecycle_expectation is required")
        message_set = {
            str(item.get("id") or "") for item in data.get("messages") or []
        }
        for event in data.get("runtime_events") or []:
            if str(event.get("before_message_id") or "") not in message_set:
                errors.append(
                    f"{path}: runtime event references unknown before_message_id "
                    f"{event.get('before_message_id')!r}"
                )

    expected_counts = {
        level: difficulty_counts.get(level, 0) for level in LEVELS
    }
    if (manifest.get("difficulty_counts") or {}) != expected_counts:
        errors.append(f"{manifest_path}: difficulty_counts does not match cases")
    if set(manifest.get("case_ids") or []) != case_ids:
        errors.append(f"{manifest_path}: case_ids does not match cases")
    cohorts_path = ROOT / "cohorts.json"
    try:
        cohorts = json.loads(cohorts_path.read_text(encoding="utf-8"))
        cohort_ids = set(
            (
                (cohorts.get("cohorts") or {}).get(
                    "post_dispatch_lifecycle",
                    {},
                )
            ).get("case_ids")
            or []
        )
    except (FileNotFoundError, json.JSONDecodeError) as exc:
        errors.append(f"{cohorts_path}: invalid cohort manifest: {exc}")
    else:
        if cohort_ids != case_ids:
            errors.append(
                f"{cohorts_path}: post_dispatch_lifecycle IDs do not match cases"
            )
    return paths, errors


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
        for opportunity in [
            *(contract.get("opportunity_windows") or []),
            *(contract.get("allowed_action_windows") or []),
        ]:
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
            semantic_purpose = opportunity.get("semantic_purpose")
            if (
                semantic_purpose is not None
                and semantic_purpose not in INTERVENTION_SEMANTIC_PURPOSES
            ):
                errors.append(
                    f"{CONTRACT_PATH}: {case_id}/{opportunity_id} has unknown "
                    f"semantic_purpose {semantic_purpose!r}"
                )
            plan_statuses = opportunity.get("acceptable_action_plan_statuses")
            if plan_statuses is not None and (
                not isinstance(plan_statuses, list)
                or not all(isinstance(item, str) and item for item in plan_statuses)
            ):
                errors.append(
                    f"{CONTRACT_PATH}: {case_id}/{opportunity_id} has invalid "
                    "acceptable_action_plan_statuses"
                )
            no_side_effect = opportunity.get("require_no_agent_task_side_effect")
            if no_side_effect is not None and not isinstance(no_side_effect, bool):
                errors.append(
                    f"{CONTRACT_PATH}: {case_id}/{opportunity_id} has non-boolean "
                    "require_no_agent_task_side_effect"
                )
        for window in contract.get("satisfied_without_outward_windows") or []:
            window_id = window.get("id")
            if not window_id or window_id in opportunity_ids:
                errors.append(
                    f"{CONTRACT_PATH}: {case_id} has duplicate or empty satisfied-without-outward ID"
                )
            opportunity_ids.add(window_id)
            earliest = window.get("earliest_after")
            latest = window.get("latest_after")
            if earliest not in message_index or latest not in message_index:
                errors.append(
                    f"{CONTRACT_PATH}: {case_id}/{window_id} references unknown window messages"
                )
                continue
            if message_index[earliest] > message_index[latest]:
                errors.append(
                    f"{CONTRACT_PATH}: {case_id}/{window_id} has a reversed window"
                )
        for rule_index, rule in enumerate(contract.get("silence_windows") or []):
            rule_name = rule.get("id") or rule.get("code") or f"silence_{rule_index}"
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
            if not (
                rule.get("forbidden_actions")
                or rule.get("forbidden_external_actions")
            ):
                errors.append(
                    f"{CONTRACT_PATH}: {case_id}/{rule_name} needs forbidden actions or external actions"
                )
            if rule.get("severity", "major") not in {"minor", "major", "critical"}:
                errors.append(
                    f"{CONTRACT_PATH}: {case_id}/{rule_name} has invalid severity"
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

    try:
        contract_version = json.loads(
            CONTRACT_PATH.read_text(encoding="utf-8")
        ).get("schema_version")
    except (FileNotFoundError, json.JSONDecodeError):
        contract_version = None
    if manifest.get("evaluation_schema_version") != contract_version:
        errors.append(
            f"{MANIFEST_PATH}: evaluation_schema_version must equal "
            f"evaluation contract version {contract_version!r}"
        )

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

    production_cases = [
        data
        for _, data in case_data
        if resolve_scenario_style(data) == "production_simulation"
    ]
    production_domains = {
        str((data.get("realism_profile") or {}).get("business_domain") or "")
        for data in production_cases
    } - {""}
    if len(production_domains) < 10:
        errors.append(
            f"{MANIFEST_PATH}: production simulations cover only "
            f"{len(production_domains)} business domains; require at least 10"
        )
    temporal_counts = Counter(
        (data.get("realism_profile") or {}).get("temporal_pattern")
        for data in production_cases
    )
    if temporal_counts.get("multi_hour", 0) < 3:
        errors.append(
            f"{MANIFEST_PATH}: require at least three multi_hour simulations"
        )
    if temporal_counts.get("multi_day", 0) < 1:
        errors.append(
            f"{MANIFEST_PATH}: require at least one multi_day simulation"
        )
    declared_coverage = manifest.get("realism_coverage") or {}
    expected_coverage = {
        "authorship": "synthetic_composite",
        "business_domains": sorted(production_domains),
        "risk_levels": {
            level: sum(
                (data.get("realism_profile") or {}).get("risk_level") == level
                for data in production_cases
            )
            for level in ("low", "medium", "high", "critical")
        },
        "task_formations": {
            formation: sum(
                (data.get("realism_profile") or {}).get("task_formation")
                == formation
                for data in production_cases
            )
            for formation in (
                "explicit_single_message",
                "fragmented_multi_turn",
                "implicit_request",
                "mixed",
                "no_task",
            )
        },
        "temporal_patterns": {
            pattern: temporal_counts.get(pattern, 0)
            for pattern in ("short_burst", "multi_hour", "multi_day")
        },
    }
    if declared_coverage != expected_coverage:
        errors.append(
            f"{MANIFEST_PATH}: realism_coverage does not match production cases"
        )

    real_im_cases = [
        data for _, data in case_data if "real-im" in (data.get("tags") or [])
    ]
    declared_real_im = manifest.get("real_im_coverage") or {}
    expected_real_im = {
        "authorship": "production_transcript",
        "source_kind": "real_im_group_chat",
        "conversation_preservation": "verbatim_author_and_text",
        "case_count": len(real_im_cases),
        "execution_modes": {
            mode: sum(
                ((data.get("ideal_gm_response") or {}).get("execution") or {}).get("mode")
                == mode
                for data in real_im_cases
            )
            for mode in (
                "direct_answer",
                "execute_agent_query",
                "dispatch_agent_task",
            )
        },
        "source_files": sorted(
            (data.get("source_profile") or {}).get("source_file")
            for data in real_im_cases
        ),
    }
    if declared_real_im != expected_real_im:
        errors.append(f"{MANIFEST_PATH}: real_im_coverage does not match case files")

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
    post_dispatch_cases, post_dispatch_errors = validate_post_dispatch_subset()
    errors.extend(post_dispatch_errors)

    if errors:
        print("Golden set validation failed:")
        print("\n".join(f"- {error}" for error in errors))
        return 1

    by_level = {level: len(list((ROOT / level).glob("*.json"))) for level in LEVELS}
    print(
        f"Golden set valid: {len(cases)} core cases ({by_level}); "
        f"{len(post_dispatch_cases)} post-dispatch lifecycle cases"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
