"""Opt-in answer evidence contract: schema, model guidance, exact references only."""
from copy import deepcopy

from ..domain_contracts.answer_evidence import ANSWER_EVIDENCE_SCHEMA
from ..lifecycle_contract import selected_version
from ..lifecycle_contract.answer_scope import permits_lifecycle_answer


INSTRUCTIONS = """## 未绑定执行回执的实时询问：回答依据
先按原协作规则决定participation，再为已经决定的回答选择依据；能合法说“未核实”并不构成介入理由。
群内问句不一定是在问GM。真人之间的自然问答中，若GM没有能澄清问题的新信息、未被请求协助，也没有无人处理的即时风险，
保持原来的接话边界：留给群内人类回应，不用“我没有实时数据/请找某人确认”占位插话，不把问号或缺少确认当成高silence_risk。
已有群聊证据能澄清影响当前协作的误解/传闻时，或用户确实向GM求助时，仍按原规则判断回答价值；不能因为没有实时工具就一概静默。
本段只约束已选择回答的证据，不要求回复、不改变执行权限，也不替被点名Agent执行。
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
