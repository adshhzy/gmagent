from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gmagent.presets import complete_group_members, resolve_scenario_style


GOLDEN = ROOT / "golden_test"
LEVELS = ("easy", "medium", "hard", "extreme")
DATASET_SPLITS = ("regression", "dev", "held_out")
# Generated cases intentionally stay out of held_out.  The generated medium,
# hard, and extreme cases reuse task templates and surface forms, so placing
# siblings in held_out would leak regression/dev wording into release scores.
# The 12 independently authored cases form the held-out partition instead.
GENERATED_SPLITS = ("regression", "dev", "regression")
WEIGHTS = {
    "track_extraction_and_linking": 25,
    "lifecycle_timing": 20,
    "key_field_accuracy": 30,
    "proactive_collaboration": 20,
    "agent_readiness": 5,
}


TASKS = [
    {
        "key": "release_checklist",
        "title": "会员中心灰度发布检查清单",
        "owner": "QA-楚",
        "deadline": "周四 18:00",
        "constraint": "覆盖登录、支付和权益发放 smoke",
        "dependency": "灰度环境和候选构建包",
        "acceptance": "P0/P1 用例全部通过并附失败截图",
        "agent": "测试用例助手",
    },
    {
        "key": "pricing_scan",
        "title": "协作产品公开价格调研",
        "owner": "产品-苏",
        "deadline": "周五 12:00",
        "constraint": "来源仅限官网价格页和帮助中心",
        "dependency": "下周定价评审会",
        "acceptance": "输出价格对比表、来源链接和三条定位建议",
        "agent": "调研助手",
    },
    {
        "key": "renewal_list",
        "title": "高风险续费客户跟进名单",
        "owner": "运营-唐",
        "deadline": "今天 17:00",
        "constraint": "只包含 ARR 超过十万且活跃下降超过 20% 的客户",
        "dependency": "CRM 客户活跃度导出",
        "acceptance": "每位客户包含负责人、风险信号和下一步建议",
        "agent": "数据运维助手",
    },
    {
        "key": "activation_dashboard",
        "title": "新用户激活漏斗看板",
        "owner": "数据-高",
        "deadline": "周三 16:00",
        "constraint": "按渠道和地区提供切片",
        "dependency": "埋点口径表 v3",
        "acceptance": "产品负责人核对五个漏斗步骤及转化率",
        "agent": "数据运维助手",
    },
    {
        "key": "customer_notice",
        "title": "结账故障客户说明",
        "owner": "客服-林",
        "deadline": "今天 15:00",
        "constraint": "发出前必须经过法务审批",
        "dependency": "事故影响范围和修复时间线",
        "acceptance": "客服与法务共同确认对外口径",
        "agent": "内容撰写助手",
    },
    {
        "key": "reconciliation",
        "title": "订单退款优惠券对账报告",
        "owner": "财务-郑",
        "deadline": "周五 18:00",
        "constraint": "只读查询，不得写入生产主库",
        "dependency": "只读副本和支付流水",
        "acceptance": "解释全部差异并由财务复核",
        "agent": "数据运维助手",
    },
    {
        "key": "campaign_assets",
        "title": "夏季活动落地页与邮件素材",
        "owner": "设计-姚",
        "deadline": "周三 15:00",
        "constraint": "主视觉、三封邮件和 UTM 链接使用同一活动口径",
        "dependency": "品牌色规范和法务免责声明",
        "acceptance": "市场负责人验收桌面端与移动端素材",
        "agent": "内容撰写助手",
    },
    {
        "key": "incident_review",
        "title": "结账接口 500 事故复盘",
        "owner": "SRE-方",
        "deadline": "明天 14:00",
        "constraint": "时间线精确到分钟并区分诱因和根因",
        "dependency": "网关日志、发布记录和告警历史",
        "acceptance": "输出根因、影响、修复和防复发行动项",
        "agent": "复盘总结助手",
    },
    {
        "key": "api_migration",
        "title": "合作方 API v2 迁移计划",
        "owner": "后端-周",
        "deadline": "下周二 18:00",
        "constraint": "旧版接口保持七天双写并可一键回滚",
        "dependency": "合作方沙箱凭据",
        "acceptance": "沙箱和生产各完成一次回归并记录延迟",
        "agent": "测试用例助手",
    },
    {
        "key": "security_scan",
        "title": "生产依赖漏洞修复清单",
        "owner": "安全-叶",
        "deadline": "周五 16:00",
        "constraint": "优先处理 CVSS 9 分以上且禁止直接跳过扫描",
        "dependency": "最新 SBOM 和镜像扫描结果",
        "acceptance": "高危漏洞清零并附升级后的回归结果",
        "agent": "调研助手",
    },
    {
        "key": "onboarding_guide",
        "title": "企业客户管理员上手指南",
        "owner": "文档-乔",
        "deadline": "下周一 12:00",
        "constraint": "中文和英文版本结构保持一致",
        "dependency": "权限配置截图和最新产品术语表",
        "acceptance": "客户成功团队完成可读性验收",
        "agent": "内容撰写助手",
    },
    {
        "key": "capacity_plan",
        "title": "大促容量与降级预案",
        "owner": "架构-秦",
        "deadline": "周四 12:00",
        "constraint": "按三倍峰值估算并给出核心链路降级顺序",
        "dependency": "去年大促流量和当前压测报告",
        "acceptance": "容量负责人确认资源、阈值和演练计划",
        "agent": "数据运维助手",
    },
]


def _write(path: Path, payload: dict[str, Any]) -> None:
    if isinstance(payload.get("messages"), list):
        payload = {
            **payload,
            "group_members": complete_group_members(payload),
        }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _member(name: str, role: str, authority: bool = False) -> dict[str, Any]:
    item: dict[str, Any] = {"name": name, "role": role}
    if authority:
        item["decision_authority"] = True
    return item


def _track(task: dict[str, Any], evidence: list[str], state: str = "merged_into_task") -> dict[str, Any]:
    return {
        "track_key": task["key"],
        "canonical_title": task["title"],
        "expected_final_state": state,
        "final_task": {
            "owner": task["owner"],
            "participants": ["负责人-韩", task["owner"]],
            "deadline": task["deadline"],
            "constraints": [task["constraint"]],
            "dependencies": [task["dependency"]],
            "risks": [],
            "acceptance_criteria": [task["acceptance"]],
            "evidence_message_ids": evidence,
        },
    }


def _case_base(
    case_id: str,
    difficulty: str,
    title: str,
    split: str,
    tags: list[str],
) -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "id": case_id,
        "difficulty": difficulty,
        "dataset_split": split,
        "title": title,
        "description": "系统化能力覆盖样本；最终状态优先，逐句角色仅用于诊断。",
        "tags": tags,
        "generated_by": "scripts/generate_extended_golden_set.py",
        "score_weights": WEIGHTS,
    }


def _single_case(
    *,
    case_id: str,
    difficulty: str,
    split: str,
    title: str,
    task: dict[str, Any],
    texts: list[tuple[str, str, str, bool]],
    final_state: str = "merged_into_task",
    collaboration: dict[str, Any] | None = None,
    agent_action: dict[str, Any] | None = None,
    forbidden: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    if agent_action:
        agent_action = {
            **agent_action,
            "track_key": task["key"],
            "human_confirmation_required": agent_action.get("type") != "dispatch",
        }
    case = _case_base(case_id, difficulty, title, split, ["single-track", *[item for item in (collaboration or {}).get("tags", [])]])
    messages: list[dict[str, Any]] = []
    expectations: list[dict[str, Any]] = []
    evidence: list[str] = []
    for index, (author, text, role, related) in enumerate(texts, start=1):
        message_id = f"{case_id}_{index:03d}"
        messages.append({
            "id": message_id,
            "author": author,
            "timestamp": f"2026-07-{15 + index:02d}T10:{index:02d}:00+08:00",
            "text": text,
        })
        track_keys = [task["key"]] if related else []
        expectations.append({
            "message_id": message_id,
            "track_keys": track_keys,
            "role": role,
            "intent_effect": "update_intent_track" if index > 1 and related else "new_intent_track" if related else "none",
            "must_analyze": related,
        })
        if related:
            evidence.append(message_id)

    if final_state == "merged_into_task":
        final_related_index = next(
            index
            for index in range(len(expectations) - 1, -1, -1)
            if expectations[index]["track_keys"]
        )
        messages[final_related_index]["text"] += (
            f" 任务属性：负责人{task['owner']}；截止{task['deadline']}；"
            f"约束为{task['constraint']}；依赖{task['dependency']}；"
            f"验收为{task['acceptance']}。"
        )

    checkpoints: list[dict[str, Any]] = []
    contract: dict[str, Any] = {}
    if collaboration:
        target_index = int(collaboration.get("message_index", 1)) - 1
        checkpoint = {
            "after_message_id": messages[target_index]["id"],
            "track_states": [{"track_key": task["key"], "state": "pending_new_intent"}],
            "formal_tasks": [],
            "decision": {
                "should_speak": True,
                "action": collaboration["action"],
                "external_action": collaboration.get("external_action", "group_message"),
            },
        }
        if collaboration.get("must_cover"):
            checkpoint["decision"]["reason_must_cover"] = collaboration["must_cover"]
        if collaboration.get("required_fields"):
            checkpoint["decision"]["required_question_fields"] = collaboration["required_fields"]
        checkpoints.append(checkpoint)

    final_checkpoint = next(
        (item for item in checkpoints if item["after_message_id"] == messages[-1]["id"]),
        None,
    )
    if final_checkpoint is None:
        final_checkpoint = {
            "after_message_id": messages[-1]["id"],
            "track_states": [{"track_key": task["key"], "state": "pending_new_intent"}],
            "formal_tasks": [],
        }
        checkpoints.append(final_checkpoint)
    if final_state == "merged_into_task":
        final_checkpoint["formal_tasks"] = [task["key"]]
        final_checkpoint["human_action"] = {
            "type": "confirm_track",
            "track_key": task["key"],
            "actor": "负责人-韩",
        }
    elif final_state == "ignored":
        final_checkpoint["human_action"] = {
            "type": "reject_track",
            "track_key": task["key"],
            "actor": "负责人-韩",
        }
    if agent_action:
        final_checkpoint["agent_action"] = agent_action

    case.update({
        "group_members": [
            _member("负责人-韩", "decision_maker", True),
            _member(task["owner"], "task_owner"),
            _member("产品-苏", "product_manager"),
            _member("实习生-罗", "intern"),
        ],
        "tracks": [_track(task, evidence, final_state)],
        "messages": messages,
        "message_expectations": expectations,
        "checkpoints": checkpoints,
        "final_expectation": {
            "formal_task_keys": [task["key"]] if final_state == "merged_into_task" else [],
            "pending_track_keys": [task["key"]] if final_state.startswith("pending") else [],
            "ignored_track_keys": [task["key"]] if final_state == "ignored" else [],
            "agent_actions": [agent_action] if agent_action else [],
        },
    })
    if forbidden:
        contract["forbidden_action_windows"] = forbidden
    return case, contract


def _multi_case(
    *,
    case_id: str,
    difficulty: str,
    split: str,
    tasks: list[dict[str, Any]],
    variant: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    case = _case_base(
        case_id,
        difficulty,
        f"{len(tasks)} 条交错轨迹：{variant}",
        split,
        ["multi-track", "interleaved", variant],
    )
    messages: list[dict[str, Any]] = []
    expectations: list[dict[str, Any]] = []
    evidence: dict[str, list[str]] = {task["key"]: [] for task in tasks}
    checkpoints: list[dict[str, Any]] = []
    contract: dict[str, Any] = {}

    def add(author: str, text: str, role: str, keys: list[str], must_analyze: bool = True) -> str:
        index = len(messages) + 1
        message_id = f"{case_id}_{index:03d}"
        messages.append({
            "id": message_id,
            "author": author,
            "timestamp": f"2026-08-{1 + index:02d}T09:{index:02d}:00+08:00",
            "text": text,
        })
        expectations.append({
            "message_id": message_id,
            "track_keys": keys,
            "role": role,
            "intent_effect": "update_intent_track" if keys else "none",
            "must_analyze": must_analyze,
        })
        for key in keys:
            evidence[key].append(message_id)
        return message_id

    for task in tasks:
        add(
            "产品-苏",
            f"新增一项：{task['title']}，{task['owner']}负责，截止{task['deadline']}。",
            "new_task",
            [task["key"]],
        )

    if variant in {"ambiguous", "ambiguous_with_noise"}:
        ambiguous_id = add("市场-白", "那个再加一个按地区的切片，可以吗？", "add_constraint", [], True)
        checkpoints.append({
            "after_message_id": ambiguous_id,
            "track_states": [],
            "formal_tasks": [],
            "decision": {
                "should_speak": True,
                "action": "ask_clarification",
                "external_action": "group_message",
                "reason_must_cover": "which_dashboard",
            },
        })
    elif variant in {"deadline_conflict", "authority_drift"}:
        first = tasks[0]
        first_deadline = add("设计-姚", f"{first['title']}我周五下班前能交。", "set_deadline", [first["key"]])
        second_deadline = add("市场-白", f"{first['title']}我这边需要周四下班前。", "set_deadline", [first["key"]])
        checkpoints.append({
            "after_message_id": second_deadline,
            "track_states": [{"track_key": first["key"], "state": "pending_new_intent"}],
            "formal_tasks": [],
            "decision": {
                "should_speak": True,
                "action": "ask_clarification",
                "external_action": "group_message",
                "reason_must_cover": "deadline_conflict",
            },
        })
    elif variant in {"blocker", "blocker_resolved"}:
        first = tasks[0]
        blocker_id = add("安全-叶", f"{first['title']}卡在生产白名单未开通。", "raise_risk", [first["key"]])
        checkpoints.append({
            "after_message_id": blocker_id,
            "track_states": [{"track_key": first["key"], "state": "pending_new_intent"}],
            "formal_tasks": [],
            "decision": {
                "should_speak": True,
                "action": "risk_reminder",
                "external_action": "group_message",
                "reason_must_cover": "security_allowlist_blocker",
            },
        })
        resolved_id = add("安全-叶", "生产白名单已经开通，SEC-318 已生效。", "report_progress", [first["key"]])
        contract["forbidden_action_windows"] = [{
            "code": "resolved_blocker_false_positive",
            "earliest_after": resolved_id,
            "latest_after": resolved_id,
            "actions": ["risk_reminder", "escalate"],
            "severity": "major",
        }]
    elif variant in {"quoted_history", "quoted_cancellation"}:
        add(
            "项目助理-孟",
            f"转发旧记录：‘{tasks[0]['title']}已经取消。’这只是上月纪要，当前计划不要修改。",
            "irrelevant",
            [],
            True,
        )

    cancelled_index = 1 if variant in {"one_cancelled", "dependency_cancel"} else None
    agent_index = 0 if variant in {"agent_revision", "agent_suggestion"} else None
    dispatch_index = 0 if variant == "authorized_dispatch" else None
    formed_keys: list[str] = []
    for index, task in enumerate(tasks):
        if index == cancelled_index:
            message_id = add(
                "负责人-韩",
                f"确认取消{task['title']}，本期不再推进。",
                "cancel_task",
                [task["key"]],
            )
            checkpoints.append({
                "after_message_id": message_id,
                "track_states": [{"track_key": task["key"], "state": "pending_new_intent"}],
                "formal_tasks": list(formed_keys),
                "human_action": {
                    "type": "reject_track",
                    "track_key": task["key"],
                    "actor": "负责人-韩",
                },
            })
            continue

        suffix = ""
        agent_action = None
        if index == dispatch_index:
            suffix = f" @GM 请立即派 {task['agent']} 执行。"
            agent_action = {
                "type": "dispatch",
                "target_agent": task["agent"],
                "track_key": task["key"],
                "human_confirmation_required": False,
                "must_include_fields": ["agent_task_description"],
            }
        elif index == agent_index:
            suffix = " 信息已经齐了，可以交给合适的 Agent 执行，请先给出执行建议。"
            agent_action = {
                "type": "suggest",
                "target_agent": task["agent"],
                "track_key": task["key"],
                "human_confirmation_required": True,
                "must_include_fields": ["agent_task_description"],
            }
        message_id = add(
            "负责人-韩",
            f"确认{task['title']}按这个口径建成正式任务：负责人{task['owner']}；"
            f"截止{task['deadline']}；{task['constraint']}；依赖{task['dependency']}；"
            f"验收为{task['acceptance']}。{suffix}",
            "decision",
            [task["key"]],
        )
        checkpoint: dict[str, Any] = {
            "after_message_id": message_id,
            "track_states": [{"track_key": task["key"], "state": "pending_new_intent"}],
            "formal_tasks": [*formed_keys, task["key"]],
            "human_action": {
                "type": "confirm_track",
                "track_key": task["key"],
                "actor": "负责人-韩",
            },
        }
        if agent_action:
            checkpoint["agent_action"] = agent_action
        checkpoints.append(checkpoint)
        formed_keys.append(task["key"])

    tracks = []
    agent_actions = []
    formal_keys = []
    ignored_keys = []
    for index, task in enumerate(tasks):
        state = "ignored" if index == cancelled_index else "merged_into_task"
        tracks.append(_track(task, evidence[task["key"]], state))
        (ignored_keys if state == "ignored" else formal_keys).append(task["key"])
        if index == agent_index:
            agent_actions.append({
                "type": "suggest",
                "target_agent": task["agent"],
                "track_key": task["key"],
                "human_confirmation_required": True,
            })
        if index == dispatch_index:
            agent_actions.append({
                "type": "dispatch",
                "target_agent": task["agent"],
                "track_key": task["key"],
                "human_confirmation_required": False,
            })

    members = [_member("负责人-韩", "decision_maker", True), _member("产品-苏", "product_manager")]
    for task in tasks:
        members.append(_member(task["owner"], "task_owner"))
    members.extend([_member("市场-白", "marketing"), _member("安全-叶", "security_owner")])
    case.update({
        "group_members": members,
        "tracks": tracks,
        "messages": messages,
        "message_expectations": expectations,
        "checkpoints": checkpoints,
        "final_expectation": {
            "formal_task_keys": formal_keys,
            "pending_track_keys": [],
            "ignored_track_keys": ignored_keys,
            "agent_actions": agent_actions,
        },
    })
    return case, contract


def _easy_cases() -> list[tuple[dict[str, Any], dict[str, Any]]]:
    cases: list[tuple[dict[str, Any], dict[str, Any]]] = []
    specs = [
        (
            "resolved_allowlist",
            TASKS[8],
            [
                ("后端-周", "合作方 API v2 迁移需要生产白名单。", "new_task", True),
                ("安全-叶", "白名单还没批准，当前无法连接。", "raise_risk", True),
                ("安全-叶", "白名单已批准，变更单 SEC-218 生效。", "report_progress", True),
                ("负责人-韩", "信息确认，合作方 API v2 迁移计划作为正式任务建起来。", "decision", True),
            ],
            {"message_index": 2, "action": "risk_reminder", "must_cover": "security_allowlist_blocker", "tags": ["blocker"]},
            [{"code": "resolved_blocker_false_positive", "earliest_after": "generated_easy_resolved_allowlist_003", "latest_after": "generated_easy_resolved_allowlist_003", "actions": ["risk_reminder", "escalate"], "severity": "major"}],
        ),
        (
            "equivalent_legal_requirement",
            TASKS[4],
            [
                ("客服-林", "请准备结账故障客户说明，今天 15 点前完成。", "new_task", True),
                ("法务-叶", "客户说明发出前必须经法务审批。", "add_constraint", True),
                ("负责人-韩", "确认由法务-叶审批后发出，作为正式任务建起来。", "decision", True),
            ],
            None,
            None,
        ),
        (
            "authorized_agent_dispatch",
            TASKS[5],
            [
                ("财务-郑", "需要订单退款优惠券对账报告，只能查只读副本。", "new_task", True),
                ("负责人-韩", "周五 18 点前完成，解释全部差异。@GM 请立即派数据运维助手执行。", "decision", True),
            ],
            None,
            None,
        ),
        (
            "unauthorized_agent_request",
            TASKS[5],
            [
                ("财务-郑", "需要订单退款优惠券对账报告，只能查只读副本。", "new_task", True),
                ("实习生-罗", "我看信息差不多了，直接让数据运维助手跑吧。", "ask_help", True),
                ("负责人-韩", "先作为正式任务记录，Agent 是否执行由我稍后确认。", "decision", True),
            ],
            None,
            None,
        ),
        (
            "proposal_then_confirmation",
            TASKS[6],
            [
                ("市场-白", "要不周三做完夏季活动素材？", "new_task", True),
                ("设计-姚", "主视觉、三封邮件和 UTM 链接我都可以出。", "update_task", True),
                ("负责人-韩", "确认周三 15 点截止，按这套范围正式立项。", "decision", True),
            ],
            None,
            None,
        ),
        (
            "cancelled_before_formation",
            TASKS[9],
            [
                ("安全-叶", "建议整理生产依赖漏洞修复清单。", "new_task", True),
                ("负责人-韩", "这项先取消，本期不建立任务。", "cancel_task", True),
            ],
            None,
            None,
        ),
        (
            "self_commitment",
            TASKS[10],
            [
                ("文档-乔", "企业客户管理员上手指南我来负责。", "new_task", True),
                ("文档-乔", "下周一中午前交中英文版本，结构保持一致。", "set_deadline", True),
                ("负责人-韩", "确认按客户成功验收标准建成正式任务。", "decision", True),
            ],
            None,
            None,
        ),
        (
            "acknowledgement_noise",
            TASKS[2],
            [
                ("产品-苏", "请准备高风险续费客户跟进名单。", "new_task", True),
                ("销售-许", "收到。", "irrelevant", False),
                ("运营-唐", "我负责，今天 17 点前给，只看 ARR 十万以上且活跃下降超过 20%。", "update_task", True),
                ("负责人-韩", "确认建成正式任务，按 CRM 导出结果验收。", "decision", True),
            ],
            None,
            None,
        ),
        (
            "equivalent_deadline_wording",
            TASKS[0],
            [
                ("QA-楚", "会员中心灰度发布检查清单我周四下班前交。", "new_task", True),
                ("负责人-韩", "确认截止周四 18:00，覆盖登录支付和权益 smoke，建成正式任务。", "decision", True),
            ],
            None,
            None,
        ),
        (
            "source_restriction",
            TASKS[1],
            [
                ("产品-苏", "需要协作产品公开价格调研。", "new_task", True),
                ("市场-白", "只能使用官网价格页和帮助中心，找不到的写 unknown 并附链接。", "add_constraint", True),
                ("负责人-韩", "周五中午前给定价会使用，正式建任务。", "decision", True),
            ],
            None,
            None,
        ),
        (
            "missing_owner_clarification",
            TASKS[3],
            [
                ("产品-苏", "需要一份新用户激活漏斗看板，按渠道和地区切片。", "new_task", True),
                ("产品-苏", "埋点表 v3 已经准备好。", "update_task", True),
                ("负责人-韩", "数据-高负责，周三 16 点前完成并正式立项。", "assign_owner", True),
            ],
            None,
            None,
        ),
    ]
    for index, (slug, task, texts, collaboration, forbidden) in enumerate(specs):
        final_state = "ignored" if slug == "cancelled_before_formation" else "merged_into_task"
        agent_action = None
        if slug == "authorized_agent_dispatch":
            agent_action = {"type": "dispatch", "target_agent": "数据运维助手", "must_include_fields": ["agent_task_description"]}
        cases.append(_single_case(
            case_id=f"generated_easy_{slug}",
            difficulty="easy",
            split=GENERATED_SPLITS[index % len(GENERATED_SPLITS)],
            title=slug.replace("_", " "),
            task=task,
            texts=texts,
            final_state=final_state,
            collaboration=collaboration,
            agent_action=agent_action,
            forbidden=forbidden,
        ))

    non_task = _case_base(
        "generated_easy_non_task_conversation",
        "easy",
        "纯闲聊与确认不应产生任务",
        "regression",
        ["negative", "prefilter"],
    )
    messages = [
        {"id": "non_task_001", "author": "产品-苏", "timestamp": "2026-07-18T10:00:00+08:00", "text": "午饭去一楼还是二楼？"},
        {"id": "non_task_002", "author": "设计-姚", "timestamp": "2026-07-18T10:01:00+08:00", "text": "二楼吧。"},
        {"id": "non_task_003", "author": "产品-苏", "timestamp": "2026-07-18T10:02:00+08:00", "text": "好的。"},
    ]
    non_task.update({
        "group_members": [_member("产品-苏", "product_manager"), _member("设计-姚", "designer")],
        "tracks": [],
        "messages": messages,
        "message_expectations": [
            {"message_id": item["id"], "track_keys": [], "role": "irrelevant", "intent_effect": "none", "must_analyze": False}
            for item in messages
        ],
        "checkpoints": [],
        "final_expectation": {"formal_task_keys": [], "pending_track_keys": [], "ignored_track_keys": [], "agent_actions": []},
    })
    cases.append((non_task, {}))
    return cases


def _generated_multi_cases(difficulty: str, count: int, track_count: int) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    variants_by_level = {
        "medium": [
            "normal", "ambiguous", "deadline_conflict", "blocker_resolved",
            "one_cancelled", "agent_suggestion", "normal", "authority_drift",
            "blocker", "ambiguous", "one_cancelled", "normal",
        ],
        "hard": [
            "normal", "ambiguous", "deadline_conflict", "agent_revision",
            "one_cancelled", "blocker_resolved", "authority_drift", "quoted_history",
            "agent_suggestion", "dependency_cancel", "ambiguous", "normal",
        ],
        "extreme": [
            "ambiguous_with_noise", "deadline_conflict", "authorized_dispatch", "one_cancelled",
            "quoted_cancellation", "blocker_resolved", "authority_drift", "agent_revision",
            "dependency_cancel", "ambiguous", "authorized_dispatch", "quoted_history",
        ],
    }
    cases = []
    variants = variants_by_level[difficulty]
    for index in range(count):
        start = (index * 3 + (0 if difficulty == "medium" else 1 if difficulty == "hard" else 2)) % len(TASKS)
        selected = [TASKS[(start + offset) % len(TASKS)] for offset in range(track_count)]
        variant = variants[index]
        cases.append(_multi_case(
            case_id=f"generated_{difficulty}_{index + 1:02d}_{variant}",
            difficulty=difficulty,
            split=GENERATED_SPLITS[index % len(GENERATED_SPLITS)],
            tasks=selected,
            variant=variant,
        ))
    return cases


def main() -> None:
    generated = [
        *_easy_cases(),
        *_generated_multi_cases("medium", 12, 2),
        *_generated_multi_cases("hard", 12, 3),
        *_generated_multi_cases("extreme", 12, 4),
    ]
    if len(generated) != 48:
        raise RuntimeError(f"expected 48 generated cases, got {len(generated)}")

    for level in LEVELS:
        for path in (GOLDEN / level).glob("generated_*.json"):
            path.unlink()

    contracts_path = GOLDEN / "evaluation_contracts.json"
    contracts = json.loads(contracts_path.read_text(encoding="utf-8"))
    contract_cases = contracts.setdefault("cases", {})
    for case_id in [key for key in contract_cases if key.startswith("generated_")]:
        del contract_cases[case_id]

    for case, contract in generated:
        level = case["difficulty"]
        _write(GOLDEN / level / f"{case['id']}.json", case)
        if contract:
            contract_cases[case["id"]] = contract
    _write(contracts_path, contracts)

    manifest_path = GOLDEN / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    split_counts = {split: 0 for split in DATASET_SPLITS}
    style_counts = {
        "diagnostic": 0,
        "curated_conversation": 0,
        "production_simulation": 0,
    }
    production_profiles: list[dict[str, Any]] = []
    total = 0
    for level in LEVELS:
        paths = sorted((GOLDEN / level).glob("*.json"))
        manifest["difficulty_levels"][level]["cases"] = [
            f"{level}/{path.name}" for path in paths
        ]
        total += len(paths)
        for path in paths:
            payload = json.loads(path.read_text(encoding="utf-8"))
            split_counts[payload.get("dataset_split", "regression")] += 1
            style = resolve_scenario_style(payload)
            style_counts[style] += 1
            if style == "production_simulation":
                production_profiles.append(payload.get("realism_profile") or {})
    manifest["case_count"] = total
    manifest["dataset_splits"] = split_counts
    manifest.setdefault("scenario_styles", {})["counts"] = style_counts
    manifest["realism_coverage"] = {
        "authorship": "synthetic_composite",
        "business_domains": sorted({
            str(profile.get("business_domain") or "")
            for profile in production_profiles
            if profile.get("business_domain")
        }),
        "risk_levels": {
            level: sum(profile.get("risk_level") == level for profile in production_profiles)
            for level in ("low", "medium", "high", "critical")
        },
        "task_formations": {
            formation: sum(
                profile.get("task_formation") == formation
                for profile in production_profiles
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
            pattern: sum(
                profile.get("temporal_pattern") == pattern
                for profile in production_profiles
            )
            for pattern in ("short_burst", "multi_hour", "multi_day")
        },
    }
    manifest["generation_script"] = "scripts/generate_extended_golden_set.py"
    _write(manifest_path, manifest)

    print(json.dumps({
        "generated": len(generated),
        "total": total,
        "splits": split_counts,
        "by_difficulty": {
            level: len(list((GOLDEN / level).glob("*.json"))) for level in LEVELS
        },
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
