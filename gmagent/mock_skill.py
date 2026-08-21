from __future__ import annotations

import re
from typing import Any

from .schema import (
    CollaborationIntent,
    GmAgentDecision,
    IntentResult,
    MessageAct,
    MessageFact,
    ModelExecutionDecision,
    StructuredTaskDescription,
    TaskEvent,
    empty_intent_result,
)


DEADLINE_PATTERN = re.compile(
    r"(今天|明天|后天|本周[一二三四五六日天五]?|这周[一二三四五六日天五]?|下周[一二三四五六日天五]?|周[一二三四五六日天]|星期[一二三四五六日天]|月底|今晚|明早|\d{1,2}[./-]\d{1,2}|\d{1,2}[:：]\d{2})",
    re.I,
)


def mock_intent_skill(payload: dict[str, Any]) -> IntentResult:
    message = payload["current_message"]
    text = str(message.get("text") or "")
    evidence = [str(message.get("id"))]

    if not text.strip():
        return empty_intent_result("empty message")

    mentions = re.findall(r"@([^\s，,。:：]+)", text)
    deadline_match = DEADLINE_PATTERN.search(text)
    deadline = deadline_match.group(0) if deadline_match else None
    owner = _extract_owner(text, mentions)
    title = _infer_task_title(text)
    risks = [_trim_reason(text)] if re.search(r"(风险|卡住|阻塞|blocked|blocker|来不及|故障|异常|bug)", text, re.I) else []
    constraints = [_trim_reason(text)] if re.search(r"(法务|财务|审批|确认|review|评审)", text, re.I) else []
    is_cancel = bool(re.search(r"(取消|暂停|先别|不要|不做|cancel)", text, re.I))
    is_change = bool(re.search(r"(改成|变更|调整|推迟|提前|换成|不行|先别)", text, re.I))
    is_risk = bool(risks)
    is_task = bool(
        re.search(
            r"(帮我|帮忙|需要|请|麻烦|推进|处理|整理|输出|提交|同步|跟进|确认|review|评审|上线|发版|发布|排查|修复|实现|接入|对接|验证|测试|设计|负责|谁来|我来|你来|卡住|风险|改成|取消|审批)",
            text,
            re.I,
        )
        or mentions
        or deadline
    )

    message_act = _mock_service_message_act(text, message)
    if message_act is not None and not _looks_like_durable_service_request(text):
        return IntentResult(
            is_task_related=False,
            message_role_in_task="irrelevant",
            message_acts=[message_act],
            task_events=[],
            collaboration_intents=[],
            should_gm_agent_speak=False,
            gm_agent_decision=GmAgentDecision(
                action="silence",
                target_scope="agent_only",
                message_draft=None,
                reason="mock extracted a non-durable service request",
                reason_codes=["no_state_change"],
                confidence=message_act.confidence,
            ),
            execution_decision=_mock_execution_decision(
                text,
                semantic_kind=message_act.semantic_kind,
            ),
        )
    if not is_task:
        return empty_intent_result("mock skill found no task signal")

    if _looks_like_agent_task_request(text):
        target_agent = _extract_target_agent(text) or _infer_target_agent(text) or "GeneralTaskAgent"
        title = _infer_task_title(text)
        return IntentResult(
            is_task_related=True,
            message_role_in_task="ask_help",
            task_events=[
                TaskEvent(
                    event_type="create",
                    operation="require_confirmation",
                    affected_fields=["title", "deliverable", "owner", "participants", "deadline", "inputs", "risk"],
                    link_type="new_intent",
                    link_id=None,
                    task_description=StructuredTaskDescription(
                        title=title,
                        objective="根据群聊上下文生成可执行交付物",
                        deliverable=title,
                        owner=target_agent,
                        participants=_unique([*mentions, str(message.get("author") or "")]),
                        deadline=deadline,
                        inputs=["群聊中已确认的背景、约束、验收标准和风险"],
                        risks=["执行前核对缺失字段"],
                    ),
                    evidence_message_ids=evidence,
                    reason_codes=["explicit_task_request", "agent_handoff_requested", "requires_human_confirmation"],
                    reason_summary="mock detected an explicit Agent task request",
                    confidence=0.9,
                )
            ],
            collaboration_intents=[
                CollaborationIntent(
                    intent_type="call_tool",
                    target_user=None,
                    target_scope="agent_only",
                    reason="mock detected a request to create an executable Agent task",
                    reason_codes=["agent_handoff_requested", "collaboration_value"],
                    urgency="medium",
                    confidence=0.9,
                )
            ],
            should_gm_agent_speak=True,
            gm_agent_decision=GmAgentDecision(
                action="create_agent_task",
                target_scope="agent_only",
                message_draft=(
                    f"任务卡：{title}\n"
                    f"执行者：{target_agent}\n"
                    "目标：根据群聊上下文生成可执行交付物。\n"
                    "输入：群聊中已确认的背景、约束、验收标准和风险。\n"
                    "验收标准：输出可直接交给目标 Agent 执行的任务描述。"
                ),
                reason="mock detected enough signal to create an Agent task",
                reason_codes=["agent_handoff_requested", "agent_task_runnable"],
                confidence=0.9,
            ),
            execution_decision=_mock_execution_decision(
                text,
                semantic_kind="durable_work",
                force_execute=True,
            ),
        )

    if _looks_like_agent_task_suggestion(text):
        target_agent = _extract_target_agent(text) or _infer_target_agent(text) or "GeneralTaskAgent"
        title = _infer_task_title(text)
        return IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            task_events=[
                TaskEvent(
                    event_type="create",
                    operation="require_confirmation",
                    affected_fields=["title", "deliverable", "owner", "participants", "deadline", "constraints", "dependency", "risk"],
                    link_type="new_intent",
                    link_id=None,
                    task_description=StructuredTaskDescription(
                        title=title,
                        objective="根据群聊上下文生成可执行交付物",
                        deliverable=title,
                        owner=target_agent,
                        participants=_unique([*mentions, str(message.get("author") or "")]),
                        deadline=deadline,
                        constraints=["群聊上下文已基本收敛"],
                        dependencies=["等待人类确认后派发"],
                        risks=["执行前复核累计上下文"],
                    ),
                    evidence_message_ids=evidence,
                    reason_codes=["consensus_reached", "agent_task_runnable", "requires_human_confirmation"],
                    reason_summary="mock detected a runnable Agent task suggestion",
                    confidence=0.86,
                )
            ],
            collaboration_intents=[
                CollaborationIntent(
                    intent_type="group_sync",
                    target_user=None,
                    target_scope="group",
                    reason="mock detected a runnable Agent task without an explicit GM request",
                    reason_codes=["agent_task_runnable", "collaboration_value"],
                    urgency="medium",
                    confidence=0.86,
                )
            ],
            should_gm_agent_speak=True,
            gm_agent_decision=GmAgentDecision(
                action="suggest_agent_task",
                target_scope="group",
                message_draft=(
                    f"当前任务信息已基本完整，建议交给 {target_agent} 执行。请确认是否执行：\n"
                    f"任务卡：{title}\n"
                    f"执行者：{target_agent}\n"
                    "目标：根据群聊上下文生成可执行交付物。\n"
                    "输入：群聊中已确认的背景、约束、验收标准和风险。\n"
                    "验收标准：输出可直接交给目标 Agent 执行的任务描述。"
                ),
                reason="mock detected enough context for a proactive Agent execution suggestion",
                reason_codes=["agent_task_runnable", "collaboration_value"],
                confidence=0.86,
            ),
            execution_decision=ModelExecutionDecision(
                action="skip",
                kind="none",
                context_mode="full_context",
                reason_codes=["agent_task_suggestion_only"],
                reason="mock found a suggestion but no current execution request",
                confidence=0.86,
            ),
        )

    if is_cancel:
        event_type = "cancel"
        role = "cancel_task"
    elif is_risk:
        event_type = "block"
        role = "raise_risk"
    elif owner:
        event_type = "assign"
        role = "assign_owner"
    elif deadline or is_change:
        event_type = "deadline_change"
        role = "set_deadline"
    else:
        event_type = "create"
        role = "new_task"

    if event_type == "cancel" or is_change:
        confidence = 0.68
    elif owner and deadline:
        confidence = 0.92
    elif owner or deadline:
        confidence = 0.84
    else:
        confidence = 0.72

    sensitive = bool(owner or deadline or is_cancel or is_change)
    should_speak = sensitive and confidence < 0.8
    operation = "require_confirmation" if should_speak else "propose_update"

    return IntentResult(
        is_task_related=True,
        message_role_in_task=role,  # type: ignore[arg-type]
        task_events=[
            TaskEvent(
                event_type=event_type,  # type: ignore[arg-type]
                operation=operation,  # type: ignore[arg-type]
                affected_fields=_infer_affected_fields(owner, deadline, risks, constraints, is_cancel),
                link_type="new_intent",
                link_id=None,
                task_description=StructuredTaskDescription(
                    title=title,
                    deliverable=title,
                    owner=owner,
                    participants=_unique([*mentions, str(message.get("author") or "")]),
                    deadline=deadline,
                    constraints=constraints,
                    dependencies=[],
                    risks=risks,
                ),
                evidence_message_ids=evidence,
                reason_codes=_mock_reason_codes(owner, deadline, is_risk, is_cancel, should_speak),
                reason_summary="mock skill heuristic result",
                confidence=confidence,
            )
        ],
        collaboration_intents=[
            CollaborationIntent(
                intent_type="ask_clarification" if should_speak else "no_action",
                target_user=None,
                target_scope="group" if should_speak else "agent_only",
                reason="sensitive task field may need explicit confirmation"
                if should_speak
                else "task event can be merged without GM speaking",
                reason_codes=["requires_human_confirmation"] if should_speak else ["explicit_task_request"],
                urgency="high" if is_risk else "medium",
                confidence=confidence,
            )
        ],
        should_gm_agent_speak=should_speak,
        gm_agent_decision=GmAgentDecision(
            action="ask_clarification" if should_speak else "update_task",
            target_scope="group" if should_speak else "agent_only",
            message_draft="这里涉及任务关键信息变更，需要确认后再更新状态。" if should_speak else None,
            reason="mock skill generated local decision",
            reason_codes=["requires_human_confirmation"] if should_speak else ["explicit_task_request"],
            confidence=confidence,
        ),
        execution_decision=_mock_execution_decision(
            text,
            semantic_kind="durable_work",
        ),
    )


def _mock_execution_decision(
    text: str,
    *,
    semantic_kind: str,
    force_execute: bool = False,
) -> ModelExecutionDecision:
    """Test-only structured execution verdict; production uses the LLM field."""

    normalized = str(text or "").strip()
    explicit = force_execute or bool(re.search(
        r"^\s*@\S+\s*(?:请|帮我|帮忙|麻烦|给我|替我|总结|分析|生成|创建|"
        r"整理|查询|修改|修复|排查|执行|输出|列出|撰写|导出|制作|把|将)"
        r"|^\s*(?:@\S+\s*)?(?:agent|ai|助手|智能助手)\s*[,，:：]"
        r"|^\s*(?:请|帮我|帮忙|麻烦|给我|替我|总结|分析|生成|创建|"
        r"整理|查询|修改|修复|执行|输出|列出|撰写|导出|制作|把|将|"
        r"please\b|could\s+you\b|can\s+you\b|would\s+you\b)",
        normalized,
        re.I,
    ))
    if not explicit:
        return ModelExecutionDecision(
            action="skip",
            request_target="unspecified",
            addressing_basis="none",
            kind="none",
            context_mode="current_message_only",
            reason_codes=["mock_no_explicit_execution_request"],
            reason="mock found no explicit request to the system or Agent",
            confidence=0.9,
        )
    kind_map = {
        "scheduled_action": "scheduled",
        "task_update": "task_update",
        "durable_work": "durable",
        "transformation_request": "durable",
        "one_shot_action": "one_shot",
    }
    kind = kind_map.get(semantic_kind, "query")
    full_context = bool(
        kind in {"durable", "task_update"}
        or re.search(r"(上面|之前|历史|继续|文件|附件|表格|报告|文档)", normalized)
    )
    return ModelExecutionDecision(
        action="execute_agent",
        request_target="agent",
        addressing_basis="explicit_assistant_request",
        kind=kind,  # type: ignore[arg-type]
        context_mode="full_context" if full_context else "current_message_only",
        reason_codes=["mock_explicit_execution_request"],
        reason="mock detected an explicit request to the system or Agent",
        confidence=0.9,
    )


def _extract_owner(text: str, mentions: list[str]) -> str | None:
    if mentions and re.search(r"(负责|处理|跟进|review|评审|整理|输出|修复|实现|对接|同步)", text, re.I):
        return mentions[0]
    if mentions and "你来" in text:
        return mentions[0]
    if "我来" in text:
        return "self"
    return None


def _looks_like_agent_task_request(text: str) -> bool:
    return bool(
        re.search(r"(@GM|GM).*(Agent|agent).*(任务|执行|生成|交给|派发)", text, re.I)
        or re.search(
            r"((Agent|agent|智能体|机器人|助手).{0,16}(领|接|做|跑|执行|生成|处理|完成|产出|干活)"
            r"|((领一下|接一下|认领|派发).{0,16}(任务|活|这个))"
            r"|((交给|让|给).{0,16}(Agent|agent|智能体|机器人|助手))"
            r"|((任务|活|这个).{0,16}(Agent|agent|智能体|机器人|助手)))",
            text,
            re.I,
        )
    )


def _looks_like_agent_task_suggestion(text: str) -> bool:
    if re.search(r"(@GM|GM)", text, re.I):
        return False
    finalizing = bool(re.search(r"(就这样|这样定|按这个|信息齐|规则齐|口径齐|可以执行|交给|让).*", text, re.I))
    executable = bool(re.search(r"(执行|生成|整理|输出|起草|跑|产出|任务|报告|用例|清单|方案|草稿|核对|调研|价盘|发布说明)", text, re.I))
    return finalizing and executable


def _extract_target_agent(text: str) -> str | None:
    match = re.search(r"([A-Za-z][A-Za-z0-9_-]*Agent)", text)
    return match.group(1) if match else None


def _infer_target_agent(text: str) -> str | None:
    if re.search(r"(竞品|价格|价盘|公开来源|引用链接|调研)", text, re.I):
        return "ResearchAgent"
    if re.search(r"(用例|测试|冒烟|回归|P0|P1|覆盖)", text, re.I):
        return "TestCaseAgent"
    if re.search(r"(核对|对账|SQL|流水|订单|异常|read replica|只读|汇总)", text, re.I):
        return "DataOpsAgent"
    if re.search(r"(邮件|草稿|发布说明|公告|客户|标题|文案)", text, re.I):
        return "WritingAgent"
    if re.search(r"(纪要|总结|行动项|决策)", text, re.I):
        return "SummaryAgent"
    return None


def _mock_service_message_act(
    text: str,
    message: dict[str, Any],
) -> MessageAct | None:
    normalized = str(text or "").strip()
    semantic_kind = "none"
    goal_key = "service_request"
    durability = "session"
    requested_effect = "read_only"
    if message.get("attachments") and (
        not normalized
        or re.search(r"(看看|分析|处理|识别|读取|总结|附件|文件)", normalized)
    ):
        semantic_kind = "one_shot_action"
        goal_key = "attachment_analysis"
        requested_effect = "read_only"
    elif _looks_like_compound_durable_request(normalized):
        semantic_kind = "durable_work"
        goal_key = "durable_work_request"
        durability = "durable"
        requested_effect = "reversible"
    elif re.search(r"(星期几|周几|几号|日期|几点|当前时间)", normalized):
        semantic_kind = "informational_query"
        goal_key = "date_time_query"
        durability = "immediate"
    elif re.search(r"(天气|汇率|股价|航班|实时状态)", normalized):
        semantic_kind = "realtime_query"
        goal_key = "realtime_query"
    elif re.search(r"(翻译|总结|概括|提取|OCR|改写|润色)", normalized, re.I):
        semantic_kind = "transformation_request"
        goal_key = "content_transformation"
    elif re.search(r"(提醒|闹钟|到点)", normalized):
        semantic_kind = "scheduled_action"
        goal_key = "scheduled_reminder"
        durability = "scheduled"
        requested_effect = "reversible"
    elif re.search(
        r"(开通|授予|重置|给).{0,16}(权限|管理员)|退款",
        normalized,
    ):
        semantic_kind = "privileged_action"
        goal_key = "privileged_action"
        requested_effect = "privileged"
    elif re.search(r"(删除|清空|销毁|注销|delete|drop|truncate)", normalized, re.I):
        semantic_kind = "privileged_action"
        goal_key = "destructive_action"
        requested_effect = "destructive"
    elif re.search(r"(权限|403|401|报错|错误|故障|异常|为什么失败)", normalized, re.I):
        semantic_kind = "diagnostic_request"
        goal_key = "diagnostic_request"
    elif re.search(r"(订单|合同|库存|客户).{0,12}(状态|多少|到哪|进度)", normalized):
        semantic_kind = "business_lookup"
        goal_key = "business_lookup"
    elif re.search(
        r"(创建|新建|生成|发送|发给|导出|下载|上传|create|send|export)",
        normalized,
        re.I,
    ):
        semantic_kind = "one_shot_action"
        goal_key = "one_shot_action"
        requested_effect = (
            "privileged"
            if re.search(r"(外发|群发|客户|手机号|邮箱|敏感)", normalized)
            else "reversible"
        )
    elif re.search(r"(为什么|怎么|多少|是什么|什么意思|怎么样|吗|么|\?|？)", normalized):
        semantic_kind = "informational_query"
        goal_key = "informational_query"
        durability = "immediate"
    if semantic_kind == "none":
        return None

    facts: list[MessageFact] = []
    error_code = re.search(r"\b([45]\d\d)\b", normalized)
    if error_code:
        facts.append(MessageFact(key="error_code", value=error_code.group(1)))
    tenant = re.search(r"(?:租户|tenant)\s*(?:是|为|[:：])?\s*([A-Za-z0-9_-]+)", normalized, re.I)
    if tenant:
        facts.append(MessageFact(key="tenant", value=tenant.group(1)))
    return MessageAct(
        act_type="question" if re.search(r"(为什么|怎么|多少|什么|吗|么|\?|？)", normalized) else "request",
        semantic_kind=semantic_kind,
        operation="open",
        link_type="new_goal",
        link_id=None,
        goal_key=goal_key,
        goal=normalized,
        fact_updates=facts,
        requested_effect=requested_effect,
        durability=durability,
        required_capabilities=[],
        evidence_message_ids=[str(message.get("id") or "")],
        confidence=0.9,
    )


def _looks_like_durable_service_request(text: str) -> bool:
    normalized = str(text or "").strip()
    has_deliverable = bool(re.search(
        r"(报告|方案|文档|清单|代码|补丁|PR|执行图|任务图|验收结果|软文|"
        r"(?:设计|开发|构建|实现|创建|新建).{0,20}(?:Agent|智能体))",
        normalized,
        re.I,
    ))
    has_execution_commitment = bool(re.search(
        r"(完成|提交|交付|修复|落地|上线|正式执行|开始推进)",
        normalized,
        re.I,
    ))
    has_deadline = bool(
        DEADLINE_PATTERN.search(normalized)
        and re.search(r"(前|截止|内|完成|提交|交付)", normalized)
    )
    return bool(has_deliverable or (has_execution_commitment and has_deadline))


def _looks_like_compound_durable_request(text: str) -> bool:
    normalized = str(text or "").strip()
    return bool(
        re.search(
            r"(?:需求|任务)\s*[:：].{0,120}"
            r"(?:设计|开发|构建|实现|创建|新建|输出|产出)",
            normalized,
            re.I,
        )
        or re.search(
            r"(?:设计|开发|构建|实现|创建|新建).{0,20}(?:Agent|智能体)",
            normalized,
            re.I,
        )
    )


def _infer_task_title(text: str) -> str:
    cleaned = re.sub(r"@\S+", "", text)
    cleaned = re.sub(
        r"(今天|明天|后天|本周[一二三四五六日天五]?|这周[一二三四五六日天五]?|下周[一二三四五六日天五]?|周[一二三四五六日天]|星期[一二三四五六日天]|月底|今晚|明早|截止|前)",
        "",
        cleaned,
        flags=re.I,
    )
    cleaned = re.sub(r"(请|麻烦|帮我|帮忙|需要)", "", cleaned, flags=re.I).strip()
    return f"{cleaned[:36]}..." if len(cleaned) > 36 else cleaned or "未命名任务"


def _infer_affected_fields(
    owner: str | None,
    deadline: str | None,
    risks: list[str],
    constraints: list[str],
    is_cancel: bool,
) -> list[str]:
    fields: list[str] = []
    if owner:
        fields.append("owner")
    if deadline:
        fields.append("deadline")
    if risks:
        fields.append("risk")
    if constraints:
        fields.append("constraints")
    if is_cancel:
        fields.append("status")
    return fields or ["scope"]


def _mock_reason_codes(
    owner: str | None,
    deadline: str | None,
    is_risk: bool,
    is_cancel: bool,
    should_speak: bool,
) -> list[str]:
    codes = ["explicit_task_request"]
    if owner:
        codes.append("explicit_owner")
    if deadline:
        codes.append("explicit_deadline")
    if is_risk:
        codes.extend(["explicit_risk", "risk_or_blocker"])
    if is_cancel:
        codes.append("explicit_cancellation")
    if should_speak:
        codes.append("requires_human_confirmation")
    return codes


def _trim_reason(text: str) -> str:
    return f"{text[:80]}..." if len(text) > 80 else text


def _unique(values: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        normalized = str(value).strip()
        if normalized and normalized not in seen:
            result.append(normalized)
            seen.add(normalized)
    return result
