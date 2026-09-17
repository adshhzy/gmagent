"""Opt-in answer evidence contract: schema, model guidance, exact references only."""
from copy import deepcopy

from ..domain_contracts.answer_evidence import ANSWER_EVIDENCE_SCHEMA
from ..lifecycle_contract import selected_version
from ..lifecycle_contract.answer_scope import permits_lifecycle_answer


INSTRUCTIONS = """## 未绑定执行回执的实时询问：回答依据
是否介入仍按原协作时机判断；本段不要求回复，不改变执行权限，也不替被点名Agent执行。
若选择direct_answer，须同时输出interaction.answer_evidence（6.9.3短键为b）：
- {"mode":"provided_context","message_ids":["实际消息ID"]}：只报告给定群聊中谁在何时说过什么、截至该消息已知什么；引用current_message/recent_messages中的精确ID。
- {"mode":"unverified"}：缺少可核实依据，只说明尚未确认/当前没有实时数据，以及可以怎样核实；不能断言实时状态。
历史说法、传闻、用户的疑问都不是最新事实证明；后来的纠正优先，未看到新确认也不代表事情一定未发生。
不得把缺少确认改说成已成功/仍失败，不编造权限已开通、天气、完成结果或未来通知承诺。
其他interaction的answer_evidence为null；静默仍为interaction=null。标记不授权执行或改变任务状态。
"""


def needs_context_answer_contract(observation, payload):
    return (
        selected_version() == "i14"
        and any(act.semantic_kind == "realtime_query" for act in observation.message_acts)
        and not permits_lifecycle_answer(observation, payload)
    )


def instructions(base, observation, payload):
    return base + "\n\n" + INSTRUCTIONS if needs_context_answer_contract(observation, payload) else base


def constrain_context_answer_schema(schema, observation, payload):
    if not needs_context_answer_contract(observation, payload):
        return
    interaction = schema["properties"]["interaction"]
    for variant in interaction.get("anyOf", [interaction]):
        if variant.get("type") != "object":
            continue
        variant["properties"]["answer_evidence"] = {
            "anyOf": [*deepcopy(ANSWER_EVIDENCE_SCHEMA["anyOf"]), {"type": "null"}],
        }
        variant["required"].append("answer_evidence")
        variant.setdefault("allOf", []).append({
            "if": {"properties": {"action": {"const": "direct_answer"}}, "required": ["action"]},
            "then": {"properties": {"answer_evidence": deepcopy(ANSWER_EVIDENCE_SCHEMA)}},
            "else": {"properties": {"answer_evidence": {"type": "null"}}},
        })


def permits_context_answer(interaction, observation, payload):
    if not needs_context_answer_contract(observation, payload):
        return False
    evidence = getattr(interaction, "answer_evidence", None)
    if evidence is None:
        return False
    if evidence.mode == "provided_context":
        messages = [payload.get("current_message") or {}, *(payload.get("recent_messages") or [])]
        known = {m["id"] for m in messages if m.get("id")}
        if not set(evidence.message_ids).issubset(known):
            raise ValueError("answer_evidence_unknown_message_id")
    return True
