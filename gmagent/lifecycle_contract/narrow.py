"""I16 rollout boundary: existing independent-request lineage, not text rules."""
from .facts_v14 import receipt
from . import selected_version

REQUEST_CONTRACT = 'oneshot_new_text_request.v1'
FOLLOWUPS = frozenset({'compatible_update', 'status_query', 'result_query', 'failure_query'})


def scope(observation, payload):
    if observation.execution_followup not in FOLLOWUPS:
        return None
    links = [*observation.task_deltas, *observation.context_links]
    if not links or any(x.link_type not in {'task', 'candidate'} or not x.link_id for x in links):
        return None
    if observation.execution_followup == 'compatible_update' and not any(
        act.act_type in {'request', 'refine'} and
        act.requested_service in {'agent_execution', 'work_change', 'work_execution'}
        for act in observation.message_acts
    ):
        return None
    refs = {f'{x.link_type}:{x.link_id}' for x in links}
    facts = payload.get('trusted_action_facts') or {}
    matches = [e for e in facts.get('execution_envelopes') or []
        if refs.issubset(e.get('source_work_refs') or [])]
    if len(matches) != 1 or matches[0].get('request_contract') != REQUEST_CONTRACT:
        return None
    return {'version': selected_version(), 'phase': 'before_plan_commit',
        **({'future_result_delivery_evidence': 'unverified'} if selected_version() == 'i17' else {}),
        'execution_followup': observation.execution_followup,
        'source_work_refs': sorted(refs), 'execution_receipts': [receipt(matches[0], facts)]}


INSTRUCTIONS = '''## 已受理文本任务的本轮追问
本段仅适用于 lifecycle_contract.source_work_refs，其他工作仍按原合同判断。
用户向原助手修改已受理的交付要求时，可用一次简短 direct_answer/answer_request 确认本次要求被记录；
状态、结果、失败原因的明确追问，回答当前问题。不要因已有执行覆盖而机械静默，也不要替Agent直接产出作品。
普通背景补充、已回答且没有新问题的重复信息可以静默；不再询问已有授权，不新建或重派原任务。
执行事实只看可信信封：queued是待派发，running才是正在执行；记录修改不等于运行中的Agent已经接收。
snapshot_refresh_after_validated_commit仅表示提交后可更新排队快照，其余模式不承诺已同步给执行器。
只引用实际结果或失败证据；缺少结果时说明尚无证据，不把验收要求当成已验收。不承诺未登记的自动通知。
你仍输出完整的原动作对象，包括静默的选择；只调用一次指定函数，各字段写在同一个arguments对象中，不另调字段名工具。
'''.strip()


def instructions(base, observation, payload):
    if scope(observation, payload) is None:
        return base
    # Replace only conflicting fixed instruction fragments, never user/model text.
    from .prompt import _LEGACY_FRAGMENTS
    for old, new in _LEGACY_FRAGMENTS:
        base = base.replace(old, new)
    result = base + '\n\n' + INSTRUCTIONS
    if selected_version() == 'i17':
        result += ('\n本轮 future_result_delivery_evidence=unverified：没有已验证的结果通知登记。'
            '回答止于已确认的当前状态和已提交要求；不要附加“完成后我会通知/发到群里”。'
            '也不要反过来宣称系统绝不会通知。排队未开始时，只说明暂未产出，不能说Agent已接收或正在处理。')
    return result
