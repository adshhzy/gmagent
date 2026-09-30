"""Create and process a realistic multi-intent visualization demo.

The runner deliberately uses the production IM event endpoint with
``forceMock=false``.  It does not pre-fill recognized goals or tasks: every
visible workstream must be produced by the configured intent model and the
normal state merger.
"""

from __future__ import annotations

import argparse
import json
import time
import uuid
from pathlib import Path
from typing import Any

import httpx


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SCENARIO = ROOT / "presets" / "realistic_long_hc_developer_day.json"
TERMINAL = {"completed", "failed", "superseded", "cancelled"}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--gm-url", default="http://127.0.0.1:3030")
    parser.add_argument("--scenario", type=Path, default=DEFAULT_SCENARIO)
    parser.add_argument("--timeout-seconds", type=int, default=900)
    parser.add_argument("--enqueue-gap-ms", type=int, default=90)
    parser.add_argument("--output", type=Path)
    return parser.parse_args()


def request(
    client: httpx.Client,
    method: str,
    url: str,
    **kwargs: Any,
) -> dict[str, Any]:
    response: httpx.Response | None = None
    last_error: httpx.TransportError | None = None
    for attempt in range(1, 5):
        try:
            response = client.request(method, url, **kwargs)
            if response.status_code not in {408, 425, 429, 500, 502, 503, 504}:
                break
        except httpx.TransportError as exc:
            last_error = exc
        if attempt < 4:
            time.sleep(0.25 * (2 ** (attempt - 1)))
    if response is None:
        raise RuntimeError(
            f"{method} {url} failed after transport retries: {last_error}"
        ) from last_error
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict):
        raise RuntimeError(f"{method} {url} returned non-object JSON")
    return payload


def member_name(member: dict[str, Any]) -> str:
    return str(member.get("displayName") or member.get("name") or member.get("id") or "")


def build_event(
    *,
    scenario: dict[str, Any],
    group_id: str,
    token: str,
    sequence: int,
    message: dict[str, Any],
) -> dict[str, Any]:
    members = list(scenario.get("group_members") or [])
    author = str(message.get("author") or "")
    sender = next(
        (member for member in members if member_name(member) == author),
        None,
    )
    if sender is None:
        raise RuntimeError(f"message author is absent from group roster: {author}")
    scenario_id = str(scenario.get("id") or "visualization-demo")
    return {
        "schemaVersion": "1.0",
        "eventId": f"{scenario_id}:{token}:{sequence}",
        "eventType": "message.created",
        "tenantId": "gmagent-demo",
        "platform": "gm-chat-simulator",
        "conversation": {
            "id": group_id,
            "name": scenario.get("title"),
            "conversationType": "group",
            "metadata": {
                "presetId": scenario.get("id"),
                "syntheticComposite": True,
            },
        },
        "messageId": message.get("id") or f"demo_{sequence:03d}",
        "messageVersion": 1,
        "sequence": sequence,
        "sender": sender,
        "content": {
            "contentType": "text",
            "text": str(message.get("text") or ""),
            "mentions": message.get("mentions") or [],
            "replyToMessageId": message.get("replyToMessageId"),
            "attachments": [],
            "metadata": {
                "presetId": scenario.get("id"),
                "simulatorSequence": sequence,
                "syntheticComposite": True,
            },
        },
        "members": members,
        "timestamp": message.get("timestamp"),
        "traceId": f"{scenario_id}:{token}",
        "forceMock": False,
    }


def wait_for_receipts(
    client: httpx.Client,
    gm_url: str,
    receipts: list[dict[str, Any]],
    timeout_seconds: int,
) -> list[dict[str, Any]]:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        pending = [item for item in receipts if item.get("status") not in TERMINAL]
        if not pending:
            return receipts
        for item in pending:
            current = request(
                client,
                "GET",
                f"{gm_url}/api/v1/im/events/{item['receiptId']}",
            )
            item.update(current)
        failed = [item for item in receipts if item.get("status") in {"failed", "cancelled"}]
        if failed:
            raise RuntimeError(f"intent processing failed: {failed}")
        time.sleep(0.75)
    raise TimeoutError("timed out waiting for visualization demo intent processing")


def workstream_summary(snapshot: dict[str, Any]) -> dict[str, Any]:
    raw_tasks = snapshot.get("tasks") or {}
    tasks = list(raw_tasks.values()) if isinstance(raw_tasks, dict) else list(raw_tasks)
    return {
        "messages": len(snapshot.get("messages") or []),
        "goals": [
            {
                "id": item.get("id"),
                "title": item.get("goal") or item.get("title"),
                "status": item.get("status"),
                "revision": item.get("revision"),
            }
            for item in snapshot.get("goalTracks") or []
        ],
        "candidates": [
            {
                "id": item.get("id"),
                "title": item.get("title"),
                "status": item.get("status"),
                "revision": item.get("revision"),
            }
            for item in snapshot.get("candidates") or []
        ],
        "tasks": [
            {
                "id": item.get("id"),
                "title": item.get("title"),
                "status": item.get("status"),
                "revision": item.get("revision"),
            }
            for item in tasks
            if isinstance(item, dict)
        ],
    }


def main() -> int:
    args = parse_args()
    scenario = json.loads(args.scenario.read_text(encoding="utf-8"))
    gm_url = args.gm_url.rstrip("/")
    token = uuid.uuid4().hex[:12]
    scenario_id = str(scenario.get("id") or "realistic_visualization_demo")
    scenario_slug = scenario_id.removeprefix("realistic_long_").replace("_", "-")
    group_id = f"{scenario_slug[:48]}-demo-{token}"
    with httpx.Client(timeout=httpx.Timeout(90)) as client:
        request(client, "GET", f"{gm_url}/healthz")
        created = request(
            client,
            "POST",
            f"{gm_url}/api/v1/groups",
            json={
                "tenantId": "gmagent-demo",
                "platform": "gm-chat-simulator",
                "groupId": group_id,
                "displayName": scenario.get("title") or "真实长群聊 · 多线协作演示",
                "members": scenario.get("group_members") or [],
                "metadata": {
                    "source": "realistic-multi-intent-visualization-demo",
                    "presetId": scenario.get("id"),
                    "syntheticComposite": True,
                    "visualizationDemo": True,
                },
            },
        )
        group_key = str((created.get("group") or {}).get("groupKey") or "")
        if not group_key:
            raise RuntimeError("group creation returned no groupKey")

        receipts: list[dict[str, Any]] = []
        for index, message in enumerate(scenario.get("messages") or [], start=1):
            accepted = request(
                client,
                "POST",
                f"{gm_url}/api/v1/im/events",
                json=build_event(
                    scenario=scenario,
                    group_id=group_id,
                    token=token,
                    sequence=index,
                    message=message,
                ),
            )
            receipts.append({
                "receiptId": accepted.get("receiptId"),
                "messageId": message.get("id"),
                "status": accepted.get("status") or "queued",
            })
            time.sleep(max(0, args.enqueue_gap_ms) / 1000)

        wait_for_receipts(client, gm_url, receipts, args.timeout_seconds)
        snapshot = request(
            client,
            "GET",
            f"{gm_url}/api/v1/groups/{group_key}/state",
        )
        graph = request(
            client,
            "GET",
            f"{gm_url}/api/v1/groups/{group_key}/state-graph",
            params={"scope": "all", "includeEvidence": "false", "maxNodes": 180},
        )

    result = {
        "scenario": scenario.get("id"),
        "groupKey": group_key,
        "groupId": group_id,
        "forceMock": False,
        "messageCount": len(receipts),
        "graphNodeCount": len(graph.get("nodes") or []),
        "state": workstream_summary(snapshot),
        "mapUrl": f"{gm_url}/agent-tasks?view=map&groupKey={group_key}&projection=1.3&scope=all",
        "orbitMapUrl": f"{gm_url}/agent-tasks?view=map&groupKey={group_key}&projection=1.3&scope=all&layout=orbit",
        "chatUrl": f"{gm_url}/chat-simulator?groupKey={group_key}",
    }
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(result, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
