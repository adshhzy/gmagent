from __future__ import annotations

import json
import os
from typing import Any

from gmagent.maos_task_graph import (
    graph_contract_sha256,
    graph_sha256,
    validate_maos_task_graph,
)
from gmagent.storage import IntegrationStorage

from .contracts import ScenarioPlan, ScenarioRun
from .reporting import (
    REPORT_ENVELOPE_VERSION,
    natural_report_prompt,
)


SCENARIO_EXECUTION_EVENT = "gm.scenario.execution.requested"
SCENARIO_EXECUTION_REVISION_EVENT = "gm.scenario.execution.revision-requested"
SCENARIO_EXECUTION_CANCEL_EVENT = "gm.scenario.execution.cancel-requested"


def compile_scenario_execution_plan(run: ScenarioRun) -> ScenarioPlan:
    """Translate a locked business SOP plan into the existing MAOS DAG contract.

    The translation is deterministic and deliberately contains no planner/LLM
    call.  The business plan remains the audit source of truth while this graph
    is the execution-core projection used by the existing durable dispatcher.
    """

    source_nodes = {
        str(node.get("id")): node
        for node in run.plan.graph.get("nodes") or []
        if isinstance(node, dict) and node.get("id")
    }
    participant_node_ids = dict(
        (run.plan.graph.get("metadata") or {}).get("participant_node_ids") or {}
    )
    if set(participant_node_ids) != {
        participant.member_id for participant in run.participants
    }:
        raise ValueError("scenario participant snapshot does not match SOP report nodes")

    report_nodes: list[dict[str, Any]] = []
    for participant in run.participants:
        source_id = str(participant_node_ids[participant.member_id])
        source = source_nodes.get(source_id)
        if source is None or source.get("operation") != "collect_status_report":
            raise ValueError(
                f"scenario participant {participant.member_id} has no report node"
            )
        prompt = natural_report_prompt(
            str(source.get("prompt") or ""),
            min_chars=run.parameters.report_min_chars,
            max_chars=run.parameters.report_max_chars,
        )
        agent = _graph_agent(participant.execution, prompt=prompt)
        report_nodes.append({
            "id": source_id,
            "label": f"{participant.display_name} 汇报",
            "type": "agent",
            "operation": "agent_task",
            "deps": [],
            "join": "all",
            "max_visits": 1,
            "max_attempts": 1,
            "timeout_seconds": float(run.parameters.report_timeout_seconds),
            "agent": agent,
            "metadata": {
                "gmagent_member_id": participant.member_id,
                "gmagent_member_name": participant.display_name,
                "scenario_run_id": run.id,
                "scenario_role": "participant_report",
                "result_policy": "standard_agent_message",
                "opening_ack": True,
                "report_contract_version": REPORT_ENVELOPE_VERSION,
                "report_min_chars": run.parameters.report_min_chars,
                "report_max_chars": run.parameters.report_max_chars,
                "requester_user_id": run.requester.id,
                "context_policy": {
                    "retrieval_scope": "shared_requester_agent_channels",
                    "query_class": "conversation_discovery",
                    "source_scope": "channel",
                    "include_origin_channel": False,
                    "fallback_hours": 24,
                    "max_source_channels": 5,
                    "max_messages_per_channel": 10,
                },
            },
        })

    report_ids = [node["id"] for node in report_nodes]
    source_synthesis = source_nodes.get("synthesize")
    if source_synthesis is None:
        raise ValueError("scenario SOP has no synthesis node")
    coordinator = next(
        participant
        for participant in run.participants
        if participant.member_id == run.coordinator_agent_id
    )
    synthesis_prompt = _synthesis_execution_prompt(
        str(source_synthesis.get("prompt") or ""),
        minimum_success_ratio=run.minimum_success_ratio,
    )
    synthesis_node = {
        "id": "synthesize",
        "label": "汇总晨会报告",
        "type": "agent",
        "operation": "agent_task",
        "deps": report_ids,
        "join": "all",
        "max_visits": 1,
        "max_attempts": 1,
        "timeout_seconds": _synthesis_timeout_seconds(coordinator.execution),
        "agent": _graph_agent(coordinator.execution, prompt=synthesis_prompt),
        "metadata": {
            "gmagent_member_id": coordinator.member_id,
            "gmagent_member_name": coordinator.display_name,
            "scenario_run_id": run.id,
            "scenario_role": "synthesis",
            "minimum_success_ratio": run.minimum_success_ratio,
        },
    }
    # Present standups as an ordered round-robin. Besides matching the visible
    # meeting semantics, this avoids flooding one shared runtime with every
    # participant request at once.
    for index, node in enumerate(report_nodes):
        node["deps"] = [] if index == 0 else [report_ids[index - 1]]
    nodes = [*report_nodes, synthesis_node]
    graph = {
        "id": f"scenario-{run.id}-r{run.revision}",
        "name": str(run.plan.graph.get("name") or run.scenario_type),
        "graph_type": "dag",
        "input": {
            **dict(run.plan.graph.get("input") or {}),
            "tenant_id": run.tenant_id,
            "group_key": run.group_key,
            "source_message_id": run.source_message_id,
            "requester_user_id": run.requester.id,
            "scenario_plan_id": run.plan.id,
            "scenario_plan_sha256": run.plan.graph_sha256,
            "report_deadline": run.report_deadline.isoformat(),
            "result_policy": {
                "mode": "all_settled_natural_language_envelopes",
                "report_contract_version": REPORT_ENVELOPE_VERSION,
                "minimum_success_ratio": run.minimum_success_ratio,
            },
        },
        "start": report_ids[0],
        "default_join": "all",
        "max_total_visits": len(nodes),
        "execution_policy": {
            "mode": "serial",
            "max_concurrent_nodes": 1,
        },
        "metadata": {
            "producer": "gmagent.scenarios.execution",
            "producer_version": "1.1",
            "task_graph_contract_sha256": graph_contract_sha256(),
            "planning_mode": "multi_agent" if len(report_nodes) > 1 else "single_agent",
            "planning_strategy": "sop_compiled",
            "plan_origin": "sop",
            "topology_policy": "locked",
            "plan_version": run.revision,
            "scenario_run_id": run.id,
            "scenario_type": run.scenario_type,
            "sop_id": run.sop_id,
            "sop_version": run.sop_version,
            "sop_sha256": run.sop_sha256,
            "participant_node_ids": participant_node_ids,
            "terminal_nodes": ["synthesize"],
            "assignments": {
                **{
                    participant_node_ids[item.member_id]: item.member_id
                    for item in run.participants
                },
                "synthesize": coordinator.member_id,
            },
        },
        "nodes": nodes,
        "edges": [
            *[
                {
                    "from": report_ids[index - 1],
                    "to": report_ids[index],
                    "kind": "dependency",
                    "label": (
                        f"{report_ids[index - 1]} 完成后由 "
                        f"{report_ids[index]} 汇报"
                    ),
                }
                for index in range(1, len(report_ids))
            ],
            *[
                {
                    "from": report_id,
                    "to": "synthesize",
                    "kind": "dependency",
                    "label": f"{report_id} 输出进入晨会汇总",
                }
                for report_id in report_ids
            ],
        ],
    }
    validate_maos_task_graph(graph)
    digest = graph_sha256(graph)
    return ScenarioPlan(
        id=f"scenario_execution_plan_{digest[:20]}",
        scenarioRunId=run.id,
        scenarioType=run.scenario_type,
        sopId=run.sop_id,
        sopVersion=run.sop_version,
        sopSha256=run.sop_sha256,
        graph=graph,
        graphSha256=digest,
    )


class ScenarioExecutionBridge:
    """Publish precompiled scenario DAGs into the normal task dispatcher."""

    def __init__(self, integration_store: IntegrationStorage) -> None:
        self.integration_store = integration_store

    def dispatch(self, run: ScenarioRun) -> tuple[str, ScenarioPlan]:
        execution_plan = compile_scenario_execution_plan(run)
        payload = self._execution_payload(run, execution_plan)
        dedupe_key = (
            f"scenario-execution:{run.id}:r{run.revision}:"
            f"{execution_plan.graph_sha256}"
        )
        outbox_id = self.integration_store.enqueue_once(
            run.group_key,
            "task",
            SCENARIO_EXECUTION_EVENT,
            payload,
            dedupe_key=dedupe_key,
        )
        return outbox_id, execution_plan

    def revise(
        self,
        run: ScenarioRun,
        *,
        replaces_execution_id: str | None,
        reason: str,
        action: str,
    ) -> tuple[str, ScenarioPlan]:
        execution_plan = compile_scenario_execution_plan(run)
        payload = self._execution_payload(run, execution_plan)
        payload["control"] = {
            "action": action,
            "reason": reason,
            "replacesExecutionId": replaces_execution_id,
        }
        outbox_id = self.integration_store.enqueue_once(
            run.group_key,
            "task",
            SCENARIO_EXECUTION_REVISION_EVENT,
            payload,
            dedupe_key=(
                f"scenario-execution-revision:{run.id}:r{run.revision}:"
                f"{execution_plan.graph_sha256}"
            ),
        )
        return outbox_id, execution_plan

    def cancel(
        self,
        run: ScenarioRun,
        *,
        event_id: str,
        reason: str,
        actor: dict[str, Any],
    ) -> str:
        payload = {
            "schemaVersion": "1.0",
            "group": {
                "tenantId": run.tenant_id,
                "groupKey": run.group_key,
            },
            "scenarioRun": self._run_snapshot(run),
            "control": {
                "action": "cancel",
                "eventId": event_id,
                "reason": reason,
                "actor": actor,
                "targetExecutionId": run.execution_id,
            },
        }
        return self.integration_store.enqueue_once(
            run.group_key,
            "task",
            SCENARIO_EXECUTION_CANCEL_EVENT,
            payload,
            dedupe_key=f"scenario-execution-cancel:{run.id}:{event_id}",
        )

    def publish_approved(self, run: ScenarioRun) -> list[str]:
        """Complete approval without creating a second IM delivery path."""
        return []

    @classmethod
    def _execution_payload(
        cls,
        run: ScenarioRun,
        execution_plan: ScenarioPlan,
    ) -> dict[str, Any]:
        return {
            "schemaVersion": "1.0",
            "group": {
                "tenantId": run.tenant_id,
                "groupKey": run.group_key,
                "members": [
                    {
                        "id": participant.member_id,
                        "displayName": participant.display_name,
                        "actorType": "agent",
                        "roles": participant.roles,
                        "metadata": {"execution": participant.execution},
                    }
                    for participant in run.participants
                ],
            },
            "scenarioRun": cls._run_snapshot(run),
            "scenarioPlan": execution_plan.model_dump(mode="json", by_alias=True),
            "dispatchPolicy": {
                "autoSubmit": True,
                "planningMode": "precompiled_sop",
            },
        }

    @staticmethod
    def _run_snapshot(run: ScenarioRun) -> dict[str, Any]:
        return {
            "id": run.id,
            "revision": run.revision,
            "scenarioType": run.scenario_type,
            "sopId": run.sop_id,
            "sopVersion": run.sop_version,
            "sopSha256": run.sop_sha256,
            "sourceMessageId": run.source_message_id,
            "project": run.parameters.project.model_dump(mode="json"),
            "executionId": run.execution_id,
        }


def _graph_agent(execution: dict[str, Any], *, prompt: str) -> dict[str, Any]:
    agent = json.loads(json.dumps(execution, ensure_ascii=False))
    if not str(agent.get("backend") or "").strip():
        raise ValueError("scenario participant execution backend is required")
    agent.setdefault("context_policy", "provided_context_only")
    agent.setdefault("artifact_transfer_mode", "inline")
    agent["prompt"] = prompt
    return agent


def _synthesis_execution_prompt(prompt: str, *, minimum_success_ratio: float) -> str:
    return (
        f"{prompt}\n"
        "读取所有上游参与者的标准任务结果；使用各结果的 message 自然语言正文，"
        "failed 只能列为失败，不能补写内容。\n"
        "汇总应保持成员归属和原意，不要在正文前加当前 Agent 的名字和冒号。\n"
        f"成功比例不得低于 {minimum_success_ratio:.4f}；不足时明确标记无法形成有效晨会汇总。\n"
        "遵循运行时统一输出契约；其中 message 字段只放可直接发送到群里的自然语言晨会汇总，"
        "不要在 message 中嵌套 JSON 或第二层结果协议。"
    )


def _synthesis_timeout_seconds(execution: dict[str, Any]) -> float:
    try:
        configured = float(execution.get("timeout_seconds") or 300)
    except (TypeError, ValueError):
        configured = 300
    return max(30.0, min(configured, 1800.0))


def _max_concurrent_nodes() -> int:
    try:
        configured = int(os.getenv("GM_TASK_GRAPH_MAX_CONCURRENCY", "4"))
    except ValueError:
        configured = 4
    return max(1, min(configured, 32))


__all__ = [
    "SCENARIO_EXECUTION_EVENT",
    "SCENARIO_EXECUTION_CANCEL_EVENT",
    "SCENARIO_EXECUTION_REVISION_EVENT",
    "ScenarioExecutionBridge",
    "compile_scenario_execution_plan",
]
