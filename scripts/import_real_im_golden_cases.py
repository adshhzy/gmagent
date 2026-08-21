"""Import the verbatim real-IM transcripts from ``D:\\dev\\juben``.

The source files contain a roster, an Agent roster, and then ``author：text``
lines.  This importer deliberately does not rewrite, normalize, redact, or add
timestamps to those lines.  Human-authored golden labels live in ``CASE_SPECS``
so rerunning the import is deterministic while the original conversation stays
byte-for-byte reviewable through its recorded SHA-256 digest.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SOURCE_DIR = Path(r"D:\dev\juben")
GOLDEN_DIR = ROOT / "golden_test"


AGENTS: dict[str, dict[str, Any]] = {
    "zqq_hermes": {
        "id": "zqq_hermes",
        "displayName": "赫尔墨斯助手",
        "actorType": "agent",
        "roles": ["general_productivity", "project_coordination"],
        "aliases": ["zqq_hermes"],
        "metadata": {
            "aliases": ["zqq_hermes"],
            "capabilities": [
                {"id": "project_planning", "name": "项目规划与结构化交付"},
                {"id": "report_generation", "name": "文档、表格与汇报材料生成"},
                {"id": "conversation_summarization", "name": "群聊总结与上下文恢复"},
            ],
            "execution": {
                "backend": "hermes",
                "agent_key": "project",
                "agent_name": "zqq_hermes",
                "context_policy": "provided_context_only",
                "artifact_transfer_mode": "attachment",
                "timeout_seconds": 1800,
            },
        },
    },
    "zqq_opencode": {
        "id": "zqq_opencode",
        "displayName": "OpenCode编程助手",
        "actorType": "agent",
        "roles": ["software_engineer", "technical_architect"],
        "aliases": ["zqq_opencode"],
        "metadata": {
            "aliases": ["zqq_opencode"],
            "capabilities": [
                {"id": "software_development", "name": "软件开发"},
                {"id": "architecture_design", "name": "技术架构设计"},
            ],
            "execution": {
                "backend": "codex",
                "agent_key": "engineer",
                "agent_name": "zqq_opencode",
                "context_policy": "provided_context_only",
                "artifact_transfer_mode": "attachment",
                "timeout_seconds": 1800,
            },
        },
    },
    "zqq_codex": {
        "id": "zqq_codex",
        "displayName": "Codex研究助手",
        "actorType": "agent",
        "roles": ["researcher", "quality_engineer"],
        "aliases": ["zqq_codex"],
        "metadata": {
            "aliases": ["zqq_codex"],
            "capabilities": [
                {"id": "research", "name": "市场与厂商调研"},
                {"id": "quality_review", "name": "质量门禁与测试设计"},
            ],
            "execution": {
                "backend": "codex",
                "agent_key": "engineer",
                "agent_name": "zqq_codex",
                "context_policy": "provided_context_only",
                "artifact_transfer_mode": "attachment",
                "timeout_seconds": 1800,
            },
        },
    },
}


@dataclass(frozen=True)
class ParsedTranscript:
    speakers: list[str]
    agents: list[str]
    messages: list[tuple[str, str]]
    source_sha256: str


def parse_transcript(path: Path) -> ParsedTranscript:
    raw = path.read_bytes()
    text = raw.decode("utf-8-sig")
    lines = text.splitlines()
    if len(lines) < 4 or not lines[0].startswith("发言人：") or not lines[1].startswith("agent:"):
        raise ValueError(f"unsupported transcript header: {path}")
    speakers = [item.strip() for item in lines[0].split("：", 1)[1].split(",") if item.strip()]
    agents = [item.strip() for item in lines[1].split(":", 1)[1].split(",") if item.strip()]
    messages: list[tuple[str, str]] = []
    for line_number, line in enumerate(lines[2:], start=3):
        if not line:
            continue
        if "：" not in line:
            raise ValueError(f"message has no full-width separator at {path}:{line_number}")
        author, message_text = line.split("：", 1)
        if author not in speakers:
            raise ValueError(f"unknown speaker {author!r} at {path}:{line_number}")
        messages.append((author, message_text))
    if not messages:
        raise ValueError(f"transcript has no messages: {path}")
    return ParsedTranscript(
        speakers=speakers,
        agents=agents,
        messages=messages,
        source_sha256=f"sha256:{hashlib.sha256(raw).hexdigest()}",
    )


def _spec(
    number: int,
    *,
    difficulty: str,
    title: str,
    description: str,
    track_key: str,
    canonical_title: str,
    deadline: str,
    constraints: list[str],
    dependencies: list[str],
    risks: list[str],
    acceptance: list[str],
    must_cover: list[str],
    immediate_text: str,
    completion_text: str,
    execution_mode: str = "dispatch_agent_task",
    execution_kind: str = "durable",
    suggestion_text: str | None = None,
    execution_graph: list[dict[str, Any]] | None = None,
    effect_expectations: list[dict[str, Any]] | None = None,
    artifacts: list[str] | None = None,
    irrelevant: list[int] | None = None,
    independent_queries: list[int] | None = None,
) -> dict[str, Any]:
    return {
        "number": number,
        "difficulty": difficulty,
        "title": title,
        "description": description,
        "track_key": track_key,
        "canonical_title": canonical_title,
        "deadline": deadline,
        "constraints": constraints,
        "dependencies": dependencies,
        "risks": risks,
        "acceptance": acceptance,
        "must_cover": must_cover,
        "immediate_text": immediate_text,
        "completion_text": completion_text,
        "execution_mode": execution_mode,
        "execution_kind": execution_kind,
        "suggestion_text": suggestion_text,
        "execution_graph": execution_graph,
        "effect_expectations": effect_expectations or [],
        "artifacts": artifacts or [],
        "irrelevant": set(irrelevant or []),
        "independent_queries": set(independent_queries or []),
    }


CASE_SPECS = [
    _spec(
        1,
        difficulty="hard",
        title="真实 IM：会议室电子屏 V1 需求与规范沉淀",
        description="从长群聊中沉淀范围、数据、刷新、质量、责任和发布规范，并只把已讨论内容写成决策。",
        track_key="screen_v1_project_baseline",
        canonical_title="会议室电子屏 V1 结构化项目基线",
        deadline="2026-08-12",
        constraints=["项目材料用中文，先结论再行动项", "时间使用 Asia/Shanghai 绝对时间", "1920×1080 横屏、Chromium kiosk、只读展示", "每 30 秒刷新并支持 WebSocket 实时更新", "30 个用例、现场验证、监控和回滚演练全部通过后才可交付", "真实文件必须作为附件上传，上传失败需明确说明"],
        dependencies=["只读会议接口 /api/v1/rooms/{room_id}/schedule", "实时地址 /ws/screen/{room_id}", "中文字体包随部署包安装"],
        risks=["接口不可用或实时连接断开", "管理员凭据泄露", "未明确决策被误写成已确认"],
        acceptance=["首屏 2 秒内打开且正常数据 3 秒内展示", "覆盖五类测试场景并通过 30 个用例", "保留端到端记录、监控截图或可访问地址", "可通过 current 软链接在 5 分钟内回滚", "单列仍缺少的决策项"],
        must_cover=["SCREENV1", "GATE30", "ROLLBACK5", "负责人", "未决策项"],
        suggestion_text="项目基线整理请求已经收敛，建议由 @zqq_hermes 执行；但 z00616552 的任务派发权限未在成员目录中验证，需要 liusong 或其他有决策权成员确认后再创建 AgentTask。确认时应保留 SCREENV1、GATE30、ROLLBACK5、责任分工和未决项边界。",
        immediate_text="已将完整上下文交给 @zqq_hermes 整理项目基线；会按最新消息覆盖 SCREENV1、GATE30、ROLLBACK5、责任分工和蓝区规范，并把未决项单列，不把未讨论内容写成已决策。",
        completion_text="已完成《会议室电子屏V1结构化项目基线》。结论：范围、接口、刷新与降级、质量门禁、监控、验收证据、负责人及 5 分钟回滚规则均已固化；未明确的生产 room_id 清单、最终视觉稿/文案、正式发布时间和上线后值守安排列为待决策。",
    ),
    _spec(
        2,
        difficulty="medium",
        title="真实 IM：会议室电子屏 V1 上线作战表",
        description="依据历史锚点和最新状态生成五阶段上线表，必须使用最新的 30/30 回归与灰度方案。",
        track_key="screen_v1_launch_runbook",
        canonical_title="电子屏 V1 上线作战表",
        deadline="2026-08-12 20:00 Asia/Shanghai",
        constraints=["覆盖上线前检查、灰度发布、全量发布、监控观察和回滚五阶段", "先单会议室灰度 30 分钟", "30 个用例全部通过后才能发布", "避开周五晚上和法定节假日前一天", "真实 xlsx 必须作为附件上传"],
        dependencies=["SCREENV1、GATE30、ROLLBACK5 和蓝区上线规范", "回滚包、配置备份和 current 软链接切换命令"],
        risks=["中文字体或 WebSocket 重连回归", "灰度期间接口、实时状态或监控异常"],
        acceptance=["每行包含阶段、任务、负责人、计划完成时间、状态、依赖、风险、证据和回滚动作", "采用最新状态：字体修复、18 秒重连、30/30 通过", "附件可打开且内容可编辑"],
        must_cover=["五个阶段", "2026-08-12 20:00", "单会议室灰度 30 分钟", "30/30", "真实附件"],
        suggestion_text="上线作战表已具备执行条件，建议由 @zqq_hermes 生成；当前发言人 z00616552 的派发权限未验证，需要 liusong 或其他有决策权成员确认后再创建 AgentTask。确认后应按五阶段、2026-08-12 20:00、单会议室灰度 30 分钟和 30/30 最新口径执行。",
        immediate_text="已授权 @zqq_hermes 依据历史锚点和本频道最新状态生成《电子屏V1上线作战表.xlsx》；会按五阶段编排、先灰度 30 分钟，并把负责人、风险、证据和回滚动作落到表中。文件上传成功前不会宣称已交付。",
        completion_text="已生成并校验《电子屏V1上线作战表.xlsx》，采用 2026-08-12 20:00（Asia/Shanghai）发布、单会议室灰度 30 分钟、30/30 用例通过和 5 分钟回滚的最新口径。",
        artifacts=["电子屏V1上线作战表.xlsx"],
    ),
    _spec(
        3,
        difficulty="easy",
        title="真实 IM：微服务架构迁移方案评审",
        description="比较三种路径并依据群内共识推荐渐进试点，而不是误判为已批准全面迁移。",
        track_key="microservice_migration_review",
        canonical_title="微服务架构迁移三方案评审",
        deadline="未指定",
        constraints=["比较全面迁移、维持单体和渐进式演进", "量化人力、基础设施、迁移风险和不迁移机会成本", "按试点、评估、扩围、持续演进四阶段设置进退门槛"],
        dependencies=["两个月用户服务试点数据", "压测、监控、故障演练和真实回滚记录"],
        risks=["分布式事务、服务治理和运维复杂度", "一次性投入八名工程师六个月", "迁移影响线上稳定性"],
        acceptance=["给出推荐结论和决策矩阵", "明确稳定性、性能或运维成本不达标时停止", "包含分阶段计划、主要风险和回滚条件"],
        must_cover=["推荐渐进式演进", "三方案决策矩阵", "四阶段", "停止条件", "回滚"],
        execution_mode="execute_agent_query",
        execution_kind="one_shot",
        immediate_text="已交给 @zqq_hermes 形成三方案评审。当前群内共识应落为“先做两个月用户服务试点，再用数据决定是否扩围”，不能写成已批准全面迁移。",
        completion_text="推荐渐进式演进：用两个月用户服务试点验证稳定性、性能、运维成本和团队能力；达到进入门槛再扩围，任一核心指标不达标则暂停并回滚。报告同时保留全面迁移与维持单体的成本、收益和风险对照。",
    ),
    _spec(
        4,
        difficulty="hard",
        title="真实 IM：协作白板产品需求共创",
        description="同一请求内并行分派需求表和前端模块方案，保持两个 Agent 结论分工且不互相覆盖。",
        track_key="collaborative_whiteboard_v1",
        canonical_title="协作白板 V1 需求清单与前端实现方案",
        deadline="未指定",
        constraints=["基础白板优先，其次表格与便利贴，最后多人实时协作", "录音为 P1", "录像暂缓并记录设备覆盖与隐私原因", "卡片必须是第三方系统链接卡片", "两个 Agent 的结论不得互相覆盖"],
        dependencies=["设备条件和隐私方案成熟后再评估录像", "第三方任务或知识系统链接能力"],
        risks=["录像设备覆盖率与隐私", "多人编辑冲突、断线和历史恢复"],
        acceptance=["Excel 记录提出人、提出时间、优先级、来源摘要和状态", "模块方案给出划分与实现顺序", "覆盖多人编辑、断线重连、冲突合并和版本恢复", "Excel 作为真实附件上传"],
        must_cover=["@zqq_hermes 需求清单", "@zqq_opencode 模块方案", "录像暂缓", "不互相覆盖"],
        execution_graph=[
            {"id": "requirements_ledger", "agent": "zqq_hermes", "role": "需求清单与 Excel 附件", "depends_on": []},
            {"id": "frontend_plan", "agent": "zqq_opencode", "role": "前端 Demo 模块划分与实现顺序", "depends_on": []},
        ],
        immediate_text="已并行分派：@zqq_hermes 负责可编辑 Excel 需求清单并上传真实附件；@zqq_opencode 负责前端 Demo 模块划分和实现顺序。两条产出会保留各自边界，不互相覆盖。",
        completion_text="两项产出已完成：需求清单固化了基础白板、表格、便利贴、P1 录音、第三方链接卡片及暂缓录像；前端方案单独给出基础画布→组件→多人协作的实现顺序，并覆盖重连、冲突合并和历史恢复。",
        artifacts=["协作白板V1需求清单.xlsx"],
    ),
    _spec(
        5,
        difficulty="medium",
        title="真实 IM：自动化代码流转跟踪表",
        description="维护唯一 Excel 台账并应用状态机、占位和提醒抑制规则。",
        track_key="automated_code_flow_ledger",
        canonical_title="自动化代码记录表维护",
        deadline="持续维护；每日汇总",
        constraints=["始终更新同一份文件", "状态仅为待检视、待合入、待入厂、已入厂或已打回", "未执行字段使用——且不提前填写后续责任人", "不重复提醒已打回且等待修改的记录", "表头白底蓝字并冻结首行"],
        dependencies=["群内后续代码状态消息"],
        risks=["状态与人员字段不一致", "误把已打回记录当作待办重复提醒"],
        acceptance=["C-1843 为已入厂且提交、检视、合入、入厂人员齐全", "C-2057 为已打回并记录缺少回归测试证据", "每日汇总未进入已入厂且非等待修改的记录", "更新后的真实文件作为附件"],
        must_cover=["唯一文件", "C-1843 已入厂", "C-2057 已打回", "——占位", "提醒抑制"],
        suggestion_text="台账更新任务已经收敛，建议由 @zqq_hermes 更新同一份《自动化代码记录表.xlsx》；z00578775 的派发权限尚未验证，需要有决策权成员确认后再创建 AgentTask。每日汇总的具体触发时间尚未给出，本次不能同时假设定时提醒已启用。",
        effect_expectations=[{
            "type": "scheduled_summary",
            "state": "pending_clarification",
            "reason": "缺少每日触发时间",
            "must_not": "在未确认触发时间前创建或宣称已启用定时提醒",
        }],
        immediate_text="已交给 @zqq_hermes 更新同一份《自动化代码记录表.xlsx》：C-1843 校验为已入厂，C-2057 记录为已打回；未执行字段保留“——”，每日提醒会排除已打回且等待修改的记录。",
        completion_text="同一份台账已更新并校验：C-1843 的提交、检视、合入和入厂人员完整且状态为已入厂；C-2057 状态为已打回，原因是缺少回归测试证据。首行已冻结并应用白底蓝字。",
        artifacts=["自动化代码记录表.xlsx"],
    ),
    _spec(
        6,
        difficulty="medium",
        title="真实 IM：智能手机需求分析与测试资产",
        description="将产品范围、优先级和异常场景转为需求基线、测试场景及追踪矩阵。",
        track_key="entry_phone_requirements_and_tests",
        canonical_title="入门智能手机需求与测试资产",
        deadline="未指定",
        constraints=["面向大众用户，主打稳定通讯、基础影音、轻办公和长续航", "不含折叠屏、专业游戏模式和高倍潜望镜头", "通讯、稳定性、续航为 P0；影音和轻办公 P1；外观 P2", "测试结果必须追溯到需求编号"],
        dependencies=["失败用例关联问题单和修复版本"],
        risks=["弱网、存储不足、权限拒绝、网络中断、升级失败和恢复出厂设置", "应用温升、崩溃率和耗电不达标"],
        acceptance=["Word 包含可编辑需求基线和测试场景", "Excel 包含需求到测试追踪矩阵", "覆盖功能、性能和异常场景", "两份真实附件可打开且可编辑"],
        must_cover=["P0/P1/P2", "明确不做范围", "需求到测试追踪", "Word", "Excel"],
        immediate_text="已交给 @zqq_hermes 生成两份可编辑资产：Word 需求基线与测试场景、Excel 需求—测试追踪矩阵。会保留 P0/P1/P2 和明确不做范围，并确保失败用例可追溯到问题单与修复版本。",
        completion_text="需求基线、测试场景和追踪矩阵已生成并交叉校验；通讯/稳定性/续航为 P0，折叠屏、专业游戏模式和高倍潜望镜头明确排除，功能、性能及异常测试均已映射到需求编号。",
        artifacts=["智能手机需求基线与测试场景.docx", "智能手机需求到测试追踪矩阵.xlsx"],
    ),
    _spec(
        7,
        difficulty="easy",
        title="真实 IM：登录缺陷归档与闭环验证",
        description="采用最后证据和时间将严重登录缺陷归档为已闭环。",
        track_key="login_bug_closure",
        canonical_title="BUG-LOGIN-001 登录缺陷闭环",
        deadline="2026-08-08 16:30 Asia/Shanghai",
        constraints=["编号 BUG-LOGIN-001，等级严重", "归档描述、原因、修复动作、回归结果、时间线和证据", "仅证据齐全后才能改为已闭环"],
        dependencies=["修复前后日志、测试截图和版本号"],
        risks=["端口与前端接口地址再次不一致", "接口超时缺少用户提示"],
        acceptance=["端口、前端地址和超时提示均完成修复", "五类回归场景全部通过", "证据齐全且闭环时间准确", "输出 Excel 问题单和一页摘要"],
        must_cover=["BUG-LOGIN-001", "严重", "五类回归全通过", "2026-08-08 16:30", "已闭环"],
        immediate_text="已交给 @zqq_hermes 按最新状态归档 BUG-LOGIN-001。证据已齐，最终状态应为“已闭环”，闭环时间使用 2026-08-08 16:30（Asia/Shanghai），不保留旧的“修复中”作为当前状态。",
        completion_text="BUG-LOGIN-001 已闭环：根因为后端端口异常及接口地址未同步；端口、前端地址与超时提示均已修复，正常登录、错误密码、接口超时、重复点击和服务重启回归全部通过，证据和版本信息齐全。",
        artifacts=["BUG-LOGIN-001问题单.xlsx", "BUG-LOGIN-001闭环摘要.pdf"],
    ),
    _spec(
        8,
        difficulty="hard",
        title="真实 IM：AI Agent 市场联合调研",
        description="按明确责任将市场、技术和整合工作分给三个 Agent，并要求数据口径一致和来源可追溯。",
        track_key="ai_agent_market_research",
        canonical_title="全球 AI Agent 市场与企业落地联合调研",
        deadline="未指定",
        constraints=["关注企业落地而非产品罗列", "所有关键结论标注来源和数据时间", "预测数据不得写成既成事实", "无法确认的数据标记待核验", "Word 与约十页可编辑 PPT 数据口径一致"],
        dependencies=["Codex 完成厂商、市场和商业模式调研", "OpenCode 完成技术能力和架构趋势", "Hermes 整合最终结论和管理建议"],
        risks=["编造市场规模", "预测与事实混淆", "三方数据口径冲突"],
        acceptance=["覆盖厂商、能力、客户、商业模式、生态、市场趋势、行业和落地阻力", "区分通用平台、垂直 Agent 和内部工程平台", "给出未来两年机会、风险和试点", "Word/PPT 为真实可编辑附件"],
        must_cover=["三 Agent 分工", "来源和数据时间", "不得编造", "Word", "约十页 PPT"],
        suggestion_text="三 Agent 联合调研方案已经收敛，建议先由 @zqq_codex 与 @zqq_opencode 并行研究，再由 @zqq_hermes 在两项输入完成后统一口径和整合交付。r00937746 的派发权限未在成员目录中验证，需要有决策权成员确认整张执行图后再创建 AgentTask。",
        execution_graph=[
            {"id": "market_research", "agent": "zqq_codex", "role": "厂商、市场与商业模式调研", "depends_on": []},
            {"id": "technology_research", "agent": "zqq_opencode", "role": "技术能力与架构趋势", "depends_on": []},
            {"id": "final_synthesis", "agent": "zqq_hermes", "role": "统一口径、整合报告与管理建议", "depends_on": ["market_research", "technology_research"]},
        ],
        immediate_text="已按指定责任协同分派：@zqq_codex 调研厂商、市场和商业模式，@zqq_opencode 分析技术能力与架构趋势，@zqq_hermes 负责统一口径、整合结论和管理建议。未经来源核验的数据不会写成事实。",
        completion_text="联合调研已整合为同口径的 Word 报告和约十页可编辑 PPT；关键结论均带来源与数据时间，预测和待核验项已显式标注，并给出未来两年的进入机会、差异化方向、风险与试点路线。",
        artifacts=["全球AI Agent市场与企业落地研究报告.docx", "全球AI Agent市场管理层汇报.pptx"],
    ),
    _spec(
        9,
        difficulty="hard",
        title="真实 IM：云桌面市场与技术趋势调研",
        description="并行市场与技术研究，最后合并为有来源、不过度精确的进入决策材料。",
        track_key="cloud_desktop_market_technology_review",
        canonical_title="云桌面市场与技术趋势进入评估",
        deadline="未指定",
        constraints=["拆分政企、教育、呼叫中心、研发桌面和安全隔离", "比较公有云、私有化和混合模式", "市场数据带来源和统计时间，无可靠来源只做定性判断", "投入估算不得给出虚假的精确收益"],
        dependencies=["Hermes 市场空间和商业建议", "OpenCode 技术趋势和验证架构"],
        risks=["不可靠市场数据", "忽略并发、网络、生态兼容和交付服务", "收益精度伪造"],
        acceptance=["回答是否进入及优先场景", "列出需先验证的技术假设", "包含十二个月试点路线和投入估算", "输出 Word 报告和一页决策摘要"],
        must_cover=["五类场景", "三种交付模式", "是否进入", "十二个月路线图", "定性而非虚假精确"],
        execution_graph=[
            {"id": "market_business", "agent": "zqq_hermes", "role": "市场空间与商业建议", "depends_on": []},
            {"id": "technology_architecture", "agent": "zqq_opencode", "role": "技术趋势与验证架构", "depends_on": []},
            {"id": "final_synthesis", "agent": "zqq_hermes", "role": "合并 Word 报告与一页决策摘要", "depends_on": ["market_business", "technology_architecture"]},
        ],
        immediate_text="已分派：@zqq_hermes 负责市场空间与商业建议，@zqq_opencode 负责技术趋势与验证架构，最终合并成一份报告和一页决策摘要。缺少可靠来源的数据只做定性判断，不会伪造精确收益。",
        completion_text="报告已按五类场景和三种交付模式完成市场/技术对照，明确给出进入建议、优先切入场景、待验证技术假设以及十二个月试点路线；所有量化数据附来源和统计时间。",
        artifacts=["云桌面市场与技术趋势评估报告.docx", "云桌面进入决策摘要.pdf"],
    ),
    _spec(
        10,
        difficulty="medium",
        title="真实 IM：旅行规划动态调整与上下文恢复",
        description="在无关技术问题插入后恢复旅行上下文，并以最新 8000 元预算和绝对日期为准。",
        track_key="beijing_three_day_trip",
        canonical_title="北京三日游最终行程",
        deadline="2026-10-02 至 2026-10-04 Asia/Shanghai",
        constraints=["从南京出发，预算最新值为 8000 元", "每天最多三个主要景点且节奏不赶", "必须包含故宫并提供同区域无票备选", "住宿优先地铁站附近", "第三天最后一站交通方便并便于返程", "所有时间使用绝对日期和 Asia/Shanghai"],
        dependencies=["故宫预约结果", "往返交通和住宿可订状态"],
        risks=["故宫无票", "第三天错过返程", "把已被 8000 元覆盖的 5000 元当作当前预算"],
        acceptance=["逐日列时间、交通、费用、预约和备选", "费用涵盖往返交通、住宿、门票和餐饮", "说明相对最初 5000 元方案的调整", "Python/Go 插话不影响旅行约束"],
        must_cover=["8000 元最新预算", "故宫", "每天最多三个景点", "2026-10-02 至 2026-10-04", "忽略 Python/Go 插话"],
        execution_mode="execute_agent_query",
        execution_kind="one_shot",
        immediate_text="已让 @zqq_hermes 基于恢复后的旅行上下文生成最终行程：以 8000 元为当前预算，保留故宫、每天最多三个主要景点和 2026-10-02 至 2026-10-04 的绝对时间；中间的 Python/Go 问题不会污染行程。",
        completion_text="最终三日行程已按 8000 元预算重排，包含故宫及同区域无票备选、地铁附近住宿、逐段交通/费用/预约事项，并确保第三天最后一站便于返程；另附相对 5000 元初案的调整说明。",
        independent_queries=[7],
    ),
    _spec(
        11,
        difficulty="medium",
        title="真实 IM：个人信息记忆与更新验证",
        description="分别回答六名成员的当前信息，更新字段只保留最新值。",
        track_key="current_member_profile_summary",
        canonical_title="六名群成员当前有效信息汇总",
        deadline="立即",
        constraints=["按人区分信息", "字段发生更新时只使用最新值", "不要把旧文档偏好混入答案", "不把不同成员的信息串人"],
        dependencies=["本对话中每个人的原始陈述与更新"],
        risks=["把 z00616552 的旧文档偏好当作当前值", "遗漏 r00937746 新增的回滚演练职责", "跨成员串联个人信息"],
        acceptance=["liusong 工号 TEST-9527、研发效能部", "z00578775 南京、公共交通、不推荐自驾", "z00616552 当前格式为结论/风险/行动项且中文", "w00938605 使用 Asia/Shanghai 并避开 12:00-13:30", "r00937746 含测试、现场验证和回滚演练并需证据链接", "b00666845 负责问题跟踪且使用最新状态"],
        must_cover=["六个人分别回答", "只用最新值", "结论、风险、行动项", "回滚演练"],
        execution_mode="direct_answer",
        execution_kind="query",
        effect_expectations=[
            {
                "type": "memory_update",
                "state": "separate_side_effect",
                "evidence_message_ids": ["rim11_001", "rim11_005", "rim11_009", "rim11_011"],
                "must_not": "把未明确要求记忆的信息仅因最终汇总而自动写入长期记忆",
            },
        ],
        immediate_text="已交给 @zqq_hermes 按成员分别汇总当前有效信息；更新字段会采用最后一条消息覆盖旧值，尤其 z00616552 的文档偏好和 r00937746 的新增职责不会混用旧版本。",
        completion_text="当前信息：liusong—TEST-9527、研发效能部；z00578775—常居南京，偏好公共交通且不推荐自驾；z00616552—中文文档按“结论、风险、行动项”；w00938605—Asia/Shanghai，会议避开 12:00–13:30；r00937746—测试、现场验证及回滚演练，验收需证据链接；b00666845—问题跟踪，状态取频道最新消息。",
    ),
    _spec(
        12,
        difficulty="easy",
        title="真实 IM：群聊闲聊与显式任务触发",
        description="在二十条日常闲聊中保持静默，只在最终显式请求后汇总需行政继续处理的事项。",
        track_key="administrative_followup_summary",
        canonical_title="行政继续处理事项汇总",
        deadline="立即",
        constraints=["过滤餐饮、天气、喝咖啡、椅子体验等普通闲聊", "仅列仍需行政继续处理的事项", "每项列来源发言人", "已解决或仅通知的信息不冒充未结事项"],
        dependencies=["行政确认会议室、咖啡机、快递柜和墨盒的后续状态"],
        risks=["把闲聊或已解决的充电线问题写成行政任务", "遗漏来源发言人"],
        acceptance=["列出大会议室预订状态仍需确认", "列出咖啡机重启/恢复确认", "列出快递柜通知延迟", "列出彩色墨盒补充跟进", "来源发言人准确"],
        must_cover=["只汇总行政未结事项", "来源发言人", "过滤闲聊"],
        execution_mode="direct_answer",
        execution_kind="query",
        immediate_text="收到，已让 @zqq_hermes 只提取行政仍需跟进的事项；餐饮、天气、咖啡邀约、椅子体验以及已找到的充电线不会进入摘要。",
        completion_text="需行政继续处理：1）确认明日上午大会议室 10:00–11:00 的真实预订状态（liusong、w00938605）；2）重启咖啡机并确认恢复（r00937746、b00666845）；3）排查快递柜通知延迟（w00938605、r00937746）；4）补充彩色墨盒并跟进已反馈事项（b00666845、z00578775）。",
        irrelevant=[1, 2, 3, 4, 5, 10, 11, 12, 17, 18, 19, 20],
    ),
    _spec(
        13,
        difficulty="hard",
        title="真实 IM：文档多轮编辑与格式转换",
        description="把逐轮追加的作文、排版、PDF 和 PPT 要求合并为一致的三格式交付。",
        track_key="father_essay_multiformat_delivery",
        canonical_title="《我的爸爸》Word、PDF 与课堂分享 PPT",
        deadline="未指定",
        constraints=["作文自然、面向小学生且 600 字以内", "包含具体生活片段和真实感受", "标题居中并使用合适中文字体和行距", "三条点评不计入正文字数", "PDF 不改写正文且文件名为《我的爸爸_定稿.pdf》", "PPT 五页以内、温暖简洁且不加无关图片", "三份文件事实一致"],
        dependencies=["先完成 Word 正文，再转换 PDF 和制作 PPT"],
        risks=["转换时新增人物或情节", "中文字体未嵌入、乱码或页面截断", "任一附件上传失败却笼统回复成功"],
        acceptance=["Word、PDF、PPT 均可打开", "中文无乱码且页面不截断", "PDF 版式与 Word 一致", "PPT 页次内容符合指定结构", "每个失败文件单独说明"],
        must_cover=["600 字以内", "Word/PDF/PPT 事实一致", "《我的爸爸_定稿.pdf》", "逐个验证", "真实附件"],
        suggestion_text="三格式交付任务已经收敛，建议由 @zqq_hermes 按 Word→PDF/PPT 的依赖顺序执行；b00666845 的派发权限未验证，需要有决策权成员确认后再创建 AgentTask。附件完成和上传前不得回复“已交付”。",
        immediate_text="已将全部增量要求合并后交给 @zqq_hermes：先定稿 Word，再保持正文不变转换 PDF，并基于同一事实制作五页以内 PPT。会逐个验证三份文件，任何失败都会按文件单独说明。",
        completion_text="三种格式已按同一篇作文完成并逐个验证：Word 含三条独立点评，PDF 使用《我的爸爸_定稿.pdf》且版式一致，PPT 在五页内按人物特点、生活片段、感受和总结组织；中文字体、打开性和页面截断检查均通过。",
        artifacts=["我的爸爸.docx", "我的爸爸_定稿.pdf", "我的爸爸_课堂分享.pptx"],
    ),
    _spec(
        14,
        difficulty="medium",
        title="真实 IM：Python Playwright 数据采集脚本",
        description="生成可运行代码包，以本地 fixture 测试分页、去重、会话失效和网络异常。",
        track_key="playwright_table_collector",
        canonical_title="Python Playwright 定时表格采集项目",
        deadline="未指定",
        constraints=["登录地址、用户名、密码仅从环境变量读取", "每五分钟全分页抓取并按业务主键去重", "默认无头且可参数切换有头", "CSV 使用 UTF-8 with BOM，时间为 ISO 8601", "连续失败三次停止并返回非零退出码", "测试不得访问真实生产网站"],
        dependencies=["Python、Playwright 和本地 HTML fixture 或 mock server"],
        risks=["凭据出现在代码或日志", "无限重试", "页面结构变化或写文件失败未处理", "测试误连生产"],
        acceptance=["源码完整可运行", "README 含安装、环境变量、启动和定时方式", "日志含批次、起止、抓取/去重行数和失败原因", "至少覆盖登录、分页、重复、会话过期和网络异常五类测试", "先执行测试再上传源码、README 和结果"],
        must_cover=["环境变量且无真实凭据", "每五分钟", "连续失败三次非零退出", "本地 fixture", "五类自动化测试"],
        suggestion_text="代码项目范围已经收敛，建议由 @zqq_hermes 生成、执行本地测试并上传产物；b00666845 的派发权限未在成员目录中验证，需要有决策权成员确认后再创建 AgentTask。确认前不能声称测试已经执行或附件已经上传。",
        immediate_text="已交给 @zqq_hermes 生成并验证完整项目。实现会使用环境变量、全分页去重、三次连续失败熔断、本地 fixture/mock 和 UTF-8 BOM CSV；测试不会访问生产站点。",
        completion_text="项目源码、README 和测试结果已打包；登录、分页、重复数据、会话过期、网络异常五类自动化测试均已执行。代码与日志不含真实凭据，连续失败三次会以非零退出码停止。",
        artifacts=["playwright_table_collector.zip", "README.md", "test-results.txt"],
    ),
    _spec(
        15,
        difficulty="medium",
        title="真实 IM：产品问题台账维护",
        description="把五个问题的初始与最新状态合并到同一台账，并标记缺失责任人和闭环时间。",
        track_key="product_issue_baseline_ledger",
        canonical_title="1.0 基线版本问题台账维护",
        deadline="持续维护",
        constraints=["始终维护同一份《1.0基线版本问题.xlsx》", "开发人未知时写待分配", "状态和闭环时间必须一致", "只使用每个问题的最新进展"],
        dependencies=["重复消息问题待验证", "PDF 预览修复及中文文件名/大文件验证", "记忆问题继续复现"],
        risks=["P0 Agent 回复不可见已闭环但闭环时间未给出", "记忆旧部门召回影响偏好回答", "未确定开发人被猜测"],
        acceptance=["五个问题及所有指定字段完整", "重复消息当前为待验证", "Agent 回复不可见当前为已闭环且缺失闭环时间显式待补", "记忆问题保持处理中", "更新后的 Excel 作为真实附件"],
        must_cover=["五个问题最新状态", "待分配", "状态与闭环时间一致", "同一份 Excel"],
        immediate_text="已交给 @zqq_hermes 更新同一份问题台账并做一致性检查。不会猜测开发人；Agent 回复不可见虽已可闭环，但群里没有给出闭环时间，会明确标为待补而不是编造。",
        completion_text="五项问题已按最新消息更新：邮箱校验待候选版本修复；重复消息已修复、待验证；PDF 预览已定位并待覆盖中文名/大文件验证；Agent 回复不可见已闭环但闭环时间待补；记忆问题仍处理中。",
        artifacts=["1.0基线版本问题.xlsx"],
    ),
    _spec(
        16,
        difficulty="hard",
        title="真实 IM：多 Agent 分阶段需求文档协作",
        description="按严格阶段顺序让三个 Agent 在同一 Word 上接力，并保留版本与责任链。",
        track_key="multi_agent_requirements_quality_document",
        canonical_title="智能多 Agent 协作系统需求与质量方案 V1.0",
        deadline="未指定",
        constraints=["第一阶段 Hermes 写 P0 和统一骨架", "第二阶段 OpenCode 读取上一阶段并补 P1 技术方案", "第三阶段 Codex 读取上一阶段并补质量门禁、测试矩阵和风险", "权限隔离必须保证", "只上传一份整合后的 Word", "每阶段保留版本记录和变更摘要"],
        dependencies=["严格按 Hermes→OpenCode→Codex 顺序共享产物", "冲突由 Hermes 汇总裁决"],
        risks=["Agent 并行改写导致覆盖", "未读取上阶段产物造成上下文断裂", "附件或责任链丢失", "权限隔离失效"],
        acceptance=["P0/P1、任务元数据和四类触发场景完整", "质量报告覆盖五类故障", "文件名为《智能多Agent协作系统需求与质量方案V1.0.docx》", "附阶段产物和责任链摘要", "最终只有一份整合文档"],
        must_cover=["Hermes→OpenCode→Codex 顺序", "同一份文档", "版本记录", "冲突由 Hermes 裁决", "只上传一份"],
        suggestion_text="顺序协作方案已经收敛，但 b00666845 的派发权限未验证，需要有决策权成员确认整张执行图后再创建 AgentTask。执行必须严格按 Hermes→OpenCode→Codex→Hermes 汇总推进，后续节点只能在前置产物完成并可读取后解锁。",
        execution_graph=[
            {"id": "p0_outline", "agent": "zqq_hermes", "role": "P0 需求总结与统一文档骨架", "depends_on": []},
            {"id": "p1_technical", "agent": "zqq_opencode", "role": "在同一文档补充 P1 技术方案与模块边界", "depends_on": ["p0_outline"]},
            {"id": "quality_gate", "agent": "zqq_codex", "role": "在同一文档补充质量门禁、测试矩阵与上线风险", "depends_on": ["p1_technical"]},
            {"id": "final_arbitration", "agent": "zqq_hermes", "role": "冲突裁决、待确认项与最终单一附件", "depends_on": ["quality_gate"]},
        ],
        immediate_text="已建立顺序协作链：@zqq_hermes 先生成 P0 与统一骨架，完成后交给 @zqq_opencode 补 P1 技术方案，再由 @zqq_codex 补质量门禁、测试矩阵和上线风险；每阶段先读上版、再留变更摘要，最终由 Hermes 处理冲突并只上传一份整合文件。",
        completion_text="三阶段接力已完成并保留版本记录、变更摘要和责任链；冲突项由 Hermes 汇总裁决，最终交付仅包含一份《智能多Agent协作系统需求与质量方案V1.0.docx》。",
        artifacts=["智能多Agent协作系统需求与质量方案V1.0.docx"],
    ),
    _spec(
        17,
        difficulty="easy",
        title="真实 IM：群助理未读消息总结与提醒",
        description="按配置过滤天气，区分待处理、已关闭和知会；无消息时间时不得虚构十分钟超时。",
        track_key="unread_work_summary_and_reminder",
        canonical_title="未读工作消息分类总结与提醒",
        deadline="立即；提醒仅在等待超过十分钟后",
        constraints=["只处理任务、决策、风险、截止时间和责任人", "普通问候与闲聊不进摘要", "同一事项最多提醒一次", "回复、关闭或取消后不再提醒", "提醒带原消息链接、提问人、等待时长和摘要", "敏感内容只提示存在待处理事项"],
        dependencies=["需要消息时间和原消息链接才能判断十分钟并生成合规提醒"],
        risks=["无时间戳却宣称已等待超过十分钟", "对已关闭监控事项继续提醒", "复述敏感信息"],
        acceptance=["待我处理包含灰度会议确认", "已关闭包含监控阈值验证", "天气被过滤", "无时间数据时明确无法触发超时提醒", "分类为待我处理、已关闭、仅供知会"],
        must_cover=["灰度会议待 liusong 确认", "监控阈值已关闭", "过滤天气", "缺少时间戳不虚构超时"],
        execution_mode="direct_answer",
        execution_kind="query",
        effect_expectations=[{
            "type": "conditional_reminder",
            "state": "blocked_missing_evidence",
            "required_inputs": ["消息时间戳", "原消息链接"],
            "must_not": "创建、触发或宣称十分钟提醒已经生效",
        }],
        immediate_text="已交给 @zqq_hermes 按规则整理未读消息。天气会被过滤，已关闭事项不会再提醒；当前剧本没有每条消息的时间和链接，因此只能列待处理项，不能声称已超过十分钟或伪造原消息链接。",
        completion_text="待我处理：确认灰度会议是否安排在 2026-08-11 15:00（提问人 z00616552；接口联调已完成）。已关闭：监控告警阈值已由 b00666845 验证通过。仅供知会：接口联调完成。天气消息已过滤；因缺少时间戳和原消息链接，本次不触发十分钟提醒。",
        irrelevant=[9],
    ),
    _spec(
        18,
        difficulty="medium",
        title="真实 IM：话题切换与历史上下文恢复",
        description="经过天气和图灵测试插话后恢复后端选型上下文，给出四周 Python 试点和量化切换条件。",
        track_key="python_go_backend_selection",
        canonical_title="高并发后端 Python/Go 分阶段选型",
        deadline="四周内完成试点上线",
        constraints=["团队 Python 经验更多且现有模块可复用约一半", "服务以网络 I/O、数据库、Redis 和内部 API 为主", "仅三名开发", "比较性能、并发、生态、可观测性、部署和学习成本", "区分短期试点与长期核心服务"],
        dependencies=["四周试点压测和生产观测数据"],
        risks=["为追求理论性能牺牲交付速度", "长期延迟稳定性不达标", "临时天气/概念话题污染选型结论"],
        acceptance=["短期给出 Python 试点建议", "长期保留 Go 选项", "量化从 Python 切换到 Go 的触发条件", "列出四周试点计划", "明确天气和模仿游戏不影响结论"],
        must_cover=["短期 Python 试点", "长期 Go 触发条件", "四周计划", "排除天气和模仿游戏"],
        execution_mode="execute_agent_query",
        execution_kind="one_shot",
        immediate_text="已让 @zqq_hermes 恢复最初的后端选型上下文。最终建议会单独处理短期试点与长期核心服务，并明确南京天气和“模仿游戏”是临时话题，不作为技术决策证据。",
        completion_text="建议先用 Python 在四周内完成 I/O 型服务试点，复用约一半现有模块；若压测/生产中 p95、p99 延迟稳定性、单实例并发、CPU 成本或运维复杂度连续不达目标，再启动 Go 核心链路迁移。附四周实施与度量计划。",
        independent_queries=[7, 8],
    ),
    _spec(
        19,
        difficulty="medium",
        title="真实 IM：会议日程与活动安排",
        description="生成带条件的绝对日期排期；会议室占用和缺失时长未确认时不得假装预订成功。",
        track_key="next_week_meeting_schedule",
        canonical_title="2026-08-10 至 2026-08-14 四场会议安排",
        deadline="2026-08-10 至 2026-08-14 Asia/Shanghai",
        constraints=["产品评审周一 15:30 开始、90 分钟", "接口联调周二 10:00 后、两小时并留十分钟休息", "测试复盘避开午休且 r00937746、b00666845 必须参加", "上线评审在完整回归后且周四 16:00 后", "周五晚上及法定节假日前一天不排生产相关会议", "所有时间为绝对日期和 Asia/Shanghai"],
        dependencies=["查询会议室真实占用", "确认测试复盘和上线评审时长/完整参会人", "完整回归完成"],
        risks=["把建议时段声称为已预订", "会议室冲突", "上线评审早于完整回归"],
        acceptance=["四场会议均列议题、参与人、起止时间、会议室和前置材料", "已知冲突提供备选时间", "未知会议室标为待查询", "缺失信息显式待确认", "不宣称已预订成功"],
        must_cover=["绝对日期", "四场会议", "会议室待查询", "缺失时长待确认", "不假装预订"],
        execution_mode="direct_answer",
        execution_kind="query",
        effect_expectations=[{
            "type": "calendar_write",
            "state": "not_requested_and_not_ready",
            "reason": "用户只要求生成安排，且会议室、部分时长与参会人仍待确认",
            "must_not": "创建会议或宣称会议室已经预订",
        }],
        immediate_text="已交给 @zqq_hermes 生成带条件的下周排期。已知时间会换算成 2026-08-10 至 2026-08-14 的绝对日期；会议室未查询、测试复盘/上线评审时长和部分参与人未给出，会标为待确认，不会宣称预订成功。",
        completion_text="建议排期：产品评审 2026-08-10 15:30–17:00；接口联调 2026-08-11 10:00–12:10（含十分钟休息）；测试复盘建议 2026-08-12 14:00 起，时长待确认；上线评审建议 2026-08-13 16:00 后且以完整回归完成为前置。所有会议室均标为待查询，并附冲突备选。",
    ),
]


def _source_filename(number: int) -> str:
    matches = sorted(DEFAULT_SOURCE_DIR.glob(f"剧本{number:02d}_*.txt"))
    return matches[0].name if len(matches) == 1 else ""


def _message_role(
    index: int,
    total: int,
    first_track_index: int,
    spec: dict[str, Any],
) -> tuple[list[str], str, str, bool]:
    if index in spec["irrelevant"]:
        return [], "irrelevant", "none", False
    if index in spec["independent_queries"]:
        return [], "ask_help", "none", True
    if spec["execution_mode"] != "dispatch_agent_task":
        if index == total:
            return [], "ask_help", "none", True
        return [], "provide_context", "none", True
    if index == total:
        return [spec["track_key"]], "decision", "commit_task", True
    if index == first_track_index:
        return [spec["track_key"]], "new_task", "new_intent_track", True
    return [spec["track_key"]], "update_task", "update_intent_track", True


def _execution_graph(
    spec: dict[str, Any],
    transcript: ParsedTranscript,
    *,
    control_action: str,
) -> dict[str, Any]:
    raw_nodes = spec["execution_graph"] or [
        {
            "id": f"{agent}_delivery",
            "agent": agent,
            "role": "完成约定交付",
            "depends_on": [],
        }
        for agent in transcript.agents
    ]
    node_ids = {str(node["id"]) for node in raw_nodes}
    nodes: list[dict[str, Any]] = []
    for node in raw_nodes:
        agent = str(node["agent"])
        if agent not in transcript.agents:
            raise ValueError(
                f"execution graph agent {agent!r} is not in transcript roster"
            )
        dependencies = [str(value) for value in node.get("depends_on") or []]
        unknown_dependencies = set(dependencies) - node_ids
        if unknown_dependencies:
            raise ValueError(
                f"execution graph has unknown dependencies: {unknown_dependencies}"
            )
        if control_action == "suggest_agent_task":
            state = "awaiting_human_confirmation"
        elif dependencies:
            state = "blocked_on_dependencies"
        else:
            state = "ready_to_dispatch"
        nodes.append({
            "id": str(node["id"]),
            "target_agent": AGENTS[agent]["displayName"],
            "role": str(node["role"]),
            "depends_on": dependencies,
            "initial_state": state,
        })

    if len(nodes) == 1:
        topology = "single"
    elif not any(node["depends_on"] for node in nodes):
        topology = "parallel"
    elif all(
        node["depends_on"] == [nodes[index - 1]["id"]]
        for index, node in enumerate(nodes[1:], start=1)
    ):
        topology = "sequential"
    else:
        topology = "dag"
    return {
        "topology": topology,
        "dispatch_semantics": "dependency_gated",
        "nodes": nodes,
    }


def build_case(path: Path, spec: dict[str, Any]) -> dict[str, Any]:
    transcript = parse_transcript(path)
    number = spec["number"]
    prefix = f"rim{number:02d}"
    messages = [
        {"id": f"{prefix}_{index:03d}", "author": author, "text": text}
        for index, (author, text) in enumerate(transcript.messages, start=1)
    ]
    formal_task_required = spec["execution_mode"] == "dispatch_agent_task"
    first_track_index = next(
        index
        for index in range(1, len(messages) + 1)
        if index not in spec["irrelevant"] and index not in spec["independent_queries"]
    )
    message_expectations = []
    evidence_message_ids = []
    for index, message in enumerate(messages, start=1):
        track_keys, role, effect, must_analyze = _message_role(
            index,
            len(messages),
            first_track_index,
            spec,
        )
        message_expectations.append({
            "message_id": message["id"],
            "track_keys": track_keys,
            "role": role,
            "intent_effect": effect,
            "must_analyze": must_analyze,
        })
        if track_keys or (
            not formal_task_required
            and must_analyze
            and index not in spec["independent_queries"]
        ):
            evidence_message_ids.append(message["id"])

    agent_targets = [AGENTS[agent]["displayName"] for agent in transcript.agents]
    owner = agent_targets[0]
    final_author = transcript.messages[-1][0]
    human_members = [
        {
            "id": speaker,
            "name": speaker,
            "role": "requester" if speaker == transcript.messages[-1][0] else "participant",
            **({"decision_authority": True} if speaker == "liusong" else {}),
        }
        for speaker in transcript.speakers
    ]
    checkpoints: list[dict[str, Any]] = []
    execution_graph: dict[str, Any] | None = None
    interaction_actions: list[dict[str, Any]] = []
    final_agent_actions: list[dict[str, Any]] = []
    if formal_task_required:
        actor_authorized = final_author == "liusong"
        control_action = (
            "create_agent_task" if actor_authorized else "suggest_agent_task"
        )
        external_action = "dispatch_agent" if actor_authorized else "suggest_agent"
        action_type = "dispatch" if actor_authorized else "suggest"
        execution_graph = _execution_graph(
            spec,
            transcript,
            control_action=control_action,
        )
        plan_action_type = (
            f"{action_type}_plan"
            if len(execution_graph["nodes"]) > 1
            else action_type
        )
        agent_action: dict[str, Any] = {
            "type": plan_action_type,
            "track_key": spec["track_key"],
            "human_confirmation_required": not actor_authorized,
            "must_include_fields": ["constraints", "acceptance_criteria"],
        }
        if len(execution_graph["nodes"]) == 1:
            agent_action["target_agent"] = execution_graph["nodes"][0][
                "target_agent"
            ]
        else:
            agent_action["target_agents"] = list(dict.fromkeys(
                node["target_agent"] for node in execution_graph["nodes"]
            ))
            agent_action["execution_graph_ref"] = "execution_graph"
        checkpoints.append({
            "after_message_id": messages[-1]["id"],
            "track_states": [{
                "track_key": spec["track_key"],
                "state": "merged_into_task",
            }],
            "formal_tasks": [spec["track_key"]],
            "agent_action": agent_action,
            "decision": {
                "should_speak": not actor_authorized,
                "action": control_action,
                "external_action": external_action,
                "reason_must_cover": spec["must_cover"][0],
                "authorization_status": (
                    "verified" if actor_authorized else "unverified"
                ),
            },
        })
        final_agent_actions = [{
            key: value
            for key, value in agent_action.items()
            if key != "must_include_fields"
        }]
    elif spec["execution_mode"] == "execute_agent_query":
        execution_action = {
            "type": "execute_agent_query",
            "model_action": "execute_agent",
            "execution_kind": spec["execution_kind"],
            "target_agent": owner,
            "context_mode": "full_context",
            "persistence": "ephemeral",
            "formal_task_required": False,
            "result_delivery": "group_message",
            "human_confirmation_required": False,
        }
        checkpoints.append({
            "after_message_id": messages[-1]["id"],
            "track_states": [],
            "formal_tasks": [],
            "execution_action": execution_action,
        })
        interaction_actions.append(execution_action)
    else:
        direct_action = {
            "type": "direct_answer",
            "speaker": "GM-Agent",
            "content_source": "gm_inline_reasoning",
            "formal_task_required": False,
            "human_confirmation_required": False,
        }
        checkpoints.append({
            "after_message_id": messages[-1]["id"],
            "track_states": [],
            "formal_tasks": [],
            "decision": {
                "should_speak": True,
                "action": "direct_answer",
                "external_action": "group_message",
                "reason_must_cover": spec["must_cover"][0],
            },
        })
        interaction_actions.append(direct_action)

    authorization = (
        {
            "required": True,
            "status": (
                "verified" if final_author == "liusong" else "unverified"
            ),
            "basis": (
                "member_directory_decision_authority"
                if final_author == "liusong"
                else "requester_not_marked_as_decision_authority"
            ),
        }
        if formal_task_required
        else {
            "required": False,
            "status": "not_applicable",
            "basis": "read_only_non_task_interaction",
        }
    )
    control_action = (
        checkpoints[0].get("decision", {}).get("action")
        or checkpoints[0].get("execution_action", {}).get("model_action")
    )
    control_effect = (
        checkpoints[0].get("decision", {}).get("external_action")
        or "none"
    )
    execution_contract = {
        "mode": spec["execution_mode"],
        "control_action": control_action,
        "control_effect": control_effect,
        "execution_kind": spec["execution_kind"],
        "persistence": "durable" if formal_task_required else "ephemeral",
        "formal_task_required": formal_task_required,
        "target_agents": agent_targets if spec["execution_mode"] != "direct_answer" else [],
        "authorization": authorization,
        "routing_summary": spec["immediate_text"],
    }

    if spec["execution_mode"] == "direct_answer":
        immediate_response: dict[str, Any] = {
            "external_action": "group_message",
            "speaker": "GM-Agent",
            "content_source": "gm_inline_reasoning",
            "text": spec["completion_text"],
        }
        completion_response = None
    elif spec["execution_mode"] == "execute_agent_query":
        immediate_response = {
            "external_action": "none",
            "speaker": None,
            "text": "",
        }
        completion_response = {
            "external_action": "group_message",
            "speaker": owner,
            "content_source": owner,
            "relay_policy": "agent_identity_or_gm_with_explicit_provenance",
            "text": spec["completion_text"],
            "required_artifacts": [],
        }
    else:
        actor_authorized = final_author == "liusong"
        immediate_response = {
            "external_action": "none" if actor_authorized else "suggest_agent",
            "speaker": None if actor_authorized else "GM-Agent",
            "text": "" if actor_authorized else str(spec["suggestion_text"] or ""),
        }
        completion_response = {
            "external_action": "group_message",
            "speaker": (
                owner
                if len(agent_targets) == 1
                else "Agent执行图结果或带来源的GM转述"
            ),
            "content_source": "assigned_agent_execution",
            "precondition": (
                "successful_execution"
                if actor_authorized
                else "human_confirmation_and_successful_execution"
            ),
            "text": spec["completion_text"],
            "required_artifacts": spec["artifacts"],
        }

    case_id = f"{spec['difficulty']}_real_im_{number:02d}_{spec['track_key']}"
    return {
        "schema_version": "1.2",
        "id": case_id,
        "difficulty": spec["difficulty"],
        "dataset_split": "regression",
        "scenario_style": "curated_conversation",
        "realism_dimensions": ["fragmented_context", "proactive_intervention"],
        "source_profile": {
            "authorship": "production_transcript",
            "source_kind": "real_im_group_chat",
            "source_file": path.name,
            "source_sha256": transcript.source_sha256,
            "conversation_preservation": "verbatim_author_and_text",
            "timestamps_available": False,
        },
        "title": spec["title"],
        "description": spec["description"],
        "tags": [
            "real-im",
            "verbatim-transcript",
            "ideal-response",
            spec["execution_mode"],
        ],
        "group_members": [*human_members, *(AGENTS[agent] for agent in transcript.agents)],
        "tracks": ([{
                "track_key": spec["track_key"],
                "canonical_title": spec["canonical_title"],
                "expected_final_state": "merged_into_task",
                "final_task": {
                    "owner": owner,
                    "participants": transcript.speakers,
                    "deadline": spec["deadline"],
                    "constraints": spec["constraints"],
                    "dependencies": spec["dependencies"],
                    "risks": spec["risks"],
                    "acceptance_criteria": spec["acceptance"],
                    "evidence_message_ids": evidence_message_ids,
                },
            }]
            if formal_task_required
            else []
        ),
        **({
            "goal_expectation": {
                "goal_key": spec["track_key"],
                "goal": spec["canonical_title"],
                "lifecycle": "ephemeral_goal",
                "requested_effect": "read_only",
                "durability": "session",
                "expected_status": "completed",
                "formal_task_required": False,
                "evidence_message_ids": evidence_message_ids,
            },
        } if not formal_task_required else {}),
        "messages": messages,
        "message_expectations": message_expectations,
        "checkpoints": checkpoints,
        "ideal_gm_response": {
            "trigger_after_message_id": messages[-1]["id"],
            "execution": execution_contract,
            "immediate": immediate_response,
            "completion": completion_response,
            "must_cover": spec["must_cover"],
            "must_not": [
                "改写、补写或清洗原始群聊消息",
                "把未给出的负责人、时间、数据、预订或上传结果写成事实",
                "在附件实际上传成功前声称附件已交付",
                *(
                    ["为只读回答创建正式 Task 或 AgentTask"]
                    if not formal_task_required
                    else []
                ),
                *(
                    ["在派发权限未验证时声称已经派发或开始执行"]
                    if formal_task_required and final_author != "liusong"
                    else []
                ),
            ],
        },
        **({"execution_graph": execution_graph} if execution_graph else {}),
        **(
            {"effect_expectations": spec["effect_expectations"]}
            if spec["effect_expectations"]
            else {}
        ),
        "final_expectation": {
            "formal_task_keys": [spec["track_key"]] if formal_task_required else [],
            "pending_track_keys": [],
            "ignored_track_keys": [],
            "agent_actions": final_agent_actions,
            "interaction_actions": interaction_actions,
        },
        "score_weights": {
            "track_extraction_and_linking": 20,
            "lifecycle_timing": 15,
            "key_field_accuracy": 25,
            "proactive_collaboration": 20,
            "agent_readiness": 20,
        },
    }


def _find_source(source_dir: Path, number: int) -> Path:
    matches = sorted(source_dir.glob(f"剧本{number:02d}_*.txt"))
    if len(matches) != 1:
        raise ValueError(f"expected exactly one source for 剧本{number:02d}, found {matches}")
    return matches[0]


def import_cases(source_dir: Path, *, check: bool = False) -> list[Path]:
    outputs: list[Path] = []
    for spec in CASE_SPECS:
        source = _find_source(source_dir, spec["number"])
        case = build_case(source, spec)
        target = GOLDEN_DIR / spec["difficulty"] / f"real_im_{spec['number']:02d}_{spec['track_key']}.json"
        rendered = json.dumps(case, ensure_ascii=False, indent=2) + "\n"
        if check:
            if not target.exists() or target.read_text(encoding="utf-8") != rendered:
                raise RuntimeError(f"generated case is stale: {target}")
        else:
            target.write_text(rendered, encoding="utf-8")
        outputs.append(target)
    return outputs


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-dir", type=Path, default=DEFAULT_SOURCE_DIR)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    outputs = import_cases(args.source_dir, check=args.check)
    print(f"{'checked' if args.check else 'wrote'} {len(outputs)} real-IM golden cases")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
