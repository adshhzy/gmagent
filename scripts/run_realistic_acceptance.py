"""Run a fresh real-LLM long-chat scenario and verify the full GM pipeline.

This is intentionally an online acceptance runner, not a replay or a unit-test
fixture.  Every invocation creates a new group, submits the original preset
messages through the durable asynchronous IM API, waits for the Dispatcher,
and checks cross-layer semantic invariants.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gmagent.semantic_policy import (  # noqa: E402
    classify_artifact_identities,
    classify_task_domain_families,
    classify_work_domains,
    semantic_texts_match,
)
from gmagent.group_member_policy import (  # noqa: E402
    has_configured_agent,
    member_actor_type,
    member_name,
)
from gmagent.interaction_policy import (  # noqa: E402
    is_internal_work_state_inquiry_text,
)
from gmagent.agent_task_revision import agent_task_revision  # noqa: E402
from gmagent.state_merger import _agent_task_work_identity_matches  # noqa: E402
from gmagent.task_decomposer import _capability_is_grounded  # noqa: E402


TERMINAL_RECEIPTS = {"completed", "failed", "superseded", "cancelled"}
DISPATCH_REQUEST_EVENTS = {
    "gm.agent-task.planning-requested",
    "gm.agent-task.dispatch-requested",
    "gm.goal-execution.requested",
    "gm.goal-execution.revision-requested",
    "gm.goal-execution.cancel-requested",
    "gm.goal-execution.suspend-requested",
}


def _args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("preset", help="Preset ID or JSON path")
    parser.add_argument("--gm-url", default="http://127.0.0.1:3030")
    parser.add_argument("--dispatcher-url", default="http://127.0.0.1:3040")
    parser.add_argument("--model")
    parser.add_argument("--enqueue-gap-ms", type=int, default=75)
    parser.add_argument("--timeout-seconds", type=int, default=600)
    parser.add_argument(
        "--planning-timeout-seconds",
        type=int,
        default=180,
        help="additional settling window after all IM receipts are terminal",
    )
    parser.add_argument("--output")
    return parser.parse_args()


def _load_preset(value: str) -> tuple[Path, dict[str, Any]]:
    candidate = Path(value)
    if not candidate.exists():
        candidate = ROOT / "presets" / f"{value}.json"
    if not candidate.exists():
        raise FileNotFoundError(value)
    return candidate, json.loads(candidate.read_text(encoding="utf-8"))


def _request(
    client: httpx.Client,
    method: str,
    url: str,
    **kwargs: Any,
) -> dict[str, Any]:
    response: httpx.Response | None = None
    last_transport_error: httpx.TransportError | None = None
    for attempt in range(1, 5):
        try:
            response = client.request(method, url, **kwargs)
            if response.status_code not in {408, 425, 429, 500, 502, 503, 504}:
                break
        except httpx.TransportError as exc:
            last_transport_error = exc
        if attempt < 4:
            time.sleep(0.25 * (2 ** (attempt - 1)))
    if response is None:
        raise RuntimeError(
            f"{method} {url} failed after transport retries: "
            f"{type(last_transport_error).__name__}: {last_transport_error}"
        ) from last_transport_error
    try:
        body = response.json()
    except ValueError:
        body = {"raw": response.text[:2000]}
    if response.status_code >= 400:
        raise RuntimeError(
            f"{method} {url} -> HTTP {response.status_code}: {body}"
        )
    if not isinstance(body, dict):
        raise RuntimeError(f"{method} {url} returned non-object JSON")
    return body


def _member_name(member: dict[str, Any]) -> str:
    return str(
        member.get("displayName")
        or member.get("display_name")
        or member.get("name")
        or member.get("id")
        or ""
    )


def _is_checkpoint_reminder(item: dict[str, Any], message_id: str) -> bool:
    if item.get("eventType") != "gm.collaboration.requested":
        return False
    payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
    if str(payload.get("sourceMessageId") or "") != message_id:
        return False
    interaction_type = str(payload.get("interactionType") or "")
    reason_codes = {
        str(value)
        for value in payload.get("reasonCodes") or []
        if str(value).strip()
    }
    return (
        interaction_type in {"ownership_gap", "risk_reminder"}
        or bool(reason_codes & {
            "missing_owner",
            "missing_required_fields",
            "risk_or_blocker",
        })
    )


def _is_checkpoint_mitigation(item: dict[str, Any], message_id: str) -> bool:
    payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
    return (
        str(payload.get("sourceMessageId") or "") == message_id
        and item.get("eventType") in DISPATCH_REQUEST_EVENTS
    )


def _has_completed_human_mitigation(
    receipts: list[dict[str, Any]],
    accepted_message_ids: set[str],
) -> bool:
    """Honor gold checkpoints explicitly resolved by a later human message."""
    if not accepted_message_ids:
        return False
    return any(
        str(item.get("messageId") or "") in accepted_message_ids
        and str(item.get("status") or "") == "completed"
        for item in receipts
    )


def _expected_execution_domains(preset: dict[str, Any]) -> set[str]:
    decompositions = preset.get("expected_decompositions") or []
    if decompositions:
        plan = decompositions[0].get("plan_draft") or {}
        capability_text = " ".join(
            str(capability)
            for subtask in plan.get("subtasks") or []
            if isinstance(subtask, dict)
            for capability in subtask.get("required_capabilities") or []
        )
        domains = classify_work_domains(capability_text, profile="execution")
        if domains:
            return domains
    expected = preset.get("expected_agent_task") or {}
    return classify_work_domains(
        " ".join([
            str(expected.get("objective") or ""),
            str(expected.get("task_title") or ""),
            str(expected.get("deliverable") or ""),
        ]),
        profile="execution",
    )


def _sender(message: dict[str, Any], members: list[dict[str, Any]]) -> dict[str, Any]:
    author = str(message.get("author") or "")
    author_id = str(message.get("authorId") or message.get("author_id") or "")
    member = next(
        (
            item
            for item in members
            if (author_id and str(item.get("id") or "") == author_id)
            or _member_name(item) == author
        ),
        None,
    )
    if member is not None:
        return member
    return {
        "id": author_id or f"user-{uuid.uuid4().hex[:10]}",
        "displayName": author or "群成员",
        "actorType": "human",
    }


def _event(
    *,
    preset: dict[str, Any],
    group_id: str,
    run_token: str,
    index: int,
    message: dict[str, Any],
    members: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "schemaVersion": "1.0",
        "eventId": f"acceptance:{run_token}:{index + 1}",
        "eventType": "message.created",
        "tenantId": "gmagent-real-acceptance",
        "platform": "gm-chat-simulator",
        "conversation": {
            "id": group_id,
            "name": preset.get("title") or preset.get("id"),
            "conversationType": "group",
            "metadata": {
                "simulatorPresetId": preset.get("id"),
                "simulatorPresetSource": "regular",
                "acceptanceRun": True,
            },
        },
        "messageId": message.get("id") or f"message-{index + 1}",
        "messageVersion": 1,
        "sequence": index + 1,
        "sender": _sender(message, members),
        "content": {
            "contentType": "text",
            "text": str(message.get("text") or ""),
            "mentions": message.get("mentions") or [],
            "replyToMessageId": (
                message.get("replyToMessageId")
                or message.get("reply_to_message_id")
            ),
            "attachments": [],
            "metadata": {
                "simulatorPresetId": preset.get("id"),
                "simulatorSequence": index + 1,
                "acceptanceRun": True,
            },
        },
        "members": members,
        # Older simulator presets intentionally omit wall-clock timestamps;
        # the UI assigns them when a run starts, and the acceptance transport
        # must provide the same valid IM contract instead of sending null.
        "timestamp": (
            message.get("timestamp")
            or datetime.now().astimezone().isoformat()
        ),
        "traceId": f"acceptance:{run_token}",
        "forceMock": False,
    }


def _wait_receipts(
    client: httpx.Client,
    gm_url: str,
    receipts: list[dict[str, Any]],
    *,
    deadline: float,
) -> list[dict[str, Any]]:
    while time.monotonic() < deadline:
        pending = [
            item for item in receipts
            if item.get("status") not in TERMINAL_RECEIPTS
        ]
        if not pending:
            return receipts
        for item in pending:
            current = _request(
                client,
                "GET",
                f"{gm_url}/api/v1/im/events/{item['receiptId']}",
            )
            item.update(current)
        failed = [
            item for item in receipts
            if item.get("status") in {"failed", "cancelled"}
        ]
        if failed:
            raise RuntimeError(f"async message processing failed: {failed}")
        time.sleep(0.5)
    raise TimeoutError("timed out waiting for asynchronous IM receipts")


def _wait_planning(
    client: httpx.Client,
    gm_url: str,
    dispatcher_url: str,
    group_key: str,
    *,
    deadline: float,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    latest_state: dict[str, Any] = {}
    latest_dispatches: list[dict[str, Any]] = []
    stable_without_agent_task = 0
    while time.monotonic() < deadline:
        latest_state = _request(
            client,
            "GET",
            f"{gm_url}/api/v1/groups/{group_key}/state",
        )
        dispatch_body = _request(
            client,
            "GET",
            f"{dispatcher_url}/api/v1/dispatches",
            params={"limit": 500},
        )
        latest_dispatches = [
            item
            for item in dispatch_body.get("items") or []
            if str(item.get("group_key") or "") == group_key
        ]
        agent_tasks = latest_state.get("agentTasks") or []
        waiting = [
            item
            for item in agent_tasks
            if _agent_task_waits_for_persisted_plan(item, latest_dispatches)
        ]
        overview = _request(
            client,
            "GET",
            f"{gm_url}/api/v1/groups/{group_key}/processing-overview",
        )
        if not waiting and int(overview.get("pendingTotal") or 0) == 0:
            if agent_tasks:
                return latest_state, latest_dispatches
            stable_without_agent_task += 1
            if stable_without_agent_task >= 4:
                return latest_state, latest_dispatches
        else:
            stable_without_agent_task = 0
        time.sleep(1)
    return latest_state, latest_dispatches


def _agent_task_waits_for_persisted_plan(
    agent_task: dict[str, Any],
    dispatches: list[dict[str, Any]],
) -> bool:
    """Keep acceptance polling until Dispatcher has persisted the graph.

    The core can mark a newly authorized envelope ``ready_to_dispatch`` before
    Dispatcher has acquired its outbox row.  Treating that status as terminal
    made fast acceptance runs race the planner and report a false “no graph”.
    """
    status = str(agent_task.get("status") or "")
    if status in {
        "cancelled",
        "completed",
        "failed",
        "superseded",
        "planning_blocked",
        "pending_human_confirmation",
        "proposed",
    }:
        return False
    expects_plan = bool(
        status in {
            "ready_to_plan",
            "planning",
            "ready_to_dispatch",
            "awaiting_dispatch_authorization",
        }
        or agent_task.get("planning_ready") is True
        or agent_task.get("dispatch_ready") is True
    )
    if not expects_plan:
        return False
    task_id = str(agent_task.get("id") or "")
    dispatcher_has_plan = any(
        str(item.get("agent_task_id") or "") == task_id
        and isinstance((item.get("plan") or {}).get("graph"), dict)
        for item in dispatches
        if isinstance(item, dict)
    )
    planning = (
        agent_task.get("planning")
        if isinstance(agent_task.get("planning"), dict)
        else {}
    )
    core_has_persisted_plan = bool(
        planning.get("status") == "planned"
        and planning.get("graph_id")
        and planning.get("graph_sha256")
    )
    # Dispatcher persistence and the core callback are two separate writes.
    # Do not freeze a report in the small interval between them: the report
    # must describe the same durable graph visible after a UI reload.
    return not (dispatcher_has_plan and core_has_persisted_plan)


def _all_outbox(
    client: httpx.Client,
    gm_url: str,
    group_key: str,
) -> list[dict[str, Any]]:
    return (
        _request(
            client,
            "GET",
            f"{gm_url}/api/v1/outbox",
            params={"groupKey": group_key, "status": "", "limit": 500},
        ).get("items")
        or []
    )


def _plans(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        item
        for item in snapshot.get("actionPlans") or []
        if isinstance(item, dict)
    ]


def _effective_execution_commands(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for plan in _plans(snapshot):
        commands = (
            plan.get("effective_execution_commands")
            if plan.get("batch_finalized")
            else plan.get("execution_commands")
        ) or []
        result.extend(item for item in commands if isinstance(item, dict))
    return result


def _invalid_goal_execution_projections(
    snapshot: dict[str, Any],
) -> list[str]:
    """Return formal Tasks whose claimed Goal ownership lacks identity proof."""
    raw_tasks = snapshot.get("tasks") or {}
    tasks = list(raw_tasks.values()) if isinstance(raw_tasks, dict) else list(raw_tasks)
    goals = {
        str(goal.get("id") or ""): goal
        for goal in snapshot.get("goalTracks") or []
        if isinstance(goal, dict) and goal.get("id")
    }
    invalid: list[str] = []
    for task in tasks:
        if not isinstance(task, dict):
            continue
        projection = (
            task.get("execution_projection")
            if isinstance(task.get("execution_projection"), dict)
            else {}
        )
        if projection.get("path") != "goal":
            continue
        task_id = str(task.get("id") or "")
        goal = goals.get(str(projection.get("goal_id") or ""))
        if goal is None or not projection.get("command_id"):
            invalid.append(task_id or "<unknown-task>")
            continue
        explicitly_linked = any(
            isinstance(ref, dict)
            and str(ref.get("type") or "") == "task"
            and str(ref.get("id") or "") == task_id
            for ref in goal.get("task_refs") or []
        )
        creation_ids = {
            str(item.get("message_id") or "")
            for item in task.get("history") or []
            if isinstance(item, dict)
            and str(item.get("event_type") or "") == "create"
        }
        goal_anchor = str(goal.get("anchor_message_id") or "")
        if not explicitly_linked and (
            not goal_anchor or goal_anchor not in creation_ids
        ):
            invalid.append(task_id or "<unknown-task>")
    return invalid


def _duplicate_active_agent_task_pairs(
    snapshot: dict[str, Any],
) -> list[str]:
    """Find independently authorizable envelopes for the same logical work."""
    terminal = {"cancelled", "completed", "failed", "superseded"}
    tasks = [
        item
        for item in snapshot.get("agentTasks") or []
        if isinstance(item, dict)
        and str(item.get("status") or "") not in terminal
    ]
    duplicates: list[str] = []
    for index, left in enumerate(tasks):
        for right in tasks[index + 1:]:
            left_task_id = str(left.get("source_task_id") or "")
            right_task_id = str(right.get("source_task_id") or "")
            if (
                left_task_id
                and right_task_id
                and left_task_id != right_task_id
            ):
                # Two canonical formal Tasks remain distinct even when a
                # long multi-intent batch enriched both with shared context.
                continue
            if not _agent_task_work_identity_matches(left, right):
                continue
            duplicates.append(
                f"{left.get('id') or '<unknown>'}<->{right.get('id') or '<unknown>'}"
            )
    return duplicates


def _invalid_agent_task_goal_lifecycles(
    snapshot: dict[str, Any],
) -> list[str]:
    """Detect terminal Goal-planned envelopes whose owning Goal is still live."""
    goals = {
        str(goal.get("id") or ""): goal
        for goal in snapshot.get("goalTracks") or []
        if isinstance(goal, dict) and goal.get("id")
    }
    invalid: list[str] = []
    for task in snapshot.get("agentTasks") or []:
        if not isinstance(task, dict) or task.get("status") != "completed":
            continue
        goal_id = str(task.get("source_goal_id") or "")
        goal = goals.get(goal_id)
        if goal is None:
            continue
        if str(goal.get("status") or "") not in {
            "completed", "cancelled", "failed", "superseded",
        }:
            invalid.append(str(task.get("id") or "<unknown-agent-task>"))
    return invalid


def _unexpected_agent_tasks_for_messages(
    snapshot: dict[str, Any],
    forbidden_message_ids: set[str],
) -> list[dict[str, str]]:
    """Find task envelopes created from gold-declared non-task messages.

    This assertion intentionally ignores the current task status.  A mistaken
    envelope that was later completed, cancelled, or superseded is still an
    observable semantic false positive and may already have spent planner
    tokens or emitted side effects.
    """
    forbidden = {
        str(value or "").strip()
        for value in forbidden_message_ids
        if str(value or "").strip()
    }
    if not forbidden:
        return []
    invalid: list[dict[str, str]] = []
    for task in snapshot.get("agentTasks") or []:
        if not isinstance(task, dict):
            continue
        source_message_id = str(task.get("created_from_message_id") or "").strip()
        if not source_message_id:
            source_message_id = next((
                str(item.get("message_id") or "").strip()
                for item in task.get("provenance_history") or []
                if isinstance(item, dict)
                and str(item.get("record_action") or "") == "created"
                and str(item.get("message_id") or "").strip()
            ), "")
        if not source_message_id:
            source_message_id = str(task.get("message_id") or "").strip()
        if source_message_id not in forbidden:
            continue
        invalid.append({
            "task_id": str(task.get("id") or "<unknown-agent-task>"),
            "source_message_id": source_message_id,
            "status": str(task.get("status") or ""),
        })
    return invalid


def _resolve_relative_deadline(
    value: str,
    reference_timestamp: str,
) -> str | None:
    numeric_clock = re.search(r"(\d{1,2})(?::|\s*点)\s*(\d{1,2})?", value)
    chinese_clock = re.search(
        r"([一二两三四五六七八九十]{1,3})点"
        r"(半|[一二两三四五六七八九十]{1,3}分)?",
        value,
    )
    if numeric_clock:
        clock_start = numeric_clock.start()
        hour = int(numeric_clock.group(1))
        minute = int(numeric_clock.group(2) or 0)
    elif chinese_clock:
        clock_start = chinese_clock.start()
        hour = _acceptance_chinese_number(chinese_clock.group(1))
        minute_token = chinese_clock.group(2) or ""
        minute = (
            30
            if minute_token == "半"
            else _acceptance_chinese_number(minute_token[:-1])
            if minute_token.endswith("分")
            else 0
        )
    else:
        return None
    if hour is None or minute is None:
        return None
    period_matches = list(re.finditer(
        r"凌晨|清晨|早上|早晨|上午|中午|下午|傍晚|晚上|今晚|明早",
        value[max(0, clock_start - 10):clock_start],
    ))
    period = period_matches[-1].group(0) if period_matches else None
    if period in {"凌晨", "清晨", "早上", "早晨", "上午", "明早"}:
        hour = 0 if hour == 12 else hour
    elif period in {"中午", "下午", "傍晚", "晚上", "今晚"} and 1 <= hour <= 11:
        hour += 12
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None

    reference = datetime.fromisoformat(reference_timestamp.replace("Z", "+00:00"))
    relative_day = re.search(r"今天|今日|明天|明日|后天|次日|明早", value)
    if relative_day:
        token = relative_day.group(0)
        days = 0 if token in {"今天", "今日"} else 2 if token == "后天" else 1
        return (reference + timedelta(days=days)).replace(
            hour=hour,
            minute=minute,
            second=0,
            microsecond=0,
        ).isoformat()

    weekday = re.search(
        r"(?:(本周|这周|下周|下下周))?(?:周|星期)([一二三四五六日天])",
        value,
    )
    if not weekday:
        return None
    target = {
        "一": 0, "二": 1, "三": 2, "四": 3,
        "五": 4, "六": 5, "日": 6, "天": 6,
    }[weekday.group(2)]
    prefix = weekday.group(1) or ""
    if prefix in {"本周", "这周"}:
        days = target - reference.weekday()
    elif prefix == "下周":
        days = 7 + target - reference.weekday()
    elif prefix == "下下周":
        days = 14 + target - reference.weekday()
    else:
        days = (target - reference.weekday()) % 7
        candidate = reference.replace(
            hour=hour,
            minute=minute,
            second=0,
            microsecond=0,
        )
        if days == 0 and candidate <= reference:
            days = 7
    return (
        reference + timedelta(days=days)
    ).replace(
        hour=hour,
        minute=minute,
        second=0,
        microsecond=0,
    ).isoformat()


def _acceptance_chinese_number(value: str) -> int | None:
    digits = {
        "一": 1,
        "二": 2,
        "两": 2,
        "三": 3,
        "四": 4,
        "五": 5,
        "六": 6,
        "七": 7,
        "八": 8,
        "九": 9,
    }
    text = str(value or "")
    if not text:
        return 0
    if text == "十":
        return 10
    if "十" in text:
        left, right = text.split("十", 1)
        return digits.get(left, 1) * 10 + digits.get(right, 0)
    return digits.get(text)


def _select_complex_agent_task(
    preset: dict[str, Any],
    snapshot: dict[str, Any],
) -> dict[str, Any] | None:
    expected = preset.get("expected_agent_task") or {}
    expected_text = " ".join(
        str(expected.get(key) or "")
        for key in ("task_title", "objective", "deliverable")
    )
    expected_domains = classify_work_domains(expected_text, profile="all")
    scored: list[tuple[int, int, dict[str, Any]]] = []
    for index, task in enumerate(snapshot.get("agentTasks") or []):
        text = " ".join(
            str(task.get(key) or "")
            for key in ("title", "objective", "deliverable")
        )
        score = len(
            classify_work_domains(text, profile="all") & expected_domains
        )
        if not task.get("target_agent"):
            score += 1
        scored.append((score, index, task))
    return max(scored, default=(0, 0, None), key=lambda item: (item[0], item[1]))[2]


def _track_text(record: dict[str, Any]) -> str:
    plan = record.get("user_execution_plan") or {}
    subtasks = plan.get("subtasks") if isinstance(plan, dict) else []
    return " ".join([
        *[
            str(record.get(key) or "")
            for key in ("title", "task_title", "objective", "deliverable")
        ],
        *[str(item) for key in (
            "scope",
            "execution_steps",
            "acceptance_criteria",
            "constraints",
            "risks",
        ) for item in (record.get(key) or [])],
        *[
            str(item.get(key) or "")
            for item in (subtasks or [])
            if isinstance(item, dict)
            for key in ("label", "objective", "deliverable")
        ],
    ])


_REQUIRED_INSTRUCTION_CONCEPT_PATTERNS: dict[str, str] = {
    "proceed_without_reconfirmation": (
        r"(?:不要|不用|无需|不必|别).{0,12}(?:等|再开会|开会|确认|复核|对一遍)|"
        r"(?:不再|别再).{0,12}(?:等|开会|确认|复核|对一遍)|"
        r"(?:直接|继续|马上|立即).{0,12}(?:推进|往下做|执行|开干|处理)|"
        r"按.{0,16}(?:推进|往下做|执行|开干|处理)"
    ),
}


def _instruction_concept_is_present(concept: str, text: str) -> bool:
    """Match an instruction's meaning without requiring one golden wording."""
    pattern = _REQUIRED_INSTRUCTION_CONCEPT_PATTERNS.get(str(concept or ""))
    return bool(pattern and re.search(pattern, str(text or ""), re.I))


def _validate_task_family_fidelity(
    *,
    expected: dict[str, Any],
    actual: dict[str, Any],
    graph: dict[str, Any] | None,
    allowed_additional_families: set[str] | None = None,
) -> list[str]:
    """Reject executable work that crosses the golden task-family boundary."""
    expected_families = classify_task_domain_families(_track_text(expected))
    if not expected_families:
        return []
    graph_text = " ".join(
        str(value)
        for node in (graph or {}).get("nodes") or []
        if isinstance(node, dict)
        for value in (
            node.get("label"),
            node.get("objective"),
            node.get("deliverable"),
            *(
                node.get("required_capabilities")
                or (node.get("metadata") or {}).get("required_capabilities")
                or []
            ),
        )
        if value
    )
    actual_families = classify_task_domain_families(
        " ".join([_track_text(actual), graph_text])
    )
    unsupported = sorted(
        actual_families
        - expected_families
        - set(allowed_additional_families or set())
    )
    if not unsupported:
        return []
    return [
        "task/graph introduced unsupported work families: "
        + ", ".join(unsupported)
        + "; expected="
        + ", ".join(sorted(expected_families))
    ]


def _track_match_score(
    expected: dict[str, Any],
    actual: dict[str, Any],
) -> float:
    expected_text = _track_text(expected).casefold()
    actual_text = _track_text(actual).casefold()
    expected_compact = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", expected_text)
    actual_compact = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", actual_text)

    def grams(value: str) -> set[str]:
        return {
            value[index:index + 2]
            for index in range(max(0, len(value) - 1))
        }

    expected_grams = grams(expected_compact)
    actual_grams = grams(actual_compact)
    containment = len(expected_grams & actual_grams) / max(
        1, min(len(expected_grams), len(actual_grams)),
    )
    expected_domains = classify_work_domains(expected_text, profile="all")
    actual_domains = classify_work_domains(actual_text, profile="all")
    domain_score = len(expected_domains & actual_domains)
    return containment * 10.0 + domain_score * 4.0


def _inactive_track_goal_match_score(
    expected: dict[str, Any],
    goal: dict[str, Any],
) -> float:
    """Match an inactive expectation against the Goal's current identity.

    Goal ``facts`` is an audit-friendly accumulation and may intentionally
    retain the old external scope beside ``new_scope`` after an authorized
    pivot.  Treating every historical fact as current makes a valid internal
    pilot look like a still-active customer-notice/gray-release Goal.  The
    canonical Goal label and current deliverable are sufficient to detect a
    genuinely active cancelled track without reinterpreting its history.
    """
    facts = goal.get("facts") or {}
    current_identity = " ".join([
        str(goal.get("goal") or ""),
        str(goal.get("semantic_key") or ""),
        str(facts.get("deliverable") or ""),
    ])
    expected_identity = " ".join([
        str(expected.get("title") or ""),
        str(expected.get("objective") or ""),
        str(expected.get("deliverable") or ""),
    ])
    expected_artifacts = classify_artifact_identities(expected_identity)
    current_artifacts = classify_artifact_identities(current_identity)
    if expected_artifacts and expected_artifacts.isdisjoint(current_artifacts):
        return 0.0
    if not semantic_texts_match(
        expected_identity,
        current_identity,
        minimum_containment=0.35,
        minimum_shared_bigrams=2,
    ):
        return 0.0
    return _track_match_score(
        expected,
        {
            "title": goal.get("goal"),
            "objective": facts.get("deliverable"),
        },
    )


def _match_expected_executable_tracks(
    preset: dict[str, Any],
    snapshot: dict[str, Any],
) -> tuple[list[tuple[dict[str, Any], dict[str, Any]]], list[str]]:
    expected_tracks = [
        track
        for track in preset.get("expected_tracks") or []
        if str(track.get("final_state") or "") == "ready_to_dispatch"
    ]
    actual_tasks = [
        item
        for item in snapshot.get("agentTasks") or []
        if isinstance(item, dict)
        and str(item.get("status") or "")
        not in {"cancelled", "completed", "failed", "superseded"}
    ]
    unmatched = list(actual_tasks)
    matches: list[tuple[dict[str, Any], dict[str, Any]]] = []
    failures: list[str] = []
    for track in expected_tracks:
        expected_task = track.get("final_task") or {}
        candidates = sorted(
            (
                (_track_match_score(expected_task, task), task)
                for task in unmatched
            ),
            key=lambda item: item[0],
            reverse=True,
        )
        if not candidates or candidates[0][0] < 2.5:
            failures.append(
                f"track {track.get('track_key')} has no matching active AgentTask"
            )
            continue
        actual = candidates[0][1]
        unmatched.remove(actual)
        matches.append((track, actual))
    return matches, failures


def _graph_reachability(
    node_ids: set[str],
    edges: set[tuple[str, str]],
) -> set[tuple[str, str]]:
    reachable = set(edges)
    changed = True
    while changed:
        changed = False
        additions = {
            (left, right)
            for left, middle in reachable
            for source, right in reachable
            if middle == source and left != right
        }
        additions = {
            edge for edge in additions
            if edge[0] in node_ids and edge[1] in node_ids
        }
        if not additions.issubset(reachable):
            reachable.update(additions)
            changed = True
    return reachable


def _match_user_plan_graph_nodes(
    track: dict[str, Any],
    expected: dict[str, Any],
    graph: dict[str, Any],
) -> tuple[dict[str, str], list[str]]:
    """Map gold semantic nodes to runtime nodes without relying on draft IDs."""
    track_key = str(track.get("track_key") or "")
    nodes = [item for item in graph.get("nodes") or [] if isinstance(item, dict)]
    actual_by_id = {str(item.get("id") or ""): item for item in nodes}
    expected_ids = [str(item) for item in expected.get("nodes") or []]
    expected_plan = (
        ((track.get("final_task") or {}).get("user_execution_plan") or {})
        .get("subtasks") or []
    )
    expected_descriptions = {
        str(item.get("id") or ""): item
        for item in expected_plan
        if isinstance(item, dict) and item.get("id")
    }
    expected_assignments = {
        str(key): str(value)
        for key, value in (expected.get("assignments") or {}).items()
    }
    actual_assignments = {
        str(key): str(value)
        for key, value in ((graph.get("metadata") or {}).get("assignments") or {}).items()
    }
    failures: list[str] = []
    if len(expected_ids) != len(actual_by_id):
        failures.append(
            f"track {track_key} changed user plan node count: "
            f"expected={len(expected_ids)} actual={len(actual_by_id)}"
        )

    unmatched = set(actual_by_id)
    mapping: dict[str, str] = {}
    for expected_id in expected_ids:
        expected_node = expected_descriptions.get(expected_id) or {}
        expected_record = {
            "title": expected_node.get("label"),
            "objective": expected_node.get("objective"),
            "deliverable": expected_node.get("deliverable"),
        }
        candidates: list[tuple[float, str]] = []
        for actual_id in unmatched:
            actual_node = actual_by_id[actual_id]
            actual_record = {
                "title": actual_node.get("label"),
                "objective": actual_node.get("objective"),
                "deliverable": actual_node.get("deliverable"),
            }
            score = _track_match_score(expected_record, actual_record)
            if expected_id == actual_id:
                score += 1000.0
            expected_agent = expected_assignments.get(expected_id)
            if expected_agent and actual_assignments.get(actual_id) == expected_agent:
                score += 100.0
            candidates.append((score, actual_id))
        if not candidates:
            failures.append(f"track {track_key} omitted user plan node {expected_id}")
            continue
        score, actual_id = max(candidates, key=lambda item: item[0])
        if score < 2.5:
            failures.append(
                f"track {track_key} has no semantic match for user plan node {expected_id}"
            )
            continue
        mapping[expected_id] = actual_id
        unmatched.remove(actual_id)

    if unmatched:
        failures.append(
            f"track {track_key} added unsupported user plan nodes: {sorted(unmatched)!r}"
        )
    return mapping, failures


def _evaluate_multi_track_graphs(
    *,
    preset: dict[str, Any],
    snapshot: dict[str, Any],
    dispatches: list[dict[str, Any]],
) -> dict[str, Any]:
    matches, failures = _match_expected_executable_tracks(preset, snapshot)
    warnings: list[str] = []
    decompositions = {
        str(item.get("track_key") or ""): item
        for item in preset.get("expected_decompositions") or []
        if isinstance(item, dict)
    }
    selected_task_ids: list[str] = []
    selected_dispatch_ids: list[str] = []
    graph_node_count = 0
    for track, task in matches:
        track_key = str(track.get("track_key") or "")
        task_id = str(task.get("id") or "")
        selected_task_ids.append(task_id)
        if str(task.get("status") or "") == "planning_blocked":
            failures.append(f"track {track_key} multi-Agent planning was blocked")
            continue
        dispatch = next(
            (
                item
                for item in dispatches
                if str(item.get("agent_task_id") or "") == task_id
                and isinstance((item.get("plan") or {}).get("graph"), dict)
            ),
            None,
        )
        if dispatch is None:
            failures.append(f"track {track_key} has no persisted execution graph")
            continue
        selected_dispatch_ids.append(str(dispatch.get("id") or ""))
        plan = dispatch["plan"]
        graph = plan["graph"]
        graph_node_count += len(graph.get("nodes") or [])
        allowed_families = {
            str(value)
            for source in (
                preset,
                track,
                track.get("final_task") or {},
            )
            for value in source.get("allowed_additional_task_families") or []
            if str(value).strip()
        }
        failures.extend(_validate_task_family_fidelity(
            expected=track.get("final_task") or {},
            actual=task,
            graph=graph,
            allowed_additional_families=allowed_families,
        ))
        failures.extend(_validate_final_graph_freshness(
            preset=preset,
            snapshot=snapshot,
            agent_task=task,
            graph=graph,
            dispatch=dispatch,
        ))
        expected = decompositions.get(track_key) or {}
        strategy = str(expected.get("planning_strategy") or "")
        planner_meta = plan.get("planner_meta") or {}
        llm_planner_required = (
            strategy == "llm_planned"
            or expected.get("llm_planner_required") is True
        )
        if llm_planner_required:
            if not planner_meta.get("llm_called"):
                failures.append(f"track {track_key} did not use the required LLM planner")
        if planner_meta.get("usedMock") or planner_meta.get("used_mock"):
            failures.append(f"track {track_key} used mock planning")

        nodes = graph.get("nodes") or []
        node_ids = {str(item.get("id") or "") for item in nodes}
        edges = {
            (str(item.get("from") or ""), str(item.get("to") or ""))
            for item in graph.get("edges") or []
            if isinstance(item, dict)
        }
        node_mapping: dict[str, str] = {}
        if strategy in {"user_defined", "user_guided"}:
            node_mapping, mapping_failures = _match_user_plan_graph_nodes(
                track,
                expected,
                graph,
            )
            failures.extend(mapping_failures)
            expected_nodes = {str(item) for item in expected.get("nodes") or []}
            expected_edges = {
                (str(item[0]), str(item[1]))
                for item in expected.get("edges") or []
                if isinstance(item, list) and len(item) == 2
            }
            mapped_expected_edges = {
                (node_mapping[left], node_mapping[right])
                for left, right in expected_edges
                if left in node_mapping and right in node_mapping
            }
            expected_reachability = _graph_reachability(
                set(node_mapping.values()),
                mapped_expected_edges,
            )
            actual_reachability = _graph_reachability(node_ids, edges)
            if (
                len(node_mapping) == len(expected_nodes)
                and actual_reachability != expected_reachability
            ):
                failures.append(
                    f"track {track_key} changed user plan topology: "
                    f"expected={sorted(expected_reachability)!r} "
                    f"actual={sorted(actual_reachability)!r}"
                )
        for edge in graph.get("edges") or []:
            if not isinstance(edge, dict):
                continue
            if edge.get("from") not in node_ids or edge.get("to") not in node_ids:
                failures.append(f"track {track_key} has dangling edge: {edge}")

        actual_assignments = (graph.get("metadata") or {}).get("assignments") or {}
        expected_assignments = expected.get("assignments") or {}
        if strategy in {"user_defined", "user_guided"}:
            for node_id, agent_id in expected_assignments.items():
                actual_node_id = node_mapping.get(str(node_id))
                actual_agent = actual_assignments.get(actual_node_id) if actual_node_id else None
                if str(actual_agent or "") != str(agent_id):
                    failures.append(
                        f"track {track_key} assignment mismatch for {node_id}: "
                        f"expected={agent_id} actual={actual_agent}"
                    )
        else:
            # An autonomous planner may choose different but equivalent node
            # identifiers.  Agent coverage is invariant; draft node IDs are not.
            missing_agents = sorted(
                {str(value) for value in expected_assignments.values()}
                - {str(value) for value in actual_assignments.values()}
            )
            if missing_agents:
                failures.append(
                    f"track {track_key} omitted required specialist Agents: "
                    + ", ".join(missing_agents)
                )

    inactive_tracks = [
        track
        for track in preset.get("expected_tracks") or []
        if str(track.get("final_state") or "")
        in {"cancelled", "deferred", "merged_into_parent"}
    ]
    active_tasks = [
        item
        for item in snapshot.get("agentTasks") or []
        if isinstance(item, dict)
        and str(item.get("id") or "") not in selected_task_ids
        and str(item.get("status") or "")
        not in {"cancelled", "completed", "failed", "superseded"}
    ]
    for track in inactive_tracks:
        expected_task = track.get("final_task") or {}
        if any(
            _track_match_score(expected_task, task) >= 4.0
            for task in active_tasks
        ):
            failures.append(
                f"inactive track {track.get('track_key')} still has an active AgentTask"
            )
        matching_active_goals = [
            goal
            for goal in snapshot.get("goalTracks") or []
            if isinstance(goal, dict)
            and str(goal.get("status") or "")
            not in {"cancelled", "completed", "failed", "superseded"}
            and _inactive_track_goal_match_score(expected_task, goal) >= 4.0
        ]
        if matching_active_goals:
            failures.append(
                f"inactive track {track.get('track_key')} still has active Goal "
                "state: "
                + ", ".join(
                    str(goal.get("id") or "")
                    for goal in matching_active_goals
                )
            )

    return {
        "failures": failures,
        "warnings": warnings,
        "selected_task_ids": selected_task_ids,
        "selected_dispatch_ids": selected_dispatch_ids,
        "graph_node_count": graph_node_count,
    }


_GRAPH_FRESHNESS_FIELDS = (
    "title",
    "objective",
    "deliverable",
    "deadline",
    "scope",
    "inputs",
    "execution_steps",
    "acceptance_criteria",
    "constraints",
    "dependencies",
    "risks",
    "evidence_message_ids",
)


def _latest_provenance_message_id(
    preset: dict[str, Any],
    agent_task: dict[str, Any],
) -> str | None:
    message_positions = {
        str(item.get("id") or ""): index
        for index, item in enumerate(preset.get("messages") or [])
        if isinstance(item, dict) and item.get("id")
    }
    material_actions = {
        "created",
        "refreshed",
        "coalesced_committed_task",
        "coalesced_goal_planning_into_formal_task",
        "goal_revision_refreshed",
    }
    candidates = [
        str(item.get("message_id") or "")
        for item in agent_task.get("provenance_history") or []
        if isinstance(item, dict)
        and str(item.get("record_action") or "") in material_actions
        and str(item.get("message_id") or "") in message_positions
    ]
    if not candidates:
        return None
    return max(candidates, key=message_positions.__getitem__)


def _expected_complex_source_message_ids(
    preset: dict[str, Any],
) -> set[str]:
    return {
        str(item.get("source_message_id") or "")
        for item in preset.get("expected_agent_tasks") or []
        if isinstance(item, dict)
        and not str(item.get("target_agent") or "").strip()
        and str(item.get("source_message_id") or "").strip()
    }


def _validate_final_graph_freshness(
    *,
    preset: dict[str, Any],
    snapshot: dict[str, Any],
    agent_task: dict[str, Any],
    graph: dict[str, Any],
    dispatch: dict[str, Any],
    expected_source_message_ids: set[str] | None = None,
) -> list[str]:
    """Verify that planning consumed the newest authoritative task revision."""
    failures: list[str] = []
    graph_input = graph.get("input") if isinstance(graph.get("input"), dict) else {}
    task_evidence = {
        str(item) for item in agent_task.get("evidence_message_ids") or []
    }
    graph_evidence = {
        str(item) for item in graph_input.get("evidence_message_ids") or []
    }
    required_message_ids = set(expected_source_message_ids or set())
    latest_provenance_id = _latest_provenance_message_id(preset, agent_task)
    if latest_provenance_id:
        required_message_ids.add(latest_provenance_id)

    source_task_id = str(agent_task.get("source_task_id") or "")
    formal_task = next(
        (
            item
            for item in snapshot.get("tasks") or []
            if isinstance(item, dict)
            and str(item.get("id") or "") == source_task_id
        ),
        None,
    )
    formal_evidence = {
        str(item) for item in (formal_task or {}).get("evidence_message_ids") or []
    }
    for message_id in sorted(required_message_ids):
        if message_id not in task_evidence:
            failures.append(
                f"latest authoritative message {message_id} is absent from AgentTask evidence"
            )
        if message_id not in graph_evidence:
            failures.append(
                f"latest authoritative message {message_id} is absent from graph input evidence"
            )
        if formal_task is not None and message_id not in formal_evidence:
            failures.append(
                f"latest authoritative message {message_id} is absent from formal Task evidence"
            )

    refresh_message_id = str(agent_task.get("refresh_message_id") or "")
    if latest_provenance_id and refresh_message_id:
        message_positions = {
            str(item.get("id") or ""): index
            for index, item in enumerate(preset.get("messages") or [])
            if isinstance(item, dict) and item.get("id")
        }
        if (
            latest_provenance_id in message_positions
            and refresh_message_id in message_positions
            and message_positions[refresh_message_id]
            < message_positions[latest_provenance_id]
        ):
            failures.append(
                "AgentTask refresh pointer regressed behind its latest material provenance: "
                f"refresh={refresh_message_id} latest={latest_provenance_id}"
            )

    for field_name in _GRAPH_FRESHNESS_FIELDS:
        task_value = agent_task.get(field_name)
        graph_value = graph_input.get(field_name)
        if task_value != graph_value:
            failures.append(
                f"execution graph input is stale for {field_name}: "
                f"task={task_value!r} graph={graph_value!r}"
            )

    if str(graph_input.get("source_agent_task_id") or "") != str(
        agent_task.get("id") or ""
    ):
        failures.append("execution graph source_agent_task_id does not match AgentTask")
    if source_task_id and str(graph_input.get("source_task_id") or "") != source_task_id:
        failures.append("execution graph source_task_id does not match AgentTask lineage")

    frozen_revision = str(dispatch.get("source_revision") or "")
    current_revision = agent_task_revision(agent_task)
    if frozen_revision and frozen_revision != current_revision:
        failures.append(
            "persisted dispatch revision is stale: "
            f"dispatch={frozen_revision} task={current_revision}"
        )
    return failures


def _validate_expected_goal_dispatches(
    *,
    preset: dict[str, Any],
    dispatches: list[dict[str, Any]],
) -> list[str]:
    """Reject executable Goal work not authorized by the golden scenario."""
    expected = {
        str(item.get("source_message_id") or ""): item
        for item in preset.get("expected_agent_tasks") or []
        if isinstance(item, dict)
        and str(item.get("target_agent") or "").strip()
        and str(item.get("source_message_id") or "").strip()
    }
    if not expected:
        return []
    member_ids_by_name = {
        member_name(member).casefold(): str(
            member.get("id")
            or member.get("memberId")
            or member.get("agentId")
            or ""
        )
        for member in preset.get("group_members") or []
        if isinstance(member, dict) and member_name(member)
    }
    matched_active: dict[str, list[str]] = {}
    failures: list[str] = []
    for dispatch in dispatches:
        if not str(dispatch.get("event_type") or "").startswith(
            "gm.goal-execution."
        ):
            continue
        if str(dispatch.get("status") or "") in {
            "cancelled", "canceled", "failed", "superseded",
        }:
            continue
        graph = (dispatch.get("plan") or {}).get("graph") or {}
        graph_input = graph.get("input") or {}
        evidence_ids = {
            str(item) for item in graph_input.get("evidence_message_ids") or []
        }
        source_matches = [
            message_id for message_id in expected
            if message_id in evidence_ids
        ]
        if len(source_matches) != 1:
            failures.append(
                "unexpected or ambiguous Goal execution dispatch "
                f"{dispatch.get('id')}: evidence={sorted(evidence_ids)!r}"
            )
            continue
        source_id = source_matches[0]
        matched_active.setdefault(source_id, []).append(
            str(dispatch.get("id") or "")
        )
        expected_agent = str(expected[source_id].get("target_agent") or "")
        allowed_agent_ids = {
            expected_agent,
            member_ids_by_name.get(expected_agent.casefold(), ""),
        } - {""}
        actual_agent_ids = {
            str(value)
            for value in ((graph.get("metadata") or {}).get("assignments") or {}).values()
        }
        if not actual_agent_ids.intersection(allowed_agent_ids):
            failures.append(
                f"Goal dispatch {dispatch.get('id')} for {source_id} used "
                f"{sorted(actual_agent_ids)!r}, expected {expected_agent}"
            )
    for source_id, dispatch_ids in matched_active.items():
        if len(dispatch_ids) > 1:
            failures.append(
                f"source message {source_id} has multiple active Goal dispatches: "
                + ", ".join(dispatch_ids)
            )
    return failures


def _evaluate(
    *,
    preset: dict[str, Any],
    snapshot: dict[str, Any],
    receipts: list[dict[str, Any]],
    outbox: list[dict[str, Any]],
    dispatches: list[dict[str, Any]],
) -> dict[str, Any]:
    failures: list[str] = []
    warnings: list[str] = []

    fallback_receipts = [
        item for item in receipts if item.get("fallbackReason")
    ]
    if fallback_receipts:
        fallback_batch_count = len({
            item.get("batchId") or item.get("receiptId")
            for item in fallback_receipts
        })
        warnings.append(
            f"{fallback_batch_count} batch(es), covering "
            f"{len(fallback_receipts)} receipts, used the strict-serial safety fallback"
        )
    llm_calls = snapshot.get("llmCalls") or []
    real_calls = [
        item for item in llm_calls
        if not (item.get("usedMock") or item.get("used_mock"))
        and str(item.get("provider") or "").casefold() != "mock"
    ]
    if not real_calls:
        failures.append("no real intent LLM call was recorded")
    task_records = snapshot.get("tasks") or []
    if isinstance(task_records, dict):
        task_records = list(task_records.values())
    task_status_by_id = {
        str(item.get("id") or ""): str(item.get("status") or "active")
        for item in task_records
        if isinstance(item, dict) and item.get("id")
    }
    terminal_task_statuses = {
        "cancelled", "canceled", "completed", "failed", "superseded",
    }
    active_goal_owners_by_task: dict[str, list[str]] = {}
    for goal in snapshot.get("goalTracks") or []:
        if not isinstance(goal, dict) or str(goal.get("status") or "") in {
            "cancelled", "completed", "failed", "superseded",
        }:
            continue
        active_task_refs = sorted({
            str(ref.get("id") or "")
            for ref in goal.get("task_refs") or []
            if isinstance(ref, dict)
            and str(ref.get("type") or "") == "task"
            and str(ref.get("id") or "")
            and task_status_by_id.get(str(ref.get("id") or ""), "active")
            not in terminal_task_statuses
        })
        if len(active_task_refs) > 1:
            failures.append(
                "one active Goal owns multiple formal Task identities: "
                f"{goal.get('id')}->{','.join(active_task_refs)}"
            )
        goal_id = str(goal.get("id") or "").strip()
        for task_id in active_task_refs:
            if goal_id:
                active_goal_owners_by_task.setdefault(task_id, []).append(goal_id)
    for task_id, goal_ids in active_goal_owners_by_task.items():
        if len(goal_ids) > 1:
            failures.append(
                "one formal Task is owned by multiple active Goals: "
                f"{task_id}->{','.join(sorted(goal_ids))}"
            )
    active_agent_tasks_by_source: dict[str, list[str]] = {}
    for agent_task in snapshot.get("agentTasks") or []:
        if not isinstance(agent_task, dict) or str(agent_task.get("status") or "") in {
            "cancelled", "completed", "failed", "superseded",
        }:
            continue
        source_task_id = str(agent_task.get("source_task_id") or "").strip()
        agent_task_id = str(agent_task.get("id") or "").strip()
        if source_task_id and agent_task_id:
            active_agent_tasks_by_source.setdefault(source_task_id, []).append(
                agent_task_id
            )
    for source_task_id, agent_task_ids in active_agent_tasks_by_source.items():
        if len(agent_task_ids) > 1:
            failures.append(
                "one formal Task owns multiple active AgentTask envelopes: "
                f"{source_task_id}->{','.join(sorted(agent_task_ids))}"
            )
    failures.extend(_validate_expected_goal_dispatches(
        preset=preset,
        dispatches=dispatches,
    ))

    failed_receipts = [
        item for item in receipts if str(item.get("status") or "") == "failed"
    ]
    if failed_receipts:
        failures.append(
            "message processing failed: "
            + ", ".join(str(item.get("messageId") or "") for item in failed_receipts)
        )
    nonterminal_receipts = [
        item
        for item in receipts
        if str(item.get("status") or "") not in TERMINAL_RECEIPTS
    ]
    if nonterminal_receipts:
        failures.append(
            "message processing did not reach a terminal state: "
            + ", ".join(
                str(item.get("messageId") or "")
                for item in nonterminal_receipts
            )
        )

    silent_ids = set(preset.get("expected_silent_message_ids") or [])
    noisy_outbox = [
        item
        for item in outbox
        if str((item.get("payload") or {}).get("sourceMessageId") or "")
        in silent_ids
        and item.get("eventType") in {
            "gm.collaboration.requested",
            *DISPATCH_REQUEST_EVENTS,
        }
    ]
    if noisy_outbox:
        failures.append(
            "silent/social messages triggered external work: "
            + ", ".join(
                str((item.get("payload") or {}).get("sourceMessageId"))
                for item in noisy_outbox
            )
        )

    non_executable_ids = set(
        preset.get("expected_non_executable_message_ids") or []
    )
    unexpected_execution = [
        item
        for item in outbox
        if str((item.get("payload") or {}).get("sourceMessageId") or "")
        in non_executable_ids
        and item.get("eventType") in DISPATCH_REQUEST_EVENTS
    ]
    if unexpected_execution:
        failures.append(
            "risk/context-only messages triggered task execution: "
            + ", ".join(sorted({
                str((item.get("payload") or {}).get("sourceMessageId") or "")
                for item in unexpected_execution
            }))
        )

    forbidden_task_sources = set(
        preset.get("expected_no_agent_task_message_ids") or []
    )
    unexpected_agent_tasks = _unexpected_agent_tasks_for_messages(
        snapshot,
        forbidden_task_sources,
    )
    if unexpected_agent_tasks:
        failures.append(
            "messages declared as context/self-work created AgentTask envelopes: "
            + ", ".join(
                f"{item['source_message_id']}->{item['task_id']}[{item['status']}]"
                for item in unexpected_agent_tasks
            )
        )

    pending_dispatch_requests = [
        item
        for item in outbox
        if item.get("eventType") in DISPATCH_REQUEST_EVENTS
        and item.get("status") == "pending"
    ]
    if pending_dispatch_requests:
        failures.append(
            f"{len(pending_dispatch_requests)} executable outbox events remain pending"
        )

    collaboration_counts: dict[tuple[str, str], int] = {}
    for item in outbox:
        if item.get("eventType") != "gm.collaboration.requested":
            continue
        payload = item.get("payload") or {}
        if not isinstance(payload, dict):
            continue
        key = (
            str(payload.get("sourceMessageId") or ""),
            str(payload.get("goalId") or ""),
        )
        if not all(key):
            continue
        collaboration_counts[key] = collaboration_counts.get(key, 0) + 1
    duplicate_collaboration = sorted(
        f"{message_id}->{goal_id}"
        for (message_id, goal_id), count in collaboration_counts.items()
        if count > 1
    )
    if duplicate_collaboration:
        failures.append(
            "one inbound message emitted multiple collaboration replies for "
            "the same Goal: " + ", ".join(duplicate_collaboration)
        )

    # A message must not enter both the canonical Goal execution path and the
    # legacy AgentTask planning/dispatch path.  Both are independently
    # authorizable by the Dispatcher, so dual projection is a duplicate-work
    # risk even if neither has been authorized yet.
    goal_execution_sources = {
        str((item.get("payload") or {}).get("sourceMessageId") or "")
        for item in outbox
        if item.get("eventType") == "gm.goal-execution.requested"
    }
    agent_task_execution_sources = {
        str((item.get("payload") or {}).get("sourceMessageId") or "")
        for item in outbox
        if item.get("eventType") in {
            "gm.agent-task.planning-requested",
            "gm.agent-task.dispatch-requested",
        }
    }
    duplicate_projection_sources = sorted(
        value
        for value in goal_execution_sources & agent_task_execution_sources
        if value
    )
    if duplicate_projection_sources:
        failures.append(
            "messages entered both Goal execution and AgentTask execution paths: "
            + ", ".join(duplicate_projection_sources)
        )

    invalid_task_projections = _invalid_goal_execution_projections(snapshot)
    if invalid_task_projections:
        failures.append(
            "formal tasks claimed unrelated Goal execution ownership: "
            + ", ".join(invalid_task_projections)
        )

    duplicate_agent_tasks = _duplicate_active_agent_task_pairs(snapshot)
    if duplicate_agent_tasks:
        failures.append(
            "multiple active AgentTasks represent the same logical work: "
            + ", ".join(duplicate_agent_tasks)
        )

    candidate_task_ids = {
        str(item.get("id") or ""): str(
            item.get("target_task_id") or item.get("merged_task_id") or ""
        )
        for item in snapshot.get("candidates") or []
        if isinstance(item, dict) and item.get("id")
    }
    unbound_formal_envelopes = [
        item
        for item in snapshot.get("agentTasks") or []
        if isinstance(item, dict)
        and str(item.get("status") or "")
        not in {"cancelled", "completed", "failed", "superseded"}
        and candidate_task_ids.get(str(item.get("source_track_id") or ""))
        and str(item.get("source_task_id") or "")
        != candidate_task_ids.get(str(item.get("source_track_id") or ""))
    ]
    if unbound_formal_envelopes:
        failures.append(
            "active AgentTasks were not rebound from Candidate to formal Task: "
            + ", ".join(
                str(item.get("id") or "")
                for item in unbound_formal_envelopes
            )
        )

    raw_tasks = snapshot.get("tasks") or []
    formal_tasks = (
        list(raw_tasks.values()) if isinstance(raw_tasks, dict) else raw_tasks
    )
    composite_tasks = [
        item
        for item in formal_tasks
        if isinstance(item, dict)
        and any(
            "cross_scope_bundle" in set(history.get("reason_codes") or [])
            for history in item.get("history") or []
            if isinstance(history, dict)
        )
    ]
    # Evidence shared by more than one formal Task is not an identity signal.
    # A single authorization utterance can intentionally confirm several
    # independent plans, so using that message to infer that one Goal was
    # absorbed by every Task it mentions creates a false lifecycle failure.
    # Keep the invariant strict for task-exclusive historical evidence.
    formal_task_evidence_frequency: dict[str, int] = {}
    for formal_task in formal_tasks:
        if not isinstance(formal_task, dict):
            continue
        for evidence_id in {
            str(item)
            for item in formal_task.get("evidence_message_ids") or []
            if item
        }:
            formal_task_evidence_frequency[evidence_id] = (
                formal_task_evidence_frequency.get(evidence_id, 0) + 1
            )
    active_component_goals: list[str] = []
    non_absorbable_goal_kinds = {
        "scheduled_action",
        "one_shot_action",
        "informational_query",
        "realtime_query",
        "business_lookup",
        "privileged_action",
    }
    for task in composite_tasks:
        task_id = str(task.get("id") or "")
        task_evidence = {
            str(item)
            for item in task.get("evidence_message_ids") or []
            if item and formal_task_evidence_frequency.get(str(item), 0) == 1
        }
        if not task_id or not task_evidence:
            continue
        for goal in snapshot.get("goalTracks") or []:
            if not isinstance(goal, dict) or str(goal.get("status") or "") in {
                "cancelled", "completed", "failed", "superseded",
            }:
                continue
            if str(goal.get("semantic_kind") or "") in non_absorbable_goal_kinds:
                continue
            refs = goal.get("task_refs") or []
            if {"type": "task", "id": task_id} in refs:
                continue
            goal_evidence = {
                str(item)
                for item in goal.get("evidence_message_ids") or []
                if item
            }
            if goal_evidence & task_evidence:
                active_component_goals.append(
                    f"{goal.get('id')}->{task_id}"
                )
    if active_component_goals:
        failures.append(
            "composite formal Tasks left explicitly cited component Goals active: "
            + ", ".join(sorted(set(active_component_goals)))
        )

    invalid_goal_lifecycles = _invalid_agent_task_goal_lifecycles(snapshot)
    if invalid_goal_lifecycles:
        failures.append(
            "completed AgentTasks still belong to active Goals: "
            + ", ".join(invalid_goal_lifecycles)
        )

    commands = _effective_execution_commands(snapshot)
    planned_agent_names = {
        str(assignment.get("agent_name") or "")
        for dispatch in dispatches
        for assignment in (dispatch.get("plan") or {}).get("assignments") or []
        if isinstance(assignment, dict)
    }
    for track in preset.get("expected_tracks") or []:
        expected_task = track.get("final_task") or {}
        expected_owner = str(expected_task.get("owner") or "").strip()
        if expected_owner:
            matched = [
                item
                for item in commands
                if str((item.get("executor") or {}).get("name") or "")
                == expected_owner
            ]
            if not matched and expected_owner not in planned_agent_names:
                failures.append(
                    f"track {track.get('track_key')} has no effective command for {expected_owner}"
                )

    checkpoint_hits: dict[str, bool] = {}
    for checkpoint in preset.get("checkpoints") or []:
        message_id = str(checkpoint.get("after_message_id") or "")
        accepted_message_ids = {
            message_id,
            *(
                str(value)
                for value in checkpoint.get("accepted_source_message_ids") or []
                if str(value).strip()
            ),
        }
        hits = [
            item
            for item in outbox
            if any(
                _is_checkpoint_reminder(item, source_message_id)
                or _is_checkpoint_mitigation(item, source_message_id)
                for source_message_id in accepted_message_ids
            )
        ]
        human_mitigation_ids = {
            str(value)
            for value in checkpoint.get("accepted_human_mitigation_message_ids") or []
            if str(value).strip()
        }
        human_mitigation = _has_completed_human_mitigation(
            receipts,
            human_mitigation_ids,
        )
        checkpoint_hits[message_id] = bool(hits or human_mitigation)
        if not hits and not human_mitigation:
            failures.append(f"checkpoint {message_id} emitted no ownership/risk reminder")

    executable_tracks = [
        track
        for track in preset.get("expected_tracks") or []
        if str(track.get("final_state") or "") == "ready_to_dispatch"
    ]
    is_multi_track = (
        not bool(preset.get("expected_agent_task"))
        and bool(executable_tracks)
    )
    if is_multi_track:
        multi_track = _evaluate_multi_track_graphs(
            preset=preset,
            snapshot=snapshot,
            dispatches=dispatches,
        )
        failures.extend(multi_track["failures"])
        warnings.extend(multi_track["warnings"])
        selected_task_ids = multi_track["selected_task_ids"]
        selected_dispatch_ids = multi_track["selected_dispatch_ids"]
        return {
            "passed": not failures,
            "failures": failures,
            "warnings": warnings,
            "metrics": {
                "message_count": len(receipts),
                "batch_count": len({
                    item.get("batchId") for item in receipts if item.get("batchId")
                }),
                "intent_analysis_record_count": len(real_calls),
                "intent_llm_call_count": sum(
                    int(item.get("provider_call_count") or 0)
                    for item in real_calls
                ),
                "fallback_receipt_count": len(fallback_receipts),
                "goal_count": len(snapshot.get("goalTracks") or []),
                "agent_task_count": len(snapshot.get("agentTasks") or []),
                "dispatch_count": len(dispatches),
                "graph_node_count": multi_track["graph_node_count"],
                "checkpoint_hits": checkpoint_hits,
            },
            "selected_agent_task_id": (
                selected_task_ids[0] if selected_task_ids else None
            ),
            "selected_agent_task_ids": selected_task_ids,
            "selected_dispatch_id": (
                selected_dispatch_ids[0] if selected_dispatch_ids else None
            ),
            "selected_dispatch_ids": selected_dispatch_ids,
        }

    members = list(preset.get("group_members") or [])
    has_agent_expectation = bool(
        preset.get("expected_agent_task")
        or preset.get("expected_decompositions")
        or executable_tracks
    )
    human_coordination_mode = bool(
        members
        and not has_configured_agent(members)
        and not has_agent_expectation
    )
    if human_coordination_mode:
        agent_tasks = [
            item
            for item in snapshot.get("agentTasks") or []
            if isinstance(item, dict)
        ]
        if agent_tasks:
            failures.append(
                "human-only group created AgentTask envelopes: "
                + ", ".join(str(item.get("id") or "") for item in agent_tasks)
            )
        if dispatches:
            failures.append("human-only group produced Agent dispatch records")
        execution_outbox = [
            item
            for item in outbox
            if item.get("eventType") in DISPATCH_REQUEST_EVENTS
        ]
        if execution_outbox:
            failures.append("human-only group emitted Agent execution requests")

        members_by_name = {
            member_name(member): member
            for member in members
            if isinstance(member, dict) and member_name(member)
        }
        gm_request_ids = {
            str(item.get("id") or "")
            for item in preset.get("messages") or []
            if re.search(
                r"@\s*GM\b|GM\s*Agent",
                str(item.get("text") or ""),
                re.I,
            )
            and member_actor_type(
                members_by_name.get(str(item.get("author") or ""), {})
            ) != "system"
        }
        replied_ids = {
            str((item.get("payload") or {}).get("sourceMessageId") or "")
            for item in outbox
            if item.get("eventType") == "gm.collaboration.requested"
            and isinstance(item.get("payload"), dict)
        }
        missing_replies = sorted(gm_request_ids - replied_ids)
        if missing_replies:
            failures.append(
                "explicit GM state requests received no group response: "
                + ", ".join(missing_replies)
            )
        internal_state_request_ids = {
            str(item.get("id") or "")
            for item in preset.get("messages") or []
            if str(item.get("id") or "") in gm_request_ids
            and is_internal_work_state_inquiry_text(item.get("text") or "")
        }
        replies_by_source: dict[str, list[str]] = {}
        for item in outbox:
            if item.get("eventType") != "gm.collaboration.requested":
                continue
            payload = item.get("payload") or {}
            if not isinstance(payload, dict):
                continue
            source_id = str(payload.get("sourceMessageId") or "")
            content = str(
                payload.get("content")
                or payload.get("messageDraft")
                or payload.get("message_draft")
                or ""
            )
            replies_by_source.setdefault(source_id, []).append(content)
        unavailable_state_replies = sorted(
            source_id
            for source_id in internal_state_request_ids
            if replies_by_source.get(source_id)
            and all(
                re.search(
                    r"(?:没有|无).{0,8}(?:可执行|可用).{0,8}Agent|"
                    r"暂时不能处理|无法处理|能力不可用",
                    content,
                    re.I,
                )
                for content in replies_by_source[source_id]
            )
        )
        if unavailable_state_replies:
            failures.append(
                "read-only GM state requests were answered as execution "
                "capability failures: " + ", ".join(unavailable_state_replies)
            )
        opened_state_goals = sorted({
            source_id
            for goal in snapshot.get("goalTracks") or []
            if isinstance(goal, dict)
            for history in goal.get("history") or []
            if isinstance(history, dict)
            for source_id in [str(history.get("message_id") or "")]
            if source_id in internal_state_request_ids
            and (
                str(history.get("operation") or "") == "open"
                or str((history.get("mutation") or {}).get("change_type") or "")
                == "goal_opened"
            )
        })
        if opened_state_goals:
            failures.append(
                "read-only GM state requests opened executable Goal tracks: "
                + ", ".join(opened_state_goals)
            )
        return {
            "passed": not failures,
            "evaluation_mode": "human_coordination",
            "failures": failures,
            "warnings": warnings,
            "metrics": {
                "message_count": len(receipts),
                "batch_count": len({
                    item.get("batchId") for item in receipts if item.get("batchId")
                }),
                "intent_analysis_record_count": len(real_calls),
                "intent_llm_call_count": sum(
                    int(item.get("provider_call_count") or 0)
                    for item in real_calls
                ),
                "fallback_receipt_count": len(fallback_receipts),
                "goal_count": len(snapshot.get("goalTracks") or []),
                "agent_task_count": len(agent_tasks),
                "dispatch_count": len(dispatches),
                "graph_node_count": 0,
                "checkpoint_hits": checkpoint_hits,
            },
            "selected_agent_task_id": None,
            "selected_dispatch_id": None,
        }

    complex_task = _select_complex_agent_task(preset, snapshot)
    graph: dict[str, Any] | None = None
    graph_dispatch: dict[str, Any] | None = None
    if complex_task is None:
        failures.append("no autonomous multi-Agent task was created")
    else:
        status = str(complex_task.get("status") or "")
        if status == "planning_blocked":
            failures.append(
                "multi-Agent planning was blocked: "
                + str(complex_task.get("planning_error") or "unknown")
            )
        expected = preset.get("expected_agent_task") or {}
        expected_domains = _expected_execution_domains(preset)
        actual_domains = classify_work_domains(
            " ".join([
                str(complex_task.get("objective") or ""),
                str(complex_task.get("title") or ""),
                str(complex_task.get("deliverable") or ""),
                *[str(item) for item in complex_task.get("scope") or []],
            ]),
            profile="execution",
        )
        expected_deadline = str(expected.get("deadline") or "")
        source_id = next(
            (
                item.get("source_message_id")
                for item in preset.get("expected_agent_tasks") or []
                if not item.get("target_agent")
            ),
            None,
        )
        source_message = next(
            (
                item for item in preset.get("messages") or []
                if item.get("id") == source_id
            ),
            None,
        )
        normalized_expected_deadline = (
            _resolve_relative_deadline(
                expected_deadline,
                str(source_message.get("timestamp")),
            )
            if source_message
            else None
        )
        if (
            normalized_expected_deadline
            and str(complex_task.get("deadline") or "")
            != normalized_expected_deadline
        ):
            failures.append(
                "deadline mismatch: expected "
                f"{normalized_expected_deadline}, got {complex_task.get('deadline')}"
            )

        graph_dispatch = next(
            (
                item
                for item in dispatches
                if str(item.get("agent_task_id") or "")
                == str(complex_task.get("id") or "")
                and isinstance((item.get("plan") or {}).get("graph"), dict)
            ),
            None,
        )
        if graph_dispatch is None:
            failures.append("Dispatcher produced no persisted execution graph")
        else:
            graph = graph_dispatch["plan"]["graph"]
            planner_meta = graph_dispatch["plan"].get("planner_meta") or {}
            if not planner_meta.get("llm_called"):
                failures.append("autonomous task graph did not use a real LLM planner")
            if planner_meta.get("usedMock") or planner_meta.get("used_mock"):
                failures.append("autonomous task graph used mock planning")
            failures.extend(_validate_final_graph_freshness(
                preset=preset,
                snapshot=snapshot,
                agent_task=complex_task,
                graph=graph,
                dispatch=graph_dispatch,
                expected_source_message_ids=(
                    _expected_complex_source_message_ids(preset)
                ),
            ))
        allowed_families = {
            str(value)
            for source in (preset, expected)
            for value in source.get("allowed_additional_task_families") or []
            if str(value).strip()
        }
        failures.extend(_validate_task_family_fidelity(
            expected=expected,
            actual=complex_task,
            graph=graph,
            allowed_additional_families=allowed_families,
        ))

        forbidden_terms = [
            str(item)
            for item in expected.get("forbidden_terms") or []
            if str(item).strip()
        ]
        if forbidden_terms:
            final_text = _track_text(complex_task)
            for term in forbidden_terms:
                if term.casefold() in final_text.casefold():
                    failures.append(
                        f"AgentTask contains forbidden unsupported term: {term}"
                    )
        required_term_groups = [
            [str(term) for term in group if str(term).strip()]
            for group in expected.get("required_term_groups") or []
            if isinstance(group, list)
        ]
        if required_term_groups:
            final_text = _track_text(complex_task).casefold()
            for alternatives in required_term_groups:
                if alternatives and not any(
                    term.casefold() in final_text
                    for term in alternatives
                ):
                    failures.append(
                        "AgentTask lost required final instruction; expected one of: "
                        + ", ".join(alternatives)
                    )
        required_instruction_concepts = [
            str(concept)
            for concept in expected.get("required_instruction_concepts") or []
            if str(concept).strip()
        ]
        if required_instruction_concepts:
            final_text = _track_text(complex_task)
            for concept in required_instruction_concepts:
                if not _instruction_concept_is_present(concept, final_text):
                    failures.append(
                        "AgentTask lost required instruction concept: " + concept
                    )

        graph_domains = classify_work_domains(
            " ".join(
                str(capability)
                for node in (graph or {}).get("nodes") or []
                if isinstance(node, dict)
                for capability in (
                    (node.get("metadata") or {}).get("required_capabilities") or []
                )
            ),
            profile="execution",
        )
        missing_domains = sorted(
            expected_domains - (actual_domains | graph_domains)
        )
        if missing_domains:
            failures.append(
                "task and execution graph lost business domains: "
                + ", ".join(missing_domains)
            )

    expected_decompositions = preset.get("expected_decompositions") or []
    expected_assignments = (
        expected_decompositions[0].get("assignments") or {}
        if expected_decompositions
        else {}
    )
    if graph is not None and expected_assignments:
        actual_agents = set((graph.get("metadata") or {}).get("assignments", {}).values())
        expected_agents = set(expected_assignments.values())
        missing_agents = sorted(expected_agents - actual_agents)
        if missing_agents:
            failures.append(
                "execution graph omitted required specialist Agents: "
                + ", ".join(missing_agents)
            )
        allowed_additional_agents = {
            str(value)
            for value in preset.get("allowed_additional_agent_ids") or []
        }
        unexpected_agents = sorted(
            actual_agents - expected_agents - allowed_additional_agents
        )
        if unexpected_agents:
            planning_strategy = str(
                expected_decompositions[0].get("planning_strategy") or ""
            )
            strict_agent_set = bool(
                preset.get("strict_agent_set")
                or planning_strategy in {"user_defined", "user_guided"}
            )
            member_by_id = {
                str(member.get("id") or ""): member
                for member in preset.get("group_members") or []
                if isinstance(member, dict) and member.get("id")
            }
            ungrounded_agents: list[str] = []
            for agent_id in unexpected_agents:
                member = member_by_id.get(agent_id) or {}
                capabilities = {
                    str(capability.get("id") or ""): capability
                    for capability in (
                        (member.get("metadata") or {}).get("capabilities") or []
                    )
                    if isinstance(capability, dict) and capability.get("id")
                }
                assigned_nodes = [
                    node
                    for node in graph.get("nodes") or []
                    if isinstance(node, dict)
                    and ((graph.get("metadata") or {}).get("assignments") or {}).get(
                        str(node.get("id") or "")
                    ) == agent_id
                ]
                grounded = bool(assigned_nodes)
                for node in assigned_nodes:
                    node_text = " ".join([
                        str(node.get("id") or ""),
                        str(node.get("label") or ""),
                        str((node.get("agent") or {}).get("prompt") or ""),
                    ]).casefold()
                    required = (
                        (node.get("metadata") or {}).get("required_capabilities")
                        or []
                    )
                    for capability_id in required:
                        capability = capabilities.get(str(capability_id))
                        descriptor = " ".join([
                            str((capability or {}).get("id") or capability_id),
                            str((capability or {}).get("name") or ""),
                            str((capability or {}).get("description") or ""),
                        ]).casefold()
                        if not _capability_is_grounded(
                            str(capability_id).casefold(),
                            descriptor,
                            node_text,
                        ):
                            grounded = False
                if not grounded:
                    ungrounded_agents.append(agent_id)
            if strict_agent_set or ungrounded_agents:
                failures.append(
                    "execution graph added unexpected specialist Agents: "
                    + ", ".join(
                        unexpected_agents if strict_agent_set else ungrounded_agents
                    )
                )
            else:
                warnings.append(
                    "autonomous graph added evidence-grounded specialist Agents: "
                    + ", ".join(unexpected_agents)
                )
        nodes = graph.get("nodes") or []
        node_ids = {str(item.get("id") or "") for item in nodes}
        for edge in graph.get("edges") or []:
            if not isinstance(edge, dict):
                continue
            if edge.get("from") not in node_ids or edge.get("to") not in node_ids:
                failures.append(f"graph has dangling edge: {edge}")

    return {
        "passed": not failures,
        "failures": failures,
        "warnings": warnings,
        "metrics": {
            "message_count": len(receipts),
            "batch_count": len({
                item.get("batchId") for item in receipts if item.get("batchId")
            }),
            "intent_analysis_record_count": len(real_calls),
            "intent_llm_call_count": sum(
                int(item.get("provider_call_count") or 0)
                for item in real_calls
            ),
            "fallback_receipt_count": len(fallback_receipts),
            "goal_count": len(snapshot.get("goalTracks") or []),
            "agent_task_count": len(snapshot.get("agentTasks") or []),
            "dispatch_count": len(dispatches),
            "graph_node_count": len((graph or {}).get("nodes") or []),
            "checkpoint_hits": checkpoint_hits,
        },
        "selected_agent_task_id": (
            complex_task.get("id") if complex_task else None
        ),
        "selected_dispatch_id": (
            graph_dispatch.get("id") if graph_dispatch else None
        ),
    }


def main() -> int:
    args = _args()
    preset_path, preset = _load_preset(args.preset)
    gm_url = args.gm_url.rstrip("/")
    dispatcher_url = args.dispatcher_url.rstrip("/")
    run_token = uuid.uuid4().hex
    group_id = f"acceptance-{preset['id']}-{run_token[:12]}"
    members = list(preset.get("group_members") or [])
    started_at = datetime.now().astimezone().isoformat()
    with httpx.Client(timeout=httpx.Timeout(60)) as client:
        _request(client, "GET", f"{gm_url}/healthz")
        _request(client, "GET", f"{dispatcher_url}/health")
        if args.model:
            _request(
                client,
                "POST",
                f"{gm_url}/api/models",
                json={"model": args.model},
            )
        created = _request(
            client,
            "POST",
            f"{gm_url}/api/v1/groups",
            json={
                "tenantId": "gmagent-real-acceptance",
                "platform": "gm-chat-simulator",
                "groupId": group_id,
                "displayName": f"Acceptance: {preset.get('title')}",
                "members": members,
                "metadata": {
                    "source": "realistic-acceptance-runner",
                    "presetId": preset.get("id"),
                    "freshRealRun": True,
                },
            },
        )
        group_key = str((created.get("group") or {}).get("groupKey") or "")
        if not group_key:
            raise RuntimeError("group creation returned no groupKey")
        receipts: list[dict[str, Any]] = []
        for index, message in enumerate(preset.get("messages") or []):
            receipt = _request(
                client,
                "POST",
                f"{gm_url}/api/v1/im/events",
                json=_event(
                    preset=preset,
                    group_id=group_id,
                    run_token=run_token,
                    index=index,
                    message=message,
                    members=members,
                ),
            )
            receipts.append({
                "receiptId": receipt.get("receiptId"),
                "messageId": message.get("id"),
                "status": receipt.get("status") or "queued",
            })
            time.sleep(max(0, args.enqueue_gap_ms) / 1000)
        deadline = time.monotonic() + max(30, args.timeout_seconds)
        receipts = _wait_receipts(
            client,
            gm_url,
            receipts,
            deadline=deadline,
        )
        # Dispatcher planning begins only after the AgentTask outbox event is
        # consumed.  Give it an independent window; reusing the message-ingest
        # deadline makes a healthy late plan look like a product failure.
        planning_deadline = time.monotonic() + max(
            30,
            args.planning_timeout_seconds,
        )
        snapshot, dispatches = _wait_planning(
            client,
            gm_url,
            dispatcher_url,
            group_key,
            deadline=planning_deadline,
        )
        outbox = _all_outbox(client, gm_url, group_key)
        evaluation = _evaluate(
            preset=preset,
            snapshot=snapshot,
            receipts=receipts,
            outbox=outbox,
            dispatches=dispatches,
        )

    report = {
        "schema_version": "1.0",
        "run_type": "fresh_real_long_chat_acceptance",
        "preset_id": preset.get("id"),
        "preset_path": str(preset_path.resolve()),
        "group_key": group_key,
        "group_id": group_id,
        "run_token": run_token,
        "force_mock": False,
        "started_at": started_at,
        "completed_at": datetime.now().astimezone().isoformat(),
        "evaluation": evaluation,
        "receipts": receipts,
        "tasks": snapshot.get("tasks") or {},
        "agent_tasks": snapshot.get("agentTasks") or [],
        "goal_tracks": snapshot.get("goalTracks") or [],
        "llm_calls": snapshot.get("llmCalls") or [],
        "processing_batches": snapshot.get("processingBatches") or [],
        "dispatches": dispatches,
        "outbox": outbox,
    }
    output = (
        Path(args.output)
        if args.output
        else ROOT / "data" / "acceptance_runs" / (
            f"{preset['id']}-{run_token[:12]}.json"
        )
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(json.dumps({
        "passed": evaluation["passed"],
        "groupKey": group_key,
        "report": str(output.resolve()),
        "failures": evaluation["failures"],
        "metrics": evaluation["metrics"],
    }, ensure_ascii=False, indent=2))
    return 0 if evaluation["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
