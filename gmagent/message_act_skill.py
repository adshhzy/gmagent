from __future__ import annotations

import json
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from .batch_envelope import canonicalize_batch_envelope
from .intent_skill import (
    _available_agents,
    _compact_group_members,
    _prompt_message,
)
from .intent_shared.message_act_contract import (
    MESSAGE_ACT_SCHEMA,
    MESSAGE_FACT_SCHEMA,
    STRING_ARRAY_SCHEMA,
    enum_schema as _enum,
    strict_object as _strict_object,
)
from .interaction_policy import is_goal_inquiry_text as _is_goal_inquiry_text
from .execution_decision_normalizer import normalize_model_execution_decision
from .execution_intent import has_explicit_execution_start_signal
from .mock_skill import _mock_execution_decision, _mock_service_message_act
from .openai_compatible_chat import normalize_json_output
from .semantic_policy import looks_like_non_work_social_coordination
from .schema import (
    CanonicalTaskFactField,
    ChatMessage,
    GoalDurability,
    GoalLinkType,
    GoalOperation,
    GoalSemanticKind,
    MessageAct,
    MessageActType,
    MessageFact,
    MODEL_EXECUTION_DECISION_SCHEMA_V2,
    ModelExecutionDecision,
    RequestedEffect,
)
from .structured_llm import run_structured_skill
from .structured_output_normalizer import normalize_structured_output_defaults


MESSAGE_ACT_SKILL_NAME = "gm_agent_group_chat_message_act_skill"
MESSAGE_ACT_INSTRUCTIONS = """
你是多人 IM 群聊的轻量语义动作解释器。为每条新消息提取独立 MessageAct，并描述当前消息是否
直接要求 Agent 立即执行；不创建正式任务、不决定群组自主策略、不回答问题。只输出符合 JSON Schema 的 JSON。

规则：
- 先填写 primary_act_analysis，再填写 message_acts 和 execution_decision。三个投影职责不同：
  primary_act_analysis 概括主言语动作，message_acts 记录业务目标/状态，execution_decision 只判断消息本身
  是否直接寻址 Agent；群组是否允许 GM 主动建议或自动执行由后端策略决定，不能因没有 @Agent 就丢掉任务语义。
  先找当前消息要求的核心谓语和
  宾语，再把“先……、重点……、不要……”等内容作为 modifiers。若核心结构是“执行谓语 + 交付对象 +
  条件/约束”，条件是执行参数，不能覆盖主行为，也不能把整句降级成 constraint_update。未直接寻址 Agent
  的工作请求使用 work_request；直接要求 Agent/助手现在完成才使用 execute_request。例如
  “给出推荐前先区分短期试点和长期核心服务，不要只给一个绝对答案”的主行为是 execute_request：
  predicate=“给出”，object=“推荐”，modifiers 包含其余两项约束，immediate_execution=true，最终必须
  execute_agent，前提是上下文存在明确助手请求证据；若是在向群成员布置同一工作，则是 work_request、
  immediate_execution=false、execution_decision=skip。只有消息本身没有提出工作目标、只补充规则或偏好时，
  才归为 constraint_update。
- 对“这个任务该怎么执行、适合交给谁、请先给出执行建议/分配建议”的控制面请求，使用
  primary_act=execution_advice_request、immediate_execution=false，execution_decision 必须为
  action=skip、kind=advice，并保留明确的 Agent 寻址证据。它要求 GM 返回建议，但没有授权真正调用或派发
  执行 Agent。尤其“任务信息已经齐了，可以交给合适 Agent 执行，请先给出执行建议”是在确认原业务任务并
  索取其执行建议：只关联原 Goal，不得另建一个名为“执行建议”的业务 Goal。只有“现在执行/直接跑/立即处理”
  等无前置评审门槛的明确命令才是 execute_request。请求推荐内容本身（如“给出三款产品推荐”）仍是普通
  query/one_shot；这里的 advice 专指对已有或当前业务任务的后续执行、编排、Agent 分配建议。
  “@GM 请立即派 测试用例助手 执行”“现在让数据助手直接跑”已经给出立即执行命令，不是 advice；必须
  primary_act=execute_request、immediate_execution=true、execution_decision.action=execute_agent。说话人最终
  是否有派发权限由后端目录校验，不能在语义层预先把明确命令降成建议。
- 有权者对已有工作说“口径就按这些”“就这么办”“按上述方案推进”等，是 decision：
  primary_act=decision、immediate_execution=false，并对同一 Goal 输出 confirm/approve + operation=confirm。
  如果同句没有直接寻址 Agent，execution_decision 仍为 skip；确认任务成立与要求 Agent 立即执行是两件事。
- messages 来自同一群并已稳定排序。每条输入必须有且只有一个 message_results 项，ID/sequence 不变。
- 一条消息可有多个独立 act，例如“今天星期几？另外查一下订单”是两个目标；“还要/另外/另做/单独/独立”
  引入可单独取消的工作产物时必须 new_goal，不能因同领域而关联旧 Goal；后续补充、纠正、确认或取消
  使用与先前目标相同的 goal_key。不得把不同目标合并。
- 工作身份用生命周期判断：若一个提议能被单独批准、拒绝、取消、完成或分派，而原工作仍继续，它就是
  独立 act。对既有评审说“这周五直接上生产”、对既有试点说“下周另外发合作案例”，都应 new_goal，
  不能作为旧 Goal 的 scope/refine；后续叫停必须 cancel 该提议的精确 Goal，而不是只给父 Goal 加约束。
- 有权者说“外宣先不做，未签约/未经法务批准前不得宣传”时，必须对外宣/合作案例 Goal 输出
  act_type=cancel、operation=cancel；禁宣条件是取消依据，不能只输出 refine，否则会留下一个仍活动的提案。
- 有权者说“生产上线不在本次授权内，只能隔离试点”时，必须 cancel“直接接生产”的精确 Goal；
  如同时约束父评审，可再输出一个父 Goal refine，但不能用父 Goal refine 替代生产提案的终止。
- 同一消息连续出现多个“@Agent + 动作/交付物”子句时，每个子句都是独立 act，必须分别使用
  new_goal 和不同 goal_key，并在各自 fact_updates 中写入 target_agent；不得因共享业务主题、故障对象
  或 evidence_message_id 而合并，也不得把后一个 Agent 当成前一个目标的修订。
- “谁来帮我看/谁能一起评估？需求：……”这类复合表达中，问句是在为后面的明确需求寻找承接者，
  通常只输出一个 durable_work request；不要再输出一个同 goal_key 的 coordination open 来覆盖任务。
  只有确实存在两个可独立处理的业务目标时才拆成两个 act。若协调问题只是主任务的一个侧面，应把负责人/
  协作诉求写入主 act 的 fact_updates，并保留 durable、reversible 等主任务语义。
- 有权者在已有父 Goal 和子清单 Goal 上说“这些都收一下/汇总成一个能照着走的包”，是在确认父工作最终交付，
  只对父 Goal 输出一个 confirm/refine act，并把总交付物、总截止、总验收写入该 act。已有子 Goal 保留为依赖；
  不得同时 open/confirm 子 Goal并另建一个内容重复的“整合包” new_goal。只有用户明确要求新增一个可独立取消、验收、
  分派且父任务完成不依赖它的产物时，才新建 Goal。
- act_type 表示言语动作；semantic_kind 表示业务语义。日期常识为 informational_query，天气实时信息为
  realtime_query，订单合同库存为 business_lookup，权限/报错/故障为 diagnostic_request，翻译总结
  OCR/润色/格式转换为 transformation_request；创建工单、生成单个产物、发送或导出等一次性工作为
  one_shot_action；提醒为 scheduled_action；开权限、退款、删除等仍按业务目标分类，但必须通过
  requested_effect 标明 privileged/destructive。有持续交付、多交付物、期限、验收或协作要求为
  durable_work，正式任务变更为 task_update。不能仅因为会产生一个交付物就判成 durable_work。
- goal_state_summary 中已有唯一目标时 link_type=goal 且 link_id 使用精确 ID；新目标用 new_goal；
  社交和普通确认用 none。不得编造已有 ID。
- 上一条“已有唯一目标”只适用于同一生命周期的补充，不能覆盖独立生命周期规则。输出前必须自检：
  “如果当前提议稍后被单独否决，原 Goal 是否仍继续？”若答案为是，必须 new_goal。阶段动作不是评审任务的
  deadline：“这周五直接上生产”是生产上线提案，不是“试点可行性评估”的截止日期；提出者有没有决策权
  只影响授权状态，不改变新旧 Goal 身份。
- “为什么失败、缺什么、需要什么能力、谁能做、下一步怎么办、现在什么状态”等针对已有目标的
  元问题必须使用 act_type=question、operation=reference、link_type=goal，并关联精确目标 ID；
  这类只读询问不是新目标，不得把原目标改成 informational_query，也不得触发重新执行。
- 群聊中短暂插入一条闲聊、日程或另一任务，不会自动结束此前仍活跃的工作主线。必须结合
  recent_messages 与 goal_state_summary 判断当前发言是否回到较早主线，不能机械地只接上一条消息。
- 精确 Goal 绑定必须同时满足“当前主谓宾与该 Goal 的业务对象相容”，时间相邻或“它是最新 Goal”本身
  不是证据。例如群里一直讨论快闪活动，中间有人单独提出并完成派发“销售复盘改期”，下一句换人询问
  “名单全量还是本城、投诉用户是否排除”，该名单问题不能绑定销售复盘；若快闪活动主线仍开放，应回到
  快闪活动 Goal。反过来，只有明确提到会议、邀请、参会人或对该改期任务做元询问时才可绑定销售复盘。
  输出前逐项反证：把当前事实写进所选 Goal 后，是否会明显改变另一个业务对象；若会，必须改选较早兼容
  Goal，仍无法证明才使用 new_goal，禁止以最近一条任务兜底。
- “我能出/我来做某个业务产物，但范围 A 还是 B、某类对象要不要排除”同时包含人工承接和阻塞性
  范围澄清，不是 business_lookup。若该产物属于某个唯一活跃 Goal 的交付链，使用
  act_type=question、semantic_kind=task_update、operation=refine、link_type=goal 和精确 ID，并把范围问题
  写入 scope/dependency fact_updates；不得因为中间插入了另一任务就建立无关 new_goal。若产物可独立
  跟踪，MessageAct 仍先关联其父 Goal，TaskDelta 阶段再决定 child_work；只有确实脱离所有已有工作独立
  存续时才使用 new_goal。
- 上一条规则只适用于已有目标的只读元问题。当前消息同时首次提出“需求/任务正文”时，“谁能做/谁来评估”
  是新任务的协作要求，不能把整条消息降级成只读 coordination。
- operation 只表示当前消息增量：open/refine/correct/confirm/cancel/resolve/reference/none。
- “这份报告、刚才的方案、里面再加上”等是在修改已有目标时，必须使用 refine/correct 并关联原 Goal；
  只描述本条新增或纠正的要求，不得因为目标已排队或执行中就改成 open。是否替换、暂停或更新已有执行
  由后端 revision 状态机决定，MessageAct 不得用新的 Goal 模拟重新执行。
- requested_effect：问答诊断 read_only；可撤销写入 reversible；权限、付款、外发 privileged；
  不可恢复删除 destructive。复杂度不等于副作用。
- prefilter_result.routing_decision 只是后端路由提示，不是语义事实；必须结合消息本身、回复关系和目标状态判断。
- required_capabilities 只能使用 available_agents 中真实 capability id，不能映射则 []。空数组表示
  “尚未映射或不要求专门能力”，不表示群内必然没有合适 Agent；后端会继续做输入预检和能力诊断。
- 对新闻、公开事件、近期动态等 informational_query，如果 available_agents 中存在调研、检索或核验能力，
  required_capabilities 应选择对应的真实 capability id；若消息含“听说、据说、传闻、可能”等不确定表述，
  fact_updates 除事件线索外还应加入独立项 {"key":"epistemic_status","value":"unverified"}。
  MessageFact 只有 key/value 两个字段，绝不能给某个事实对象添加第三个 epistemic_status 字段。
- 面向用户的事实字段只记录用户给出的地点、时间、机构、事件线索和不确定性；不要把“需要什么 Agent 能力”
  当作用户缺失信息。具体缺少什么检索实体由后端基于合并后的 Goal 生成针对性澄清。
- refine/correct 引入新的专业要求时，required_capabilities 至少包含该新增要求明确需要的真实 capability；
  不能只机械复制旧目标的能力。后端仍会基于合并后的完整 Goal 重新校验能力覆盖与缺失输入。
- fact_updates 只放本条新增/纠正事实。evidence_message_ids 必须含当前 message_id；历史证据只能引用
  recent_messages 或 goal_state_summary.goal_tracks[].evidence_message_ids 中已经提供的消息 ID，不得引用更晚或不存在的消息。
- 对已有事故/任务目标，陈述新的运行数据、影响数字、地域或版本关联、负责人承接、执行百分比、分阶段步骤、
  监控频率、停止条件或风险观察，都是 refine/task_update 的事实增量；即使使用“已经、我让某人、先降到、
  每 5 分钟看一次”这类陈述语气，也不能归为 acknowledgement/none。只把不含任何新事实或状态变化的
  “好的、收到、可以”归为纯确认。
- “我先/我来做 A，B 也要吗”表示人类已开始 A 并询问原任务范围；关联现有 Goal 做 task_update，
  不得把整句另建 diagnostic Goal，也不得据此请求另一个 Agent 重做 A。
- 当前消息以“按 A 还是 B、要不要排除/保留、哪个口径”为核心在向群成员索取选择时，主言语动作必须是
  act_type=question；即使答案会更新已有任务的 scope/constraint，也应使用 semantic_kind=task_update、
  operation=refine，而不能仅因它携带风险或事实增量就降成普通 refine/inform。后端以这个 typed question
  观察区分“团队正在自行澄清”与“无人处理的执行阻塞”，不要依赖问号或原因文本补猜。
- 群成员是在回答、补充已有 informational_query 时，只记录本条提供的事实，不要因为事实所属领域而扩大
  required_capabilities；只有用户明确扩大查询/交付范围时才增加能力要求。若消息明确表示“查完了/看完了/结果是/结论是”
  并给出已有信息查询的答案，使用 act_type=answer、operation=resolve、link_type=goal，结束原查询，不要再次发起执行。
- “上线规范/项目规范/要求/约束/注意事项：……”等陈述句，若只是在群聊中记录或补充规则、事实、状态，
  且没有“请/帮忙/生成/分析/执行/修改/查询”等明确请求，不是新的 Agent 执行命令；应归为 inform，
  不得仅因内容具有工作价值、可进入任务事实或可能产生 task_events 就升级为可执行 request。
- 纯社交、表情、礼貌确认可返回 social/acknowledge，也可 message_acts=[]。
- execution_decision 只描述当前消息给出的直接执行授权，必须填写 request_target 和 addressing_basis；它不决定
  是否形成任务，也不决定 GM 的自主建议/执行策略。普通 no-mention 问句默认
  human_group/group_human_question/skip；问号、prefilter question、informational_query、工作价值或历史里出现过
  Agent 都不构成授权。“会议室有人预订吗/咖啡机没豆吗/周末停车场维护吗”属于群成员问答。只有明确 @、
  Agent 称呼、“请/帮我/给我/查询/分析/生成/输出”等助手请求，或直接延续当前 Agent 交互，才能指向 agent；
  明确助手请求优先于“普通 no-mention 问句默认跳过”：例如“请总结 Aurora 和 Borealis 项目的当前进展”
  即使没有 @、结尾带问号或需要读取群聊历史，也必须使用 agent/explicit_assistant_request/execute_agent；
  历史中存在相似请求或旧回复，只能令任务状态增量为空、GM 保持静默，不能撤销当前消息的执行授权；
  不得用 duplicate_or_no_change/no_state_change 把本轮明确助手请求降级为 skip。
  无关的旧 Agent 回复不算 active_agent_followup。execute_agent 必须 request_target=agent，并使用
  explicit_agent_mention/agent_vocative/explicit_assistant_request/active_agent_followup 之一。
- execute_agent 必须填写非 none kind；文件、工具、多步骤、历史产物通常 durable/task_update，孤立问答
  为 query/one_shot。存在指代、thread/reply、附件、群聊总结或历史产物时 context_mode=full_context。
- kind=advice 是唯一允许与 action=skip 同时出现的非 none kind；它只表示“先建议、尚未授权执行”。
- 非工作性的饮食、休闲、个人拼单/拼车等人际协调仍是 social；即使包含时间、价格、位置、问句或
  “有没有人/谁一起”等表达，也不得创建 coordination Goal。会议安排、工作交付、事故责任和业务缺口才是
  可跟踪的 coordination。若一条消息同时含社交和工作目标，分别提取，不能让社交部分覆盖工作目标。
 - 每个 fact_update 必须包含 key、value、task_field。task_field 只表示该事实可无损投影到任务契约的字段，
   可选 title/objective/deliverable/owner/participants/deadline/priority/scope/inputs/execution_steps/
   acceptance_criteria/constraints/dependency/risk；普通诊断线索或上下文使用 null。不要仅凭领域词猜字段。
 - 明确的前置输入、等待事项或他人承诺使用 dependency；安全边界、格式限制和禁止事项使用 constraints；
   可能造成失败或误判的已知不确定性使用 risk；可验证的完成条件使用 acceptance_criteria。
 - task_field 必须按任务契约职责选择，constraints 不是默认兜底：交付载体用 deliverable，纳入/排除对象用
   scope，执行所需已有材料用 inputs，动作顺序用 execution_steps，完成后必须包含/覆盖/列出/通过/可核对的
   结果用 acceptance_criteria，开始/外发/完成前必须到位的输入、审批、确认或上游交付用 dependency，
   执行期间不可违反的边界用 constraints，尚未消除且可能造成损失、误判、泄露的后果用 risk。
   participants 只填人或组织名称，不能把“某方愿意合作”整句当参与者。同一句含不同职责时可拆多个 fact，
   但同一语义不能换字段重复输出。
""".strip()

class PrimaryActAnalysis(BaseModel):
    """Model-owned decomposition of the current message's main speech act."""

    model_config = ConfigDict(extra="forbid")

    primary_act: Literal[
        "execute_request",
        "execution_advice_request",
        "work_request",
        "decision",
        "constraint_update",
        "fact_update",
        "question_to_humans",
        "social",
        "acknowledgement",
        "none",
    ] = "none"
    predicate: str = ""
    object: str | None = None
    modifiers: list[str] = Field(default_factory=list)
    immediate_execution: bool = False
    evidence_spans: list[str] = Field(default_factory=list)


class MessageActItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message_id: str
    sequence: int | None = None
    primary_act_analysis: PrimaryActAnalysis = Field(default_factory=PrimaryActAnalysis)
    message_acts: list[MessageAct] = Field(default_factory=list)
    execution_decision: ModelExecutionDecision = Field(
        default_factory=ModelExecutionDecision,
    )


class MessageActBatchResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: str = Field(pattern=r"^1\.0$")
    message_results: list[MessageActItem]


PRIMARY_ACT_ANALYSIS_SCHEMA = _strict_object({
    "primary_act": {
        "type": "string",
        "enum": [
            "execute_request",
            "execution_advice_request",
            "work_request",
            "decision",
            "constraint_update",
            "fact_update",
            "question_to_humans",
            "social",
            "acknowledgement",
            "none",
        ],
    },
    "predicate": {"type": "string"},
    "object": {"type": ["string", "null"]},
    "modifiers": STRING_ARRAY_SCHEMA,
    "immediate_execution": {"type": "boolean"},
    "evidence_spans": STRING_ARRAY_SCHEMA,
})
MESSAGE_ACT_OUTPUT_SCHEMA = _strict_object({
    "schema_version": {"type": "string", "enum": ["1.0"]},
    "message_results": {
        "type": "array",
        "minItems": 1,
        "maxItems": 12,
        "items": _strict_object({
            "message_id": {"type": "string"},
            "sequence": {"type": ["integer", "null"]},
            "primary_act_analysis": PRIMARY_ACT_ANALYSIS_SCHEMA,
            "message_acts": {
                "type": "array",
                "maxItems": 6,
                "items": MESSAGE_ACT_SCHEMA,
            },
            "execution_decision": MODEL_EXECUTION_DECISION_SCHEMA_V2,
        }),
    },
})


def build_message_act_payload(
    *,
    messages: list[ChatMessage],
    recent_messages: list[ChatMessage],
    goal_state_summary: dict[str, Any],
    group_members: list[dict[str, Any]],
    prefilter_results: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "skill": MESSAGE_ACT_SKILL_NAME,
        "group_members": _compact_group_members(group_members),
        "available_agents": _available_agents(group_members),
        "goal_state_summary": goal_state_summary,
        "recent_messages": [_prompt_message(message) for message in recent_messages],
        "messages": [
            {
                "message_id": message.id,
                "sequence": _message_sequence(message),
                "current_message": _prompt_message(message),
                "prefilter_result": (
                    prefilter_results[index]
                    if index < len(prefilter_results)
                    else {}
                ),
            }
            for index, message in enumerate(messages)
        ],
    }


async def run_message_act_skill(
    payload: dict[str, Any],
    *,
    force_mock: bool,
    model: str,
) -> tuple[MessageActBatchResult, dict[str, Any]]:
    transport_canonicalizations: list[str] = []
    semantic_normalizations: list[str] = []

    def parse_and_validate(raw: str) -> MessageActBatchResult:
        attempt_transport: list[str] = []
        attempt_semantic: list[str] = []
        parsed = _parse_output(raw, attempt_transport)
        canonicalize_message_act_envelope(payload, parsed, attempt_transport)
        normalize_message_act_semantics(payload, parsed, attempt_semantic)
        validate_message_act_result(payload, parsed)
        for item in attempt_transport:
            _record_repair(transport_canonicalizations, item)
        for item in attempt_semantic:
            _record_repair(semantic_normalizations, item)
        return parsed

    result, meta = await run_structured_skill(
        payload,
        instructions=MESSAGE_ACT_INSTRUCTIONS,
        output_name="message_act_batch_result",
        output_schema=MESSAGE_ACT_OUTPUT_SCHEMA,
        parse_output=parse_and_validate,
        model=model,
        force_mock=force_mock,
        mock_factory=_mock_message_acts,
        tool_description="Return MessageAct items for every input group message.",
        retry_limit=1,
    )
    # Mock execution bypasses the provider parser callback. Keeping this final
    # pass also makes the invariant explicit for every execution mode.
    canonicalize_message_act_envelope(
        payload,
        result,
        transport_canonicalizations,
    )
    normalize_message_act_semantics(payload, result, semantic_normalizations)
    validate_message_act_result(payload, result)
    if transport_canonicalizations:
        meta["transport_canonicalizations"] = list(
            transport_canonicalizations
        )
    if semantic_normalizations:
        meta["semantic_normalizations"] = list(semantic_normalizations)
    return result, meta


def repair_message_act_result(
    payload: dict[str, Any],
    result: MessageActBatchResult,
    repairs: list[str],
) -> None:
    """Compatibility wrapper for callers that still use one combined log.

    New runtime code records transport canonicalization and semantic
    normalization separately. Keeping this wrapper avoids forcing downstream
    integrations to migrate atomically.
    """

    canonicalize_message_act_envelope(payload, result, repairs)
    normalize_message_act_semantics(payload, result, repairs)


def canonicalize_message_act_envelope(
    payload: dict[str, Any],
    result: MessageActBatchResult,
    canonicalizations: list[str],
) -> None:
    """Restore only server-owned batch identity and provenance."""

    canonicalize_batch_envelope(
        payload,
        result,
        canonicalizations,
        repair_prefix="message_act_envelope",
    )


def normalize_message_act_semantics(
    payload: dict[str, Any],
    result: MessageActBatchResult,
    normalizations: list[str],
) -> None:
    """Apply explicit, audited semantic invariants after DTO validation."""

    goals = {
        str(item.get("id") or ""): item
        for item in (
            (payload.get("goal_state_summary") or {}).get("goal_tracks") or []
        )
        if isinstance(item, dict) and item.get("id")
    }
    input_text_by_id = {
        str(item.get("message_id") or ""): str(
            (item.get("current_message") or {}).get("text") or ""
        )
        for item in payload.get("messages") or []
        if isinstance(item, dict)
    }
    result_report_pattern = re.compile(
        r"(查(?:完|到|出来)了|看完了|核对完了|分析完了|粗看完了|"
        r"结果(?:是|为|显示)|结论(?:是|为)|数据显示|确认(?:了|到))",
        re.I,
    )
    question_pattern = re.compile(
        r"[?？]|(?:怎么|如何|为什么|为何|多少|哪|谁|什么)"
    )

    for item in result.message_results:
        text = input_text_by_id.get(item.message_id, "")
        _repair_primary_act_consistency(item, normalizations)
        for act_index, act in enumerate(item.message_acts):
            semantic_content = " ".join([
                str(act.goal or ""),
                *[str(fact.value or "") for fact in act.fact_updates],
            ]).strip() or text
            if (
                act.semantic_kind == "coordination"
                and act.requested_effect == "none"
                and not act.required_capabilities
                and looks_like_non_work_social_coordination(semantic_content)
            ):
                act.act_type = "social"
                act.semantic_kind = "none"
                act.operation = "none"
                act.link_type = "none"
                act.link_id = None
                act.goal_key = None
                act.goal = None
                act.fact_updates = []
                act.durability = "immediate"
                _record_repair(
                    normalizations,
                    f"normalized_non_work_social_coordination:{item.message_id}:{act_index + 1}",
                )
            if (
                act.semantic_kind != "none"
                and act.link_type != "goal"
                and not str(act.goal_key or "").strip()
            ):
                act.goal_key = (
                    f"{act.semantic_kind}-{item.message_id}-{act_index + 1}"
                )
                _record_repair(
                    normalizations,
                    f"filled_blank_goal_key:{item.message_id}:{act_index + 1}",
                )

            linked_goal = goals.get(str(act.link_id or ""))
            factual_query_reply = bool(
                linked_goal
                and str(linked_goal.get("semantic_kind") or "")
                == "informational_query"
                and act.act_type == "inform"
                and act.operation in {"refine", "resolve"}
            )
            if not factual_query_reply:
                continue
            if act.required_capabilities:
                act.required_capabilities = []
                _record_repair(
                    normalizations,
                    f"removed_inferred_capabilities_from_query_reply:{item.message_id}",
                )
            if (
                act.operation != "resolve"
                and result_report_pattern.search(text)
                and not question_pattern.search(text)
            ):
                act.act_type = "answer"
                act.operation = "resolve"
                _record_repair(
                    normalizations,
                    f"resolved_information_query_from_result_report:{item.message_id}",
                )


def validate_message_act_result(
    payload: dict[str, Any],
    result: MessageActBatchResult,
) -> None:
    input_items = payload.get("messages")
    if not isinstance(input_items, list) or not input_items:
        raise ValueError("message_act_input_messages_missing")
    expected = [
        (str(item.get("message_id") or ""), item.get("sequence"))
        for item in input_items
        if isinstance(item, dict)
    ]
    actual = [
        (item.message_id, item.sequence)
        for item in result.message_results
    ]
    if actual != expected:
        raise ValueError(
            f"message_act_coverage_or_order_mismatch: expected={expected!r} actual={actual!r}"
        )
    batch_ids = [message_id for message_id, _sequence in expected]
    recent_ids = {
        str(item.get("id"))
        for item in payload.get("recent_messages") or []
        if isinstance(item, dict) and item.get("id")
    }
    goal_evidence_ids = {
        str(value)
        for goal in (
            (payload.get("goal_state_summary") or {}).get("goal_tracks") or []
        )
        if isinstance(goal, dict)
        for value in (goal.get("evidence_message_ids") or [])
        if str(value or "").strip()
    }
    allowed = recent_ids | goal_evidence_ids | set(batch_ids)
    position = {message_id: index for index, message_id in enumerate(batch_ids)}
    known_goal_ids = {
        str(item.get("id"))
        for item in (
            (payload.get("goal_state_summary") or {}).get("goal_tracks") or []
        )
        if isinstance(item, dict) and item.get("id")
    }
    opened_goal_keys: set[str] = set()
    opened_goal_message_ids: set[str] = set()
    input_by_message_id = {
        str(input_item.get("message_id") or ""): input_item
        for input_item in input_items
        if isinstance(input_item, dict)
    }
    configured_agent_names = {
        str(agent.get("name") or "").strip()
        for agent in payload.get("available_agents") or []
        if isinstance(agent, dict) and str(agent.get("name") or "").strip()
    }
    for index, item in enumerate(result.message_results):
        analysis = item.primary_act_analysis
        decision = item.execution_decision
        input_item = input_by_message_id.get(item.message_id) or {}
        current_message = (
            input_item.get("current_message")
            if isinstance(input_item.get("current_message"), dict)
            else {}
        )
        current_text = str(current_message.get("text") or "")
        exact_configured_agent_mentioned = any(
            agent_name in current_text
            for agent_name in configured_agent_names
        )
        if (
            exact_configured_agent_mentioned
            and has_explicit_execution_start_signal(current_text)
            and (
                decision.action != "execute_agent"
                or analysis.primary_act != "execute_request"
                or not analysis.immediate_execution
            )
        ):
            raise ValueError(
                "explicit_agent_execution_misclassified_as_advice:"
                f"{item.message_id}"
            )
        has_request_act = any(
            act.act_type == "request" and act.semantic_kind != "none"
            for act in item.message_acts
        )
        # A group-chat request can target another human and still be useful
        # task-state evidence without authorizing an Agent invocation.  Only
        # enforce the execute-request primary act when the model separately
        # says that the request targets an Agent.  This keeps the primary-act
        # guard while preserving no-mention fail-closed behaviour.
        has_agent_request = has_request_act and (
            decision.action == "execute_agent"
            or decision.request_target == "agent"
            or decision.addressing_basis in {
                "explicit_agent_mention",
                "agent_vocative",
                "explicit_assistant_request",
                "active_agent_followup",
            }
        )
        if (
            "primary_act_analysis" in item.model_fields_set
            and (
                (
                    decision.action == "execute_agent"
                    and analysis.primary_act != "execute_request"
                )
                or (
                    has_agent_request
                    and analysis.primary_act
                    not in {
                        "execute_request",
                        "execution_advice_request",
                        "work_request",
                    }
                )
            )
        ):
            raise ValueError(
                f"primary_act_message_act_conflict:{item.message_id}"
            )
        if analysis.primary_act == "execute_request":
            if not analysis.immediate_execution:
                raise ValueError(
                    f"execute_request_requires_immediate_execution:{item.message_id}"
                )
            if decision.action != "execute_agent":
                raise ValueError(
                    f"primary_act_execution_decision_conflict:{item.message_id}"
                )
            if not has_request_act:
                raise ValueError(
                    f"execute_request_requires_request_act:{item.message_id}"
                )
            if not analysis.predicate.strip() or not analysis.evidence_spans:
                raise ValueError(
                    f"execute_request_requires_direct_evidence:{item.message_id}"
                )
        if analysis.primary_act == "execution_advice_request":
            if analysis.immediate_execution:
                raise ValueError(
                    f"execution_advice_cannot_authorize_immediate_execution:{item.message_id}"
                )
            if decision.action != "skip" or decision.kind != "advice":
                raise ValueError(
                    f"execution_advice_decision_conflict:{item.message_id}"
                )
            if not has_request_act:
                raise ValueError(
                    f"execution_advice_requires_request_act:{item.message_id}"
                )
        if analysis.primary_act == "work_request" and analysis.immediate_execution:
            raise ValueError(
                f"work_request_cannot_authorize_immediate_execution:{item.message_id}"
            )
        for act in item.message_acts:
            evidence = {str(value) for value in act.evidence_message_ids}
            if item.message_id not in evidence:
                raise ValueError(
                    f"current_message_act_evidence_missing:{item.message_id}"
                )
            unknown = evidence - allowed
            if unknown:
                raise ValueError(
                    f"unknown_act_evidence:{item.message_id}:{sorted(unknown)!r}"
                )
            future = {
                value
                for value in evidence
                if value in position and position[value] > index
            }
            if future:
                raise ValueError(
                    f"future_act_evidence_not_allowed:{item.message_id}:{sorted(future)!r}"
                )
            if (
                act.semantic_kind != "none"
                and act.link_type != "goal"
                and not str(act.goal_key or "").strip()
            ):
                raise ValueError(f"blank_goal_key:{item.message_id}")
            if (
                act.link_type == "goal"
                and act.link_id
                and act.link_id not in known_goal_ids
                and str(act.link_id) not in opened_goal_message_ids
                and _normalized_goal_alias(act.goal_key) not in opened_goal_keys
            ):
                raise ValueError(
                    f"unknown_goal_link:{item.message_id}:{act.link_id}"
                )
        for act in item.message_acts:
            if act.link_type != "new_goal":
                continue
            goal_key = _normalized_goal_alias(act.goal_key)
            if goal_key:
                opened_goal_keys.add(goal_key)
                opened_goal_message_ids.add(item.message_id)


def _normalized_goal_alias(value: Any) -> str:
    return re.sub(
        r"[^a-z0-9\u4e00-\u9fff]+",
        "",
        str(value or "").strip().casefold(),
    )


def _parse_output(
    raw: str,
    schema_repairs: list[str] | None = None,
) -> MessageActBatchResult:
    try:
        data = json.loads(normalize_json_output(raw))
        _normalize_message_act_json_shape(data, schema_repairs)
        return MessageActBatchResult.model_validate(data)
    except json.JSONDecodeError as exc:
        if exc.msg != "Extra data":
            raise

    # A few OpenAI-compatible providers occasionally append a second JSON
    # value to otherwise valid named-tool arguments. Keep the first value only
    # when it independently passes the complete strict MessageAct schema.
    text = str(raw or "").strip()
    fenced = re.fullmatch(
        r"```(?:json)?\s*(.*?)\s*```",
        text,
        flags=re.DOTALL | re.IGNORECASE,
    )
    if fenced:
        text = fenced.group(1).strip()
    start = text.find("{")
    if start < 0:
        raise json.JSONDecodeError("Expecting value", text, 0)
    first_value, end = json.JSONDecoder().raw_decode(text, start)
    if not text[end:].strip():
        raise json.JSONDecodeError("Expecting extra data", text, end)
    _normalize_message_act_json_shape(first_value, schema_repairs)
    result = MessageActBatchResult.model_validate(first_value)
    if schema_repairs is not None:
        schema_repairs.append(
            "trimmed_trailing_output_after_valid_message_act_json"
        )
    return result


def recover_message_act_semantics(
    payload: dict[str, Any],
    exc: Exception,
) -> tuple[MessageActBatchResult | None, list[str]]:
    """Recover schema-valid semantic acts from the final provider response.

    Recovery intentionally ignores the redundant direct-execution projection;
    it is reset to fail-closed ``skip``.  Business acts still pass strict
    envelope, evidence and goal-link validation before the caller may use them.
    """

    output_text = getattr(exc, "output_text", None)
    if not isinstance(output_text, str) or not output_text.strip():
        return None, []
    repairs: list[str] = []
    try:
        data = _first_json_object(output_text)
        if not isinstance(data, dict):
            return None, []
        results = data.get("message_results")
        if not isinstance(results, list):
            return None, []
        for item in results:
            if not isinstance(item, dict):
                return None, []
            item["execution_decision"] = {
                "action": "skip",
                "request_target": "unspecified",
                "addressing_basis": "none",
                "kind": "none",
                "context_mode": "full_context",
                "reason_codes": ["structured_recovery_fail_closed"],
                "reason": "Recovered semantic acts; direct execution authorization was discarded.",
                "confidence": 0.0,
            }
            analysis = item.get("primary_act_analysis")
            if isinstance(analysis, dict) and analysis.get("primary_act") == "execute_request":
                analysis["primary_act"] = "work_request"
                analysis["immediate_execution"] = False
        _normalize_message_act_json_shape(data, repairs)
        result = MessageActBatchResult.model_validate(data)
        repair_message_act_result(payload, result, repairs)
        validate_message_act_result(payload, result)
    except (TypeError, ValueError, json.JSONDecodeError):
        return None, []
    _record_repair(repairs, "recovered_message_acts_with_execution_fail_closed")
    return result, repairs


def _first_json_object(raw: str) -> Any:
    text = str(raw or "").strip()
    fenced = re.fullmatch(
        r"```(?:json)?\s*(.*?)\s*```",
        text,
        flags=re.DOTALL | re.IGNORECASE,
    )
    if fenced:
        text = fenced.group(1).strip()
    start = text.find("{")
    if start < 0:
        raise json.JSONDecodeError("Expecting value", text, 0)
    value, _end = json.JSONDecoder().raw_decode(text, start)
    return value


def _normalize_message_act_json_shape(
    data: Any,
    repairs: list[str] | None,
) -> None:
    """Repair provider-level nesting mistakes without inventing intent."""
    if not isinstance(data, dict):
        return
    normalize_structured_output_defaults(
        data,
        repairs if repairs is not None else [],
        path="message_act_result",
    )
    results = data.get("message_results")
    if not isinstance(results, list):
        return
    act_fields = set(MESSAGE_ACT_SCHEMA["properties"])
    for item in results:
        if not isinstance(item, dict):
            continue
        analysis = item.get("primary_act_analysis")
        raw_primary_act = (
            str(analysis.get("primary_act") or "").strip().casefold()
            if isinstance(analysis, dict)
            else ""
        )
        canonical_primary_act = {
            "answer": "fact_update",
            "inform": "fact_update",
            "task_update": "fact_update",
        }.get(raw_primary_act)
        if isinstance(analysis, dict) and canonical_primary_act:
            # ``answer`` is a valid MessageAct act_type, but primary_act uses
            # the smaller predicate-level vocabulary. A human answer adds
            # facts to the active Goal; this is an exact vocabulary projection,
            # not a new semantic inference.
            analysis["primary_act"] = canonical_primary_act
            if repairs is not None:
                _record_repair(
                    repairs,
                    f"primary_act_alias:{raw_primary_act}->{canonical_primary_act}:"
                    f"{item.get('message_id') or 'unknown'}",
                )
        acts = item.get("message_acts")
        if not isinstance(acts, list):
            continue
        _normalize_execution_decision_shape(item, acts, repairs)
        misplaced = {
            key: item[key]
            for key in list(item)
            if key in act_fields
        }
        if misplaced and len(acts) == 1 and isinstance(acts[0], dict):
            act = acts[0]
            for key, value in misplaced.items():
                if key not in act:
                    act[key] = value
                item.pop(key, None)
            if repairs is not None:
                _record_repair(
                    repairs,
                    f"moved_message_level_act_fields:{item.get('message_id') or 'unknown'}",
                )

        for act in acts:
            if not isinstance(act, dict):
                continue
            if str(act.get("semantic_kind") or "").strip().lower() in {
                "coordinator",
                "coordinate",
                "collaboration",
            }:
                act["semantic_kind"] = "coordination"
                if repairs is not None:
                    _record_repair(
                        repairs,
                        f"normalized_coordination_semantic_kind:{item.get('message_id') or 'unknown'}",
                    )
            facts = act.get("fact_updates")
            if not isinstance(facts, list):
                continue
            epistemic_values: list[str] = []
            for fact in facts:
                if not isinstance(fact, dict):
                    continue
                if str(fact.get("task_field") or "").strip().casefold() in {
                    "null",
                    "none",
                    "n/a",
                }:
                    fact["task_field"] = None
                    if repairs is not None:
                        _record_repair(
                            repairs,
                            "task_field_null_alias:"
                            f"{item.get('message_id') or 'unknown'}",
                        )
                if "epistemic_status" not in fact:
                    continue
                value = str(fact.pop("epistemic_status") or "").strip()
                if value:
                    epistemic_values.append(value)
            existing_statuses = {
                str(fact.get("value") or "").strip()
                for fact in facts
                if isinstance(fact, dict)
                and str(fact.get("key") or "").strip() == "epistemic_status"
            }
            for value in epistemic_values:
                if value not in existing_statuses:
                    facts.append({"key": "epistemic_status", "value": value})
                    existing_statuses.add(value)
            if epistemic_values and repairs is not None:
                _record_repair(
                    repairs,
                    f"normalized_fact_epistemic_status:{item.get('message_id') or 'unknown'}",
                )


def _normalize_execution_decision_shape(
    item: dict[str, Any],
    acts: list[Any],
    repairs: list[str] | None,
) -> None:
    """Canonicalize redundant model projections before strict validation.

    This function may make a malformed execution verdict safer, but it never
    upgrades ``skip`` to ``execute_agent``.  Autonomous task formation is a
    separate backend policy and must not be invented while parsing provider JSON.
    """

    message_id = str(item.get("message_id") or "unknown")
    decision = item.get("execution_decision")
    if not isinstance(decision, dict):
        return

    action = normalize_model_execution_decision(
        decision,
        acts,
        repairs=repairs,
        evidence_id=message_id,
    )

    analysis = item.get("primary_act_analysis")
    if not isinstance(analysis, dict):
        return
    primary = str(analysis.get("primary_act") or "none").strip()
    has_request = any(
        isinstance(act, dict)
        and str(act.get("act_type") or "") == "request"
        and str(act.get("semantic_kind") or "none") != "none"
        for act in acts
    )
    if decision.get("kind") == "advice" and action == "skip":
        if primary != "execution_advice_request":
            analysis["primary_act"] = "execution_advice_request"
            analysis["immediate_execution"] = False
            if repairs is not None:
                _record_repair(
                    repairs,
                    f"aligned_primary_act_to_execution_advice:{message_id}",
                )
    elif action == "execute_agent" and primary != "execute_request":
        analysis["primary_act"] = "execute_request"
        analysis["immediate_execution"] = True
        if repairs is not None:
            _record_repair(
                repairs,
                f"aligned_primary_act_to_direct_agent_execution:{message_id}",
            )
    elif action == "skip" and primary == "execute_request":
        analysis["primary_act"] = "work_request" if has_request else "none"
        analysis["immediate_execution"] = False
        if repairs is not None:
            _record_repair(
                repairs,
                f"separated_work_request_from_agent_execution:{message_id}",
            )
    elif has_request and primary in {
        "none",
        "constraint_update",
        "fact_update",
        "question_to_humans",
    }:
        analysis["primary_act"] = "work_request"
        analysis["immediate_execution"] = False
        if repairs is not None:
            _record_repair(
                repairs,
                f"normalized_business_request_primary_act:{message_id}",
            )


def _repair_primary_act_consistency(
    item: MessageActItem,
    repairs: list[str],
) -> None:
    """Apply the same safe projection rule to mock/programmatic results."""

    analysis = item.primary_act_analysis
    decision = item.execution_decision
    has_request = any(
        act.act_type == "request" and act.semantic_kind != "none"
        for act in item.message_acts
    )
    if decision.action == "skip" and decision.kind == "advice":
        if analysis.primary_act != "execution_advice_request":
            analysis.primary_act = "execution_advice_request"
            analysis.immediate_execution = False
            _record_repair(
                repairs,
                f"aligned_primary_act_to_execution_advice:{item.message_id}",
            )
    elif decision.action == "skip" and analysis.primary_act == "execute_request":
        analysis.primary_act = "work_request" if has_request else "none"
        analysis.immediate_execution = False
        _record_repair(
            repairs,
            f"separated_work_request_from_agent_execution:{item.message_id}",
        )
    elif (
        "primary_act" in analysis.model_fields_set
        and has_request
        and analysis.primary_act not in {
            "execute_request",
            "execution_advice_request",
            "work_request",
        }
    ):
        analysis.primary_act = "work_request"
        analysis.immediate_execution = False
        _record_repair(
            repairs,
            f"normalized_business_request_primary_act:{item.message_id}",
        )


def _record_repair(repairs: list[str], repair: str) -> None:
    if repair not in repairs:
        repairs.append(repair)


def _mock_message_acts(payload: dict[str, Any]) -> MessageActBatchResult:
    results: list[MessageActItem] = []
    goal_summary = (payload.get("goal_state_summary") or {}).get("goal_tracks") or []
    active_goal = next(
        (
            goal
            for goal in goal_summary
            if isinstance(goal, dict)
            and goal.get("status") not in {"completed", "cancelled", "superseded"}
        ),
        None,
    )
    prior_act: MessageAct | None = None
    for item in payload.get("messages") or []:
        current = item.get("current_message") or {}
        text = str(current.get("text") or "")
        act = None
        if (prior_act is not None or active_goal is not None) and _is_goal_inquiry_text(
            text
        ):
            act = _mock_goal_inquiry_act(
                text,
                current,
                prior_act=prior_act,
                active_goal=active_goal,
            )
        if act is None:
            act = _mock_service_message_act(
                text,
                current,
            )
        if act is None:
            act = _mock_followup_act(
                text,
                current,
                prior_act=prior_act,
                active_goal=active_goal,
            )
        mock_decision = _mock_execution_decision(
            text,
            semantic_kind=(act.semantic_kind if act is not None else "none"),
        )
        if act is None and mock_decision.action == "execute_agent":
            # The test-only mock must obey the same cross-field contract as a
            # provider response: execute_agent always has a request act.  This
            # became observable once explicit handoffs correctly entered the
            # hybrid MessageAct + TaskDelta route.
            message_id = str(item.get("message_id") or current.get("id") or "")
            act = MessageAct(
                act_type="request",
                semantic_kind="one_shot_action",
                operation="open",
                link_type="new_goal",
                goal_key=f"mock_execution_{message_id}",
                goal=text,
                requested_effect="reversible",
                durability="immediate",
                evidence_message_ids=[message_id],
                confidence=0.9,
            )
        if act is not None:
            prior_act = act
        results.append(MessageActItem(
            message_id=str(item.get("message_id") or current.get("id") or ""),
            sequence=item.get("sequence"),
            message_acts=[act] if act is not None else [],
            primary_act_analysis=PrimaryActAnalysis(
                primary_act=(
                    "execute_request"
                    if mock_decision.action == "execute_agent"
                    else "work_request"
                    if act is not None
                    and act.act_type == "request"
                    and act.semantic_kind != "none"
                    else "none"
                ),
                predicate=(text if mock_decision.action == "execute_agent" else ""),
                object=(text if mock_decision.action == "execute_agent" else ""),
                immediate_execution=(mock_decision.action == "execute_agent"),
                evidence_spans=(
                    [text] if mock_decision.action == "execute_agent" else []
                ),
            ),
            execution_decision=mock_decision,
        ))
    return MessageActBatchResult(
        schema_version="1.0",
        message_results=results,
    )


def _mock_goal_inquiry_act(
    text: str,
    message: dict[str, Any],
    *,
    prior_act: MessageAct | None,
    active_goal: dict[str, Any] | None,
) -> MessageAct:
    if prior_act is not None:
        semantic_kind = prior_act.semantic_kind
        goal_key = str(prior_act.goal_key or "goal_inquiry")
        goal_text = str(prior_act.goal or text)
        requested_effect = prior_act.requested_effect
        durability = prior_act.durability
        required_capabilities = list(prior_act.required_capabilities)
        link_type = "new_goal"
        link_id = None
    else:
        semantic_kind = str((active_goal or {}).get("semantic_kind") or "none")
        goal_key = str((active_goal or {}).get("semantic_key") or "goal_inquiry")
        goal_text = str((active_goal or {}).get("goal") or text)
        requested_effect = str(
            (active_goal or {}).get("requested_effect") or "read_only"
        )
        durability = str((active_goal or {}).get("durability") or "session")
        required_capabilities = list(
            (active_goal or {}).get("required_capabilities") or []
        )
        link_type = "goal"
        link_id = str((active_goal or {}).get("id") or "") or None
    return MessageAct(
        act_type="question",
        semantic_kind=semantic_kind,
        operation="reference",
        link_type=link_type,
        link_id=link_id,
        goal_key=goal_key,
        goal=goal_text,
        requested_effect=requested_effect,
        durability=durability,
        required_capabilities=required_capabilities,
        evidence_message_ids=[str(message.get("id") or "")],
        confidence=0.95,
    )


def _mock_followup_act(
    text: str,
    message: dict[str, Any],
    *,
    prior_act: MessageAct | None,
    active_goal: dict[str, Any] | None,
) -> MessageAct | None:
    normalized = str(text or "").strip()
    source_kind = (
        prior_act.semantic_kind
        if prior_act is not None
        else str((active_goal or {}).get("semantic_kind") or "none")
    )
    goal_key = (
        prior_act.goal_key
        if prior_act is not None
        else str((active_goal or {}).get("semantic_key") or "")
    )
    goal_text = (
        prior_act.goal
        if prior_act is not None
        else str((active_goal or {}).get("goal") or normalized)
    )
    if source_kind == "none":
        return None
    operation = "refine"
    act_type = "refine"
    if re.search(r"(先不用|不用查|别查|取消|停止|算了)", normalized):
        operation = "cancel"
        act_type = "cancel"
    elif re.search(r"(确认|批准|同意|可以执行|按这个执行|继续执行)", normalized):
        operation = "confirm"
        act_type = "approve"
    facts: list[MessageFact] = []
    tenant = re.search(
        r"(?:租户|tenant)\s*(?:是|为|[:：])?\s*([A-Za-z0-9_-]+)",
        normalized,
        re.I,
    )
    if tenant:
        facts.append(MessageFact(key="tenant", value=tenant.group(1)))
    error_code = re.search(r"\b([45]\d\d)\b", normalized)
    if error_code:
        facts.append(MessageFact(key="error_code", value=error_code.group(1)))
    request_id = re.search(
        r"(?:request\s*id|requestId|请求ID)\s*(?:是|为|[:：])?\s*([A-Za-z0-9_-]+)",
        normalized,
        re.I,
    )
    if request_id:
        facts.append(MessageFact(key="request_id", value=request_id.group(1)))
    if (
        operation == "refine"
        and not facts
        and re.search(
            r"(这份|这个|刚才|里面|其中).{0,24}"
            r"(报告|方案|文档|结果|内容|要求|包含|增加|补充|注意)",
            normalized,
        )
    ):
        facts.append(MessageFact(
            key="additional_requirement",
            value=normalized,
        ))
    if operation == "refine" and not facts:
        return None
    return MessageAct(
        act_type=act_type,
        semantic_kind=source_kind,
        operation=operation,
        link_type="goal" if active_goal and not prior_act else "new_goal",
        link_id=str(active_goal.get("id")) if active_goal and not prior_act else None,
        goal_key=str(goal_key or "service_followup"),
        goal=goal_text,
        fact_updates=facts,
        requested_effect=(
            prior_act.requested_effect
            if prior_act is not None
            else str((active_goal or {}).get("requested_effect") or "read_only")
        ),
        durability=(
            prior_act.durability
            if prior_act is not None
            else str((active_goal or {}).get("durability") or "session")
        ),
        required_capabilities=(
            list(prior_act.required_capabilities)
            if prior_act is not None
            else list((active_goal or {}).get("required_capabilities") or [])
        ),
        evidence_message_ids=[str(message.get("id") or "")],
        confidence=0.9,
    )


def _message_sequence(message: ChatMessage) -> int | None:
    value = message.metadata.get("sequence")
    return value if isinstance(value, int) else None


__all__ = [
    "MESSAGE_ACT_INSTRUCTIONS",
    "MESSAGE_ACT_OUTPUT_SCHEMA",
    "MessageActBatchResult",
    "build_message_act_payload",
    "run_message_act_skill",
    "recover_message_act_semantics",
    "validate_message_act_result",
]
