"""Opt-in model-authored dispatch receipts; no text classification or rewriting."""
import os

DISPATCH_ACTIONS = frozenset({'dispatch_agent', 'decompose_task', 'dispatch_execution_graph'})


def enabled():
    from . import selected_version
    return selected_version() == 'i14' and os.getenv('GM_AGENT_RECEIPT_CONTRACT', '0') in {'1', '2'}


INSTRUCTIONS = """## 执行与回执是同一受理结果的两个部分
先按原有规则独立决定是否执行。本段不提供新的启动许可，不要求为回复而创建执行。
只有本轮你已经决定dispatch_agent/decompose_task时，同一次输出interaction=direct_answer、purpose=answer_request，
用一条简短群回执说明安排给谁、处于待派发或待规划；source_delta_indexes引用相同执行工作。
这不是询问是否执行，不再索要已有授权。多个任务合并为一条回执；没有新执行时，不因本段而新增回复。
回执与执行须整体通过并提交后才对外展示；不能把提交计划说成外部Agent已运行或已完成。
""".strip()

EVIDENCE = """回复只表达当前有证据的阶段：queued是待派发，不说继续执行；running才表示正在执行。
任务要求、交付期限和用户说“不要重来”都不是执行结果保证。没有已登记的通知/自动重试安排，
不承诺“有进展我会同步”“授权后自动重跑”；可以说明可选下一步，但不能把建议说成已安排。
用户直接修改刚安排的一次性交付时，简短确认本次要求已记录、等待执行，不直接代替Agent产出；
持续台账常规录入和同一限制已说明后的普通补充不逐句复述。明确追问仍要回答。
""".strip()


def instructions(base, observation, payload):
    if not enabled():
        return base
    if os.getenv('GM_AGENT_RECEIPT_CONTRACT') == '2':
        from .receipt_v2 import instructions as scoped_instructions
        return scoped_instructions(base, observation, payload)
    from .facts import lifecycle_action_scope
    if observation.task_deltas:
        base += '\n\n' + INSTRUCTIONS
    if lifecycle_action_scope(observation, payload):
        base += '\n\n' + EVIDENCE
    return base


def accompanies_dispatch(decision):
    interaction = decision.proposals.interaction
    if not enabled() or interaction is None or interaction.action != 'direct_answer':
        return False
    indexes = set(interaction.source_delta_indexes)
    executions = [p for p in decision.proposals.execution if p.action in DISPATCH_ACTIONS]
    covered = {i for p in executions for i in p.source_delta_indexes}
    return bool(executions) and (not indexes or indexes.issubset(covered))
