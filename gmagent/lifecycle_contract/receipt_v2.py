"""Scoped model instructions; typed routing only, never infer or repair decisions."""
from .facts import lifecycle_action_scope
from .receipt_contract import INSTRUCTIONS, EVIDENCE

START_EVIDENCE = frozenset({'explicit_start_request', 'explicit_continue_request',
    'explicit_no_wait_request', 'explicit_agent_handoff', 'actual_reschedule_request'})
OLD_UPDATE = """- 已承接的同一任务连续补充范围、字数、接收人或交付要求时，保存更新不等于每句都需要公开回执。
  结合本任务的近期互动、当前问题及未解决事项判断；没有新的问题、执行障碍或需用户决定的事项，
  可以静默继续记录。不要循环复述“已记录/尚未同步/后续确认”。有需要的简短回执不附加确认问题。"""
NEW_UPDATE = """- 区分修改交付请求和持续工作的普通信息录入：用户要求你修改刚安排的单次交付时，
  同一任务更新后简短确认新要求已记录，并如实说明待执行/尚未应用；不要因已有Agent承接而漏答。
  持续台账、监控等常规信息上报可以静默记录，不逐句播报；同一限制已告知后的普通补充不反复确认。
  当前消息若是明确追问、新执行障碍或新待决事项，回应新增问题；不重派原工作，不索要已有授权。"""


def instructions(base, observation, payload):
    # Narrow prompt exposure using existing model-authored enums. These are
    # possible dispatch affordances, not permissions or a decision to dispatch.
    possible_start = any(START_EVIDENCE.intersection(d.commitment_evidence)
        for d in observation.task_deltas) or observation.execution_followup in {'retry', 'reassign'}
    if possible_start:
        base += '\n\n' + INSTRUCTIONS
    if lifecycle_action_scope(observation, payload):
        if OLD_UPDATE not in base:
            raise ValueError('receipt_v2_lifecycle_source_contract_changed')
        base = base.replace(OLD_UPDATE, NEW_UPDATE, 1)
        # Replace the conflicting instruction instead of accumulating exceptions.
        evidence = EVIDENCE.split('用户直接修改刚安排的一次性交付时')[0].rstrip()
        base += '\n\n' + evidence
    return base
