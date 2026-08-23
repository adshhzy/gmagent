from __future__ import annotations

"""LLM adjudication for the narrow permission-vs-start semantic boundary."""

import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from ..openai_compatible_chat import normalize_json_output
from ..structured_llm import run_structured_skill
from .contracts import UnifiedMessageObservationV6
from .execution_directive_review_gate import directive_review_indexes


INSTRUCTIONS = """
你只复核当前消息究竟是“现在开始实际产出/继续执行”，还是“仅确认方向或规格”。不得规划动作、选择 Agent 或改变任务事实。

- proceed_now：当前作者明确命令开始、继续、直接推进、完成或在期限前把 A/B/C 汇总成可交付结果；即使未点名 GM/Agent，分头提供材料也不等于有人承诺最终整合。
- permission_only：只认可方向，或只补范围、格式、页数、期限、接收人、验收；请求“先建议/先推荐”也属于仅许可。具名人类明确承诺完成最终交付时也保持 permission_only。

对照：
- “X 前把来源、洞察、文章和销售版都收齐，直接按这个推进”=proceed_now+explicit_start。
- “报告必须是 Word/PPT/十页，两份口径一致”=permission_only+approval_only。
- “信息齐了，可以交 Agent；请先给执行建议”=permission_only+approval_only。

逐项依据当前原文和最近上下文裁决。只输出 Schema 对象；reason 简述原文证据，不得引用案例名或字段答案暗示。
""".strip()


class DirectiveDecision(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    delta_index: int = Field(ge=0)
    directive: Literal["proceed_now", "permission_only"]
    trigger: Literal["explicit_start", "explicit_continue", "approval_only"]
    reason: str = Field(min_length=1, max_length=300)
    confidence: float = Field(ge=0, le=1)


class DirectiveReview(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    message_id: str = Field(min_length=1)
    decisions: tuple[DirectiveDecision, ...]


SCHEMA: dict[str, Any] = {
    "type": "object", "additionalProperties": False,
    "required": ["message_id", "decisions"],
    "properties": {
        "message_id": {"type": "string", "minLength": 1},
        "decisions": {"type": "array", "minItems": 1, "items": {
            "type": "object", "additionalProperties": False,
            "required": [
                "delta_index", "directive", "trigger", "reason", "confidence",
            ],
            "properties": {
                "delta_index": {"type": "integer", "minimum": 0},
                "directive": {"type": "string", "enum": [
                    "proceed_now", "permission_only",
                ]},
                "trigger": {"type": "string", "enum": [
                    "explicit_start", "explicit_continue", "approval_only",
                ]},
                "reason": {"type": "string", "minLength": 1, "maxLength": 300},
                "confidence": {"type": "number", "minimum": 0, "maximum": 1},
            },
        }},
    },
}


async def review_execution_directive(
    payload: dict[str, Any],
    observation: UnifiedMessageObservationV6,
    *,
    model: str,
    force_mock: bool,
) -> tuple[UnifiedMessageObservationV6, dict[str, Any]]:
    indexes = directive_review_indexes(observation)
    if not indexes:
        return observation, {}
    message = next(
        (item for item in payload.get("messages") or []
         if item.get("message_id") == observation.message_id),
        {"message_id": observation.message_id},
    )
    review_payload = {
        "message": message,
        "recent_messages": payload.get("recent_messages") or [],
        "group_directory": payload.get("group_directory") or [],
        "work_items": payload.get("work_items") or [],
        "deltas": [
            {"delta_index": index, **observation.task_deltas[index].model_dump(mode="json")}
            for index in indexes
        ],
    }

    def parse(raw: str) -> DirectiveReview:
        result = DirectiveReview.model_validate(json.loads(normalize_json_output(raw)))
        if result.message_id != observation.message_id:
            raise ValueError("execution directive review message_id mismatch")
        if (
            len(result.decisions) != len(indexes)
            or {item.delta_index for item in result.decisions} != set(indexes)
        ):
            raise ValueError("execution directive review must cover eligible deltas exactly")
        if any(
            (item.directive == "proceed_now") !=
            (item.trigger in {"explicit_start", "explicit_continue"})
            for item in result.decisions
        ):
            raise ValueError("execution directive review trigger is incoherent")
        return result

    result, meta = await run_structured_skill(
        review_payload,
        instructions=INSTRUCTIONS,
        output_name="gm_agent_execution_directive_review_v6",
        output_schema=SCHEMA,
        parse_output=parse,
        model=model,
        force_mock=force_mock,
        mock_factory=lambda _: DirectiveReview(
            message_id=observation.message_id,
            decisions=tuple(DirectiveDecision(
                delta_index=index, directive="permission_only",
                trigger="approval_only", reason="mock preserves permission", confidence=1,
            ) for index in indexes),
        ),
        tool_description="Adjudicate whether a confirmed task instruction starts now.",
        retry_limit=1,
    )
    decisions = {item.delta_index: item for item in result.decisions}
    deltas = list(observation.task_deltas)
    for index, decision in decisions.items():
        existing = deltas[index]
        triggers = tuple(dict.fromkeys((
            *(item for item in existing.execution_triggers
              if item not in {"deadline_only", "approval_only"}),
            decision.trigger,
        )))
        deltas[index] = existing.model_copy(update={
            "execution_triggers": triggers,
            "execution_trigger": decision.trigger,
            "execution_directive": decision.directive,
        })
    return observation.model_copy(update={"task_deltas": deltas}), {
        **meta,
        "provider_call_count": 1,
        "semantic_invocation_count": 1,
        "execution_directive_review_count": 1,
        "execution_directive_review": [item.model_dump(mode="json") for item in result.decisions],
    }
__all__ = ["review_execution_directive"]
